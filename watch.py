#!/usr/bin/env python3
"""Watch every agent run in OpenChamber: stop a runaway, and tell its owner what stopped or went quiet."""
import argparse
import os
from pathlib import Path
import re
import sys
import tempfile
import time

import backup
import every_run
import nod
from opencode_api import api, session_id
from run_state import locked
import space


def serve(path, interval, limits, quiet=None, folder=None, data=None, longest=None, refusal_model=None, request=api):
    """Look, sleep, look again. Whatever goes wrong in one part, the others and the next pass carry on."""
    print(f"Watching every {interval}s; Ctrl-C to exit", flush=True)
    while True:
        for part, work in (("every run", lambda: every_run.look(path, limits, quiet, millis(), request, refusal_model=refusal_model)),
                           ("space", lambda: folder and space.look(folder, path, request)),
                           ("data", lambda: data and space.look_at_data(data, path)),
                           ("backup", lambda: longest and backup.look(path.with_name("backup"), longest, path)),
                           ("messages", lambda: nod.deliver(path))):
            try:
                work()
            except Exception as exc:
                print(f"watchdog, {part}: {exc!r}; retrying", file=sys.stderr)
        time.sleep(interval)


def try_on(sid, request=api):
    """Stop this one session the way a runaway is stopped, with a limit of a millisecond. True if OpenChamber took it."""
    taken = []

    def only_this(method, path, *body):
        reply = request(method, path, *body)
        if path == "/api/session/active":
            return {"data": {sid: {}} if isinstance(reply["data"], dict) else None}  # It needn't be working.
        if method == "post":
            taken.append(path == f"/api/session/{sid}/interrupt" and type(reply["interrupted"]) is bool)
        return reply

    limits = dict(timeout=0.001, tokens=None, cached=None, worker_tokens=None, worker_cached=None)
    with tempfile.TemporaryDirectory() as folder:
        for later in (0, 1000):
            every_run.look(Path(folder, "try.json"), limits, None, millis() + later, only_this)
    return taken == [True]


def status(path):
    with locked(path) as state:
        if "looked" not in state:
            return "Watchdog hasn't looked yet."
        lines = [f"last looked {(millis() - state['looked']) // 1000} seconds ago"]
        for lead, run in state["runs"].items():
            word = "stopped" if run["stopped"] else "quiet" if run["quiet"] else "working" if run["busy"] else "resting"
            # One printable line per run, whatever the title holds.
            title = " ".join("".join(c if c.isprintable() else " " for c in run["title"]).split())
            name = f"{lead} “{title}”" if title else lead
            lines.append(f"{name} {word} {every_run.amount(millis() - run['since'], every_run.total(run))}")
        return "\n".join(lines)


def millis():
    return time.time_ns() // 1_000_000


def positive(text):
    if not re.fullmatch(r"[1-9][0-9]*", text):
        raise argparse.ArgumentTypeError("use a positive integer")
    return int(text)


def duration(text):
    if not re.fullmatch(r"[1-9][0-9]*[smh]", text):
        raise argparse.ArgumentTypeError("use a duration like 30m or 1h")
    return int(text[:-1]) * {"s": 1, "m": 60, "h": 3600}[text[-1]]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    service = commands.add_parser("serve", help="watch until Ctrl-C; give at least one limit")
    service.add_argument("--interval", type=positive, default=15, help="seconds between looks (15)")
    service.add_argument("--timeout", type=duration, help="time since the owner's last message, e.g. 30m or 24h")
    service.add_argument("--tokens", type=positive, help="new tokens: input, also what is written to the cache, output and reasoning")
    service.add_argument("--cached", type=positive, help="cache reads")
    service.add_argument("--worker-tokens", type=positive, help="like --tokens, but stops only the helper that reaches it")
    service.add_argument("--worker-cached", type=positive, help="like --cached, but stops only the helper that reaches it")
    service.add_argument("--quiet", type=duration, help="say so when a working run shows nothing for this long")
    service.add_argument("--space", type=Path, metavar="FOLDER",
                         help="where agents put temporary files: warn when 15%% is left, clear what hasn't changed for a week")
    service.add_argument("--data", type=Path, metavar="FOLDER",
                         help="say so when the disk that holds this folder has 15%% left, and again at 5%%; deletes nothing")
    service.add_argument("--backup", type=duration, metavar="LONGEST",
                         help="say so when a backup failed, or the last one is older than this")
    service.add_argument("--refusal-model", metavar="PROVIDER/MODEL",
                         help="model to switch to when a safety filter refuses a session (e.g. claude-agent/claude-mythos-5-2)")
    commands.add_parser("status", help="when it last looked, and each run's title and use")
    commands.add_parser("try", help="prove that stopping works, on a session you can spare").add_argument("session", type=session_id)
    args = parser.parse_args()
    if args.action == "try":
        if not try_on(args.session):
            sys.exit("watchdog: the session was NOT stopped")
        print(args.session, "stopped")
        return
    path = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "watchdog/every-run.json"
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if args.action == "status":
        print(status(path))
        return
    limits = {name: getattr(args, name) for name in ("timeout", "tokens", "cached", "worker_tokens", "worker_cached")}
    if not any(limits.values()):
        parser.error("choose at least one limit; see serve --help")
    if args.refusal_model and "/" not in args.refusal_model:
        parser.error("--refusal-model must look like provider/model")
    serve(path, args.interval, limits, args.quiet, args.space, args.data, args.backup, args.refusal_model)


if __name__ == "__main__":
    os.umask(0o077)
    try:
        main()
    except KeyboardInterrupt:
        pass
    except (ValueError, RuntimeError, OSError, KeyError, TypeError) as exc:
        sys.exit(f"watchdog: {exc}")
