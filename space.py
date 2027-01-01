"""Warn before a disk is full. Where agents put temporary files, also clear what's forgotten."""
from pathlib import Path
import os
import re
import shutil
import stat
import sys
import time

import every_run
from run_state import locked, save

FORGOTTEN = 7 * 86400


def tightness(disk, before):
    """0: room enough. 1: less than 15% left. 2: less than 5%. It's over only above 20%, so one that hovers warns once."""
    now = sum(disk.free < disk.total * part for part in (0.15, 0.05))
    return max(now, before) if disk.free < disk.total * 0.2 else now


def look_at_data(folder, state_file):
    """The disk with the work itself. Only its owner knows what on it can go, so this warns and touches nothing."""
    disk = shutil.disk_usage(folder)
    with locked(state_file) as state:
        before = state.get("data", 0)
        state["data"] = tight = tightness(disk, before)
        if tight != before:
            save(state_file, state)
    if tight > before:
        every_run.tell(state_file, "The disk with the factory's data is nearly full", None,
                       f"{disk.free / 1e9:.0f} GB of {disk.total / 1e9:.0f} GB is left. When it's full, nothing can be saved "
                       "and every run fails. Watchdog deletes nothing there: make room yourself.")


def look(folder, state_file, request):
    disk = shutil.disk_usage(folder)
    with locked(state_file) as state:
        before = state.get("space", {})
        tight = tightness(disk, before.get("tight", 0))
        swept = before.get("swept", 0)
        if time.time() - swept > 3600:
            sweep(folder, time.time() - FORGOTTEN)
            swept = time.time()
        state["space"] = dict(tight=tight, swept=swept)
        save(state_file, state)
    if tight > before.get("tight", 0):
        news = f"{disk.free / 1e9:.0f} GB is left. The biggest: {', '.join(biggest(folder)) or 'nothing from agents'}."
        every_run.tell(state_file, "Running out of space for temporary files", None,
                       f"{news} When it's full, every run that writes there fails. "
                       "The agents working now have been asked to clear up their own.")
        ask(news, folder, request)


def ask(news, folder, request):
    """Tell the agents at work. Only the one that made a folder knows what in it can go, so Watchdog deletes nothing."""
    text = (f"Automatic message from Watchdog, not from the owner: {folder} is nearly full. {news} "
            "If one of these is yours, delete what you no longer need and stop whatever keeps filling it. "
            "Leave what isn't yours alone. If none is yours, carry on; no reply needed.")
    for sid in request("get", "/api/session/active")["data"]:
        try:
            # Not a message from a person, so it gives no fresh limit, and it doesn't wake an agent that just finished.
            request("post", f"/api/session/{sid}/synthetic", dict(text=text, delivery="steer", resume=False))
        except OSError as exc:
            print(f"watchdog, could not ask {sid}: {exc!r}", file=sys.stderr)


def things(folder):
    """What agents put there: name -> (size, last change of anything in it). They share /tmp/opencode, so look inside it."""
    found = {}
    for where, folders, names in os.walk(folder):
        for name in folders + names:
            path = Path(where, name)
            try:
                info = path.lstat()
            except FileNotFoundError:
                continue
            parts = path.relative_to(folder).parts
            if parts == ("opencode",):
                continue
            thing = "/".join(parts[:2] if parts[0] == "opencode" else parts[:1])
            size, changed = found.get(thing, (0, 0))
            # A program listens on a socket without ever changing it, so what holds one is never old.
            now = time.time() if stat.S_ISSOCK(info.st_mode) else 0
            found[thing] = size + info.st_blocks * 512, max(changed, info.st_mtime, info.st_ctime, now)
    return found


def sweep(folder, before):
    """Delete what hasn't changed since then: all of it or nothing, so no one finds half a folder."""
    for name, (_, changed) in things(folder).items():
        path = Path(folder, name)
        if changed < before:
            shutil.rmtree(path, ignore_errors=True) if path.is_dir() and not path.is_symlink() else path.unlink(missing_ok=True)


def biggest(folder):
    top = sorted(((size, name) for name, (size, _) in things(folder).items()), reverse=True)[:3]
    # Agents choose the names, and other agents read them.
    return [f"{re.sub('[^a-zA-Z0-9_./-]', '?', name)[:80]} ({size / 1e9:.1f} GB)" for size, name in top]
