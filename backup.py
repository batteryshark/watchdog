"""Tell the owner when a backup failed, or none came. Whatever makes the backups leaves a note: "ok", or what went wrong."""
import time

from every_run import message
from run_state import locked, save

CATCH_UP = 240  # Looks, about an hour: a machine that was off is late when it comes back, and makes the backup then.


def look(note, longest, state_file):
    try:
        outcome, ended = note.read_text().strip(), note.stat().st_mtime
    except FileNotFoundError:
        return  # There never was a backup here, so none is missed.
    now = time.time()
    with locked(state_file) as state:
        seen = state.get("backup") or dict(failed=0, late=0, told=0)
        failed = outcome != "ok" and ended != seen["failed"]
        late = seen["late"] + 1 if now - ended > longest else 0
        missed = not failed and late >= CATCH_UP and now - seen["told"] > 86400
        state["backup"] = dict(failed=ended if failed else seen["failed"], late=late, told=now if missed else seen["told"])
        if failed or missed:
            state.setdefault("unsent", []).append(message(
                "The backup failed" if failed else "No backup was made", None, int(now * 1000),
                f"What went wrong: {outcome or 'it left no reason'}." if failed else
                f"The last one ended {(now - ended) / 3600:.0f} hours ago. Whatever starts it may be off."))
        save(state_file, state)
