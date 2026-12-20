"""Interrupt explicitly registered OpenCode runs at the first configured limit."""
import argparse
from datetime import datetime, timezone
import fcntl
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from uuid import uuid4

from opencode_api import api, counters, protected, session_id, snapshot
from run_state import locked, save


def serve(path, interval, request=api):
    with path.with_suffix(".service").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("service already running; use status") from None
        print(f"Watching {path} every {interval}s; Ctrl-C to exit", flush=True)
        previous = {}
        while True:
            try:
                runs = check(path, request)
                for lead, run in runs.items():
                    if previous.get(lead) != run["status"]:
                        show(lead, run)
                previous = {lead: run["status"] for lead, run in runs.items()}
            except (RuntimeError, OSError, ValueError) as exc:
                print(f"watchdog: {exc}; retrying", file=sys.stderr)
            time.sleep(interval)


def check(path, request=api, stop=None):
    """Run one pass for all leads, or stop one lead and its workers."""
    problems = []
    with locked(path) as runs:
        if stop and stop not in runs:
            raise ValueError("unknown lead; check status")
        if not runs:
            return {}
        selected = {stop: runs[stop]} if stop else runs
        immediate = begin_check(selected, stop)
        save(path, runs)

    # Stop known targets first. Leave the lock free during paging for manual stops.
    interrupt(path, immediate, request, problems)
    try:
        rows = snapshot(request)
    except Exception as exc:
        rows = None
        problems.append("session list: " + type(exc).__name__)

    latch = "latched"
    with locked(path) as runs:
        pending = apply_snapshot(runs, selected, rows, problems)
        try:
            save(path, runs)
        except OSError:
            problems.append("storage failed")
            pending.extend(stop_after_save_failure(runs, selected))
            # The rename may have exposed "armed" before the directory sync failed.
            try:
                save(path, runs)
            except OSError:
                latch = "stop persistence unconfirmed"

    attempted = set(immediate)
    remaining = (target for target in pending if target not in attempted)
    interrupt(path, remaining, request, problems)
    if problems:
        raise RuntimeError(f"{latch}; check status and service: " + ", ".join(problems))
    return runs


def begin_check(selected, stop):
    """Pick the sessions we can stop before asking OpenCode for fresh counts.

    The caller saves 'checking' before any requests. If the pass dies there,
    the next pass stops the run rather than trusting an unfinished count.
    """
    immediate = []
    for lead, run in selected.items():
        generation = run["generation"]
        if stop:
            run["status"] = "manual"
        elif run["status"] == "checking":
            run["status"] = "interrupted check"
        elif run["status"] == "armed":
            if run["deadline"] and millis() >= run["deadline"]:
                run["status"] = "timeout"
            else:
                run["status"] = "checking"
                continue
        immediate.extend((lead, generation, sid) for sid in run["last"])
    return immediate


def apply_snapshot(runs, selected, rows, problems):
    """Find new workers and check budgets against the latest saved runs.

    A lead can be rearmed while we page. Its new generation must never
    inherit measurements or a stop from the old pass.
    """
    pending = []
    occupied = {sid for run in runs.values() for sid in run["last"]}
    for lead, previous in selected.items():
        run = runs.get(lead)
        if not run or run["generation"] != previous["generation"]:
            continue
        try:
            if rows is not None:
                discover(run, rows, occupied)
            if previous["status"] == "checking" and run["status"] == "checking":
                run["status"] = measure(run, rows) if rows is not None else "tracking failed"
        except (ValueError, KeyError, TypeError) as exc:
            problems.append(f"{lead}: {exc}")
            if run["status"] == "checking":
                run["status"] = "tracking failed"
        occupied.update(run["last"])
        if run["status"] != "armed":
            pending.extend((lead, run["generation"], sid) for sid in run["last"])
    return pending


def stop_after_save_failure(runs, selected):
    targets = []
    active = {lead for lead, run in selected.items() if run["status"] == "checking"}
    for lead in active:
        run = runs.get(lead)
        if not run or run["generation"] != selected[lead]["generation"]:
            continue
        if run["status"] == "armed":
            run["status"] = "storage failed"
            targets.extend((lead, run["generation"], sid) for sid in run["last"])
    return targets


def discover(state, rows, excluded=()):
    """Add descendants born during this run. Older workers need explicit registration."""
    members = state["last"]
    # A grandchild can appear on an earlier page than its parent.
    while True:
        size = len(members)
        for sid, row in rows.items():
            if sid in members or sid in excluded:
                continue
            parent = row.get("parentID")
            if not parent:
                metadata = row.get("metadata")
                if metadata is not None and not isinstance(metadata, dict):
                    raise ValueError(f"{sid}: invalid session metadata")
                oc = (metadata or {}).get("openchamber")
                if (isinstance(oc, dict) and oc.get("kind") == "operator-child"
                        and not oc.get("remoteOwner")):
                    parent = oc.get("parentID")
            if parent not in members:
                continue
            created = row["time"]["created"]
            if type(created) is not int or created <= 0:
                raise ValueError("invalid creation time")
            if created >= state["armed"] and not protected(row):
                members[sid] = [0, 0, 0, 0]
        if len(members) == size:
            return


