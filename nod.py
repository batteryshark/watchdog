"""Deliver Watchdog's messages as Nod cards. Nothing to decide on them, only to read."""
import json
import os
from pathlib import Path
import sys
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from run_state import locked, save


def deliver(path):
    """Send what's waiting, oldest first. A card that fails stays in the file for the next pass, unless Nod says
    there's something wrong with the card itself: that would hold up every later one."""
    server, token = os.environ.get("NOD_SERVER"), os.environ.get("NOD_TOKEN_FILE")
    with locked(path) as state:
        waiting = list(state.get("unsent", []))
    for m in waiting:
        try:
            print(f"{m['title']} {m['text']}", flush=True) if not server else send(server, token, m)
        except HTTPError as error:
            if error.code not in (400, 409, 413, 422):
                raise
            print(f"watchdog, Nod refused a card ({error.code}), dropped: {m['title']} {m['text']}", file=sys.stderr)
        with locked(path) as state:
            state["unsent"] = [other for other in state["unsent"] if other["key"] != m["key"]]
            save(path, state)


def send(server, token, m):
    link = os.environ.get("WATCHDOG_LINK")
    card = dict(title=m["title"][:120], summary=m["text"], body_markdown=m["text"], idempotency_key=m["key"][:128],
                links=[dict(label="Open it", url=link + m["session"])] if link and m["session"] else [])
    request = Request(server + "/api/v1/requests", json.dumps(card).encode(),
                      {"content-type": "application/json", "authorization": "Bearer " + Path(token).read_text().strip()})
    with urlopen(request, timeout=10) as reply:
        reply.read()
