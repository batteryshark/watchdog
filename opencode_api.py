"""Session metadata from the OpenCode that OpenChamber runs, through OpenChamber's own address.

Only the OpenCode that runs a session can stop it, and OpenChamber starts it on a new port with a new
password each time. OpenChamber's address and password stay the same, so Watchdog signs in there.
"""
from http.cookiejar import CookieJar
import json
import os
from pathlib import Path
import re
from urllib.error import HTTPError
from urllib.request import HTTPCookieProcessor, Request, build_opener

browser = build_opener(HTTPCookieProcessor(CookieJar()))


def send(method, path, body=None):
    base = os.environ.get("WATCHDOG_SERVER", "http://127.0.0.1:3000")
    data = None if method == "get" else json.dumps(body or {}).encode()
    request = Request(base + path, data, {"content-type": "application/json"}, method=method.upper())
    with browser.open(request, timeout=10) as reply:
        return json.loads(reply.read() or b"null")


def api(method, path, body=None):
    try:
        return send(method, path, body)
    except HTTPError as error:
        password_file = os.environ.get("OPENCHAMBER_UI_PASSWORD_FILE")
        if error.code != 401 or not password_file:
            raise
        error.close()
    # The first call, or OpenChamber restarted. A second refusal is an error.
    send("post", "/auth/session", {"password": Path(password_file).read_text().strip()})
    return send(method, path, body)


def session_id(value):
    if not isinstance(value, str) or not re.fullmatch(r"ses_[A-Za-z0-9]+", value):
        raise ValueError("invalid session ID")
    return value


def counters(row):
    t = row["tokens"]
    # These five don't overlap. With Claude nearly all new input is written to the cache, and "input" stays close to nothing.
    values = [t["input"], t["output"], t["reasoning"], t["cache"]["write"], t["cache"]["read"]]
    if any(type(n) is not int or n < 0 for n in values):
        raise ValueError("invalid counters")
    return [values[0] + values[3], values[1], values[2], values[4]]