def register(path, lead, workers, limits, request=api, *, rearm=False):
    """Start the budget at each member's current counters to exclude earlier work."""
    roster = dict.fromkeys(map(session_id, [lead, *workers]))
    if not rearm and not any(limits.values()):
        raise ValueError("choose --timeout, --tokens or --cached")
    start = millis()
    rows = snapshot(request)
    with locked(path) as runs:
        # Also catch children born since the service's last pass.
        occupied = {sid for run in runs.values() for sid in run["last"]}
        for run in runs.values():
            discover(run, rows, occupied)
            occupied.update(run["last"])
        if rearm:
            if lead not in runs or runs[lead]["status"] in ("armed", "checking"):
                raise ValueError("rearm requires a stopped run; check status")
            roster = runs[lead]["last"]
            limits = runs[lead]["limits"]
        elif occupied.intersection(roster):
            raise ValueError("session already registered; check status")
        baseline = {}
        for sid in roster:
            if sid not in rows or protected(rows[sid]):
                raise ValueError(f"{sid}: unavailable or Local Inference; check the ID")
            baseline[sid] = counters(rows[sid]) if limits["tokens"] or limits["cached"] else None
        timeout = limits["timeout"]
        runs[lead] = dict(generation=uuid4().hex, armed=start, status="armed",
                          deadline=start + timeout * 1000 if timeout else None,
                          limits=limits, totals=[0, 0], last=baseline)
        save(path, runs)
        return runs[lead]


def measure(run, rows):
    """Add up usage since the last pass and decide whether to stop the run.

    Advance the baselines together. One bad counter must leave the whole
    run at its last good measurement.
    """
    limits = run["limits"]
    fresh, cached = run["totals"]
    updated = {}
    for sid, last in run["last"].items():
        if protected(rows[sid]):
            raise ValueError("member moved to Local Inference")
        if not (limits["tokens"] or limits["cached"]):
            continue
        now = counters(rows[sid])
        delta = [a - b for a, b in zip(now, last, strict=True)]
        if min(delta) < 0:
            raise ValueError("counter regression")
        fresh += sum(delta[:3])
        cached += delta[3]
        updated[sid] = now
    run["last"].update(updated)
    run["totals"] = [fresh, cached]
    if run["deadline"] and millis() >= run["deadline"]:
        return "timeout"
    if limits["tokens"] and fresh >= limits["tokens"]:
        return "tokens"
    if limits["cached"] and cached >= limits["cached"]:
        return "cached"
    return "armed"


def interrupt(path, targets, request, problems):
    """Recheck the directory and run generation before each stop.

    The session list may be stale or unavailable. A move to Local Inference
    or a rearm cancels the pending interrupt.
    """
    for lead, generation, sid in targets:
        try:
            url = f"/api/session/{session_id(sid)}"
            row = request("get", url)["data"]
            if row["id"] != sid or protected(row):
                raise ValueError("unsafe target")
            with locked(path) as runs:
                run = runs.get(lead)
                if not run or run["generation"] != generation:
                    continue  # Unregistered or rearmed while we were waiting.
                result = request("post", url + "/interrupt")
                if type(result["interrupted"]) is not bool:
                    raise ValueError("invalid interrupt response")
        except Exception:
            problems.append("interrupt " + sid)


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


def show(lead, run):
    limits = run["limits"]
    deadline = run["deadline"]
    fields = [lead, run["status"]]
    if deadline:
        fields.append("deadline=" + datetime.fromtimestamp(deadline / 1000, timezone.utc).isoformat())
    for key, total in zip(("tokens", "cached"), run["totals"]):
        if limits[key]:
            fields.append(f"{key}={total}/{limits[key]}")
    print(*fields, "members=" + ",".join(run["last"]), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    service = commands.add_parser("serve", help="watch registered runs until Ctrl-C")
    service.add_argument("--interval", type=positive, default=15, help="seconds between checks (15)")
    add = commands.add_parser("register", help="start a budget for a lead and existing workers")
    add.add_argument("lead")
    add.add_argument("workers", nargs="*")
    add.add_argument("--timeout", type=duration, help="elapsed time, e.g. 30m or 1h")
    add.add_argument("--tokens", type=positive, help="input + output + reasoning")
    add.add_argument("--cached", type=positive, help="cache reads")
    commands.add_parser("status", help="show last saved usage, members and stop reasons")
    for action, help_text in [("stop", "latch and interrupt now"), ("rearm", "reset a stopped budget"),
                              ("unregister", "release this run without interrupting")]:
        commands.add_parser(action, help=help_text).add_argument("lead")
    args = parser.parse_args()
    path = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "watchdog/runs.json"
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if args.action == "serve":
        serve(path, args.interval)
    elif args.action == "register":
        limits = dict(timeout=args.timeout, tokens=args.tokens, cached=args.cached)
        show(args.lead, register(path, args.lead, args.workers, limits))
    elif args.action == "rearm":
        show(args.lead, register(path, args.lead, [], {}, rearm=True))
    elif args.action == "stop":
        check(path, stop=args.lead)
        print(args.lead, "stop latched")
    elif args.action == "unregister":
        with locked(path) as runs:
            if not runs.pop(args.lead, None):
                raise ValueError("unknown lead; check status")
            save(path, runs)
        print(args.lead, "unregistered")
    else:
        with locked(path) as runs:
            if not runs:
                print("No runs registered. Start serve and use register --help.")
            for lead, run in runs.items():
                show(lead, run)


if __name__ == "__main__":
    os.umask(0o077)
    try:
        main()
    except KeyboardInterrupt:
        pass
    except (ValueError, RuntimeError, OSError, subprocess.SubprocessError, KeyError, TypeError) as exc:
        sys.exit(f"watchdog: {exc}")
