"""Serialize access to runs.json and persist each checkpoint before returning."""
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path


@contextmanager
def locked(path):
    with Path(str(path) + ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield json.loads(path.read_text()) if path.exists() else {}


def save(path, state):
    temp = path.with_suffix(path.suffix + ".next")
    with temp.open("w") as f:
        json.dump(state, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(temp, path)
    fd = os.open(path.parent, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
