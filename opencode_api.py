"""OpenCode V2 CLI transport and session metadata."""
import json
import os
from pathlib import Path
import re
import subprocess
from urllib.parse import urlencode


def api(method, path):
    result = subprocess.run(
        [os.environ.get("OPENCODE_BIN", "opencode"), "api", method, path],
        capture_output=True, check=True, timeout=10,
    )
    return json.loads(result.stdout)


def session_id(value):
    if not isinstance(value, str) or not re.fullmatch(r"ses_[A-Za-z0-9]+", value):
        raise ValueError("invalid session ID")
    return value


def snapshot(request):
    rows, seen = {}, set()
    query = {"limit": 100}
    while True:
        page = request("get", "/api/session?" + urlencode(query))
        if not isinstance(page["data"], list) or not isinstance(page["cursor"], dict):
            raise ValueError("invalid session page")
        for row in page["data"]:
            sid = session_id(row["id"])
            # A session may move between pages. Store a single snapshot by ID.
            rows[sid] = row
        cursor = page["cursor"].get("next")
        if cursor is None:
            return rows
        if not isinstance(cursor, str) or not cursor or cursor in seen:
            raise ValueError("invalid session cursor")
        seen.add(cursor)
        query = {"cursor": cursor}


def protected(row):
    # Local Inference has its own budget, even when linked by a registered lead.
    directory = Path(row["location"]["directory"])
    if not directory.is_absolute():
        raise ValueError("missing session directory")
    return any(part.lower().replace(" ", "-") == "local-inference"
               for part in directory.resolve().parts)


def counters(row):
    t = row["tokens"]
    # SessionInfo separates noncached input, visible output and reasoning.
    # cache.read is already excluded from input; cache.write is a distinct metric.
    values = [t["input"], t["output"], t["reasoning"], t["cache"]["read"]]
    if any(type(n) is not int or n < 0 for n in values):
        raise ValueError("invalid counters")
    return values
