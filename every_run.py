"""A generous limit for every run by itself, a message to its owner when one is stopped, goes quiet or breaks off, and a new
start for work that a restart cut off.

A run is one unbroken stretch of work: a session with everything it started, from the moment one of
them gets busy until all of them have rested for PAUSE. Nobody signs up. A limit counts from the
owner's last message, so a conversation he takes part in is never cut off.

Nothing is stopped because Watchdog couldn't look: this only catches runaways, and the next pass looks again.
"""
import sys
import time
from urllib.error import HTTPError
from urllib.parse import urlencode

from opencode_api import counters, session_id
from run_state import locked, save

PAUSE = 15 * 60_000
TRIES, AGAIN = 3, 60 * 60_000  # Work that restarts cut off is set going this often within this time.
REFUSAL_HINTS = (
    "cyber_policy",
    "safeguards flagged",
    "content was flagged",
    "content filtering policy",
    "usage policy",
)


def look(path, limits, quiet, now, request, refusal_model=None):
    """One pass over everything that is working. Leaves the messages in the file for nod.py."""
    with locked(path) as state:
        runs = state.setdefault("runs", {})
        unsent = state.setdefault("unsent", [])
        busy = set(request("get", "/api/session/active")["data"])
        # Also those that were busy last time: their final counts, and whether they rest now.
        rows = {}
        for sid in busy.union(*(run["busy"] + run.setdefault("broken", []) for run in runs.values())):
            if row := fetch(sid, request):
                rows[sid] = row
                count(runs, row, sid in busy, now, request)
        stops = []
        for lead, run in list(runs.items()):
            rested = [rows[sid] for sid in run["busy"] + run["broken"] if sid in rows and sid not in busy]
            run["busy"] = [sid for sid in run["members"] if sid in busy]
            handoff_cards, handled = handoff_refusals(lead, run, rested, now, request, refusal_model)
            unsent += handoff_cards
            unsent += broke_off(lead, run, [r for r in rested if r["id"] not in handled], now, request)
            if run["busy"]:
                run["active"] = now
            elif run["broken"]:
                continue  # Judged at the next look, not for the hours the machine was off.
            elif now - run["active"] >= PAUSE and not run["stopped"]:
                del runs[lead]
                continue
            unsent += judge(lead, run, limits, quiet, now, request)
            stops += run["busy"] if run["stopped"] else [s for s in run["busy"] if run["members"][s]["stopped"]]
        state["looked"] = now
        unsaved = None
        try:
            save(path, state)  # Before stopping anything, so a restart carries on with the same decision.
        except OSError as exc:  # A full disk, perhaps filled by the very run that must stop.
            unsaved = exc
    for sid in stops:
        try:
            request("post", f"/api/session/{sid}/interrupt")
        except (OSError, ValueError) as exc:  # The others must still be stopped. The next pass tries this one again.
            print(f"watchdog, could not stop {sid}: {exc!r}", file=sys.stderr)
    if unsaved:
        raise unsaved


def is_refusal(msg):
    """True when an assistant/idle message stopped on a provider safety filter or content refusal."""
    err = msg.get("error") or {}
    if not isinstance(err, dict) or not err:
        return False
    kind = str(err.get("type") or "").lower()
    text = str(err.get("message") or "").lower()
    if kind == "provider.content-filter" or "refusal" in kind or "content_filter" in kind:
        return True
    return any(hint in text for hint in REFUSAL_HINTS)


def handoff_refusals(lead, run, rested, now, request, refusal_model):
    """When any non-Mythos session stops on a safety filter refusal, switch it to refusal_model and resume."""
    if not refusal_model or run["stopped"] or "/" not in refusal_model:
        return [], set()
    provider_id, model_id = refusal_model.split("/", 1)
    cards, handled = [], set()
    seen = run.setdefault("refusals", [])
    for row in rested:
        if row.get("outcome") != "failed":
            continue
        sid = row["id"]
        msgs = request("get", f"/api/session/{sid}/message?limit=3&order=desc")["data"]
        refused = next((m for m in msgs if is_refusal(m)), None)
        if not refused:
            continue
        model = refused.get("model") or {}
        old_id = str(model.get("id") or "")
        if "mythos" in old_id.lower() or old_id == model_id:
            continue  # Already on Mythos: never loop; let broke_off report it.
        msg_id = str(refused.get("id") or f"{sid}:{(refused.get('time') or {}).get('created', now)}")
        handled.add(sid)
        if msg_id in seen:
            continue
        seen.append(msg_id)
        del seen[:-20]
        title = row.get("title") or run.get("title") or sid
        variant = model.get("variant")
        directory = (row.get("location") or {}).get("directory")
        err_msg = str((refused.get("error") or {}).get("message") or "safety filter")[:200]
        payload = {
            "prompt": (
                "The previous model was stopped by an automated safety filter on authorized work. "
                "You have been switched to Mythos to finish this piece. "
                "Check what was left unfinished and continue without repeating completed work."
            ),
            "providerID": provider_id,
            "modelID": model_id,
            "promptedBySessionId": sid,
        }
        if directory:
            payload["directory"] = directory
        if variant:
            payload["variant"] = variant
        old_label = f"{model.get('providerID')}/{old_id}" if model.get("providerID") and old_id else (old_id or "previous model")
        effort = f" at {variant} effort" if variant else ""
        try:
            request("post", f"/api/openchamber/sessions/{sid}/send", payload)
            run["active"] = now
            cards.append(message(
                f"Switched to Mythos: “{title}”", sid, now,
                f"{old_label} hit a safety refusal ({err_msg}). Switched to {refusal_model}{effort} and resumed.",
            ))
        except (OSError, ValueError, KeyError) as exc:
            cards.append(message(
                f"Refusal handoff failed: “{title}”", sid, now,
                f"{old_label} hit a safety refusal ({err_msg}), and switching to {refusal_model} failed ({exc}). "
                "Write to it to continue.",
            ))
    return cards, handled


def broke_off(lead, run, rested, now, request):
    """Something at work at the last look ended without finishing. After a restart it's set going again, with no word to
    the owner. Returns what he should hear: an error, or a run that keeps being cut off."""
    before, run["broken"] = run["broken"], []
    # Cut off: it started, and never came to an end. When he or a limit stopped it, it did.
    cut = [row["id"] for row in rested if (row["time"].get("busy") or 0) > (row["time"].get("idle") or 0)]
    # A lead hears about its helpers' errors itself.
    failed = [row["id"] for row in rested if row.get("outcome") == "failed" and row["id"] == lead and lead not in cut]
    if run["stopped"] or not cut + failed:
        return []
    if not set(cut + failed) <= set(before):  # Only at the second look: OpenChamber may be about to pick it up again.
        run["broken"] = cut + failed
        return []
    if failed:
        last = request("get", f"/api/session/{lead}/message?limit=1&order=desc")["data"]
        error = ((last[0].get("error") if last else None) or {}).get("message") or "it gave no reason"
        why = f"It stopped on an error: {error[:300]}."
    else:
        top = fetch(lead, request)
        if not top or lead not in cut and top.get("outcome") == "interrupted":
            return []  # Its owner deleted or stopped it. Only a helper was still at work.
        run["restarts"] = [t for t in run.get("restarts", []) if now - t < AGAIN]
        if len(run["restarts"]) < TRIES:
            run["active"] = now
            helpers = ", ".join(sid for sid in cut if sid != lead)
            try:
                request("post", f"/api/session/{lead}/synthetic", dict(
                    text="The factory restarted while you were working. Continue from where you left off without repeating "
                    "completed work. Commands you had running are gone, also in the background." + (helpers and
                    f" These helpers were cut off too, and you won't hear from them unless you send them on: {helpers}."),
                    description="Continuing after restart", metadata={"notice": "restart"}, delivery="steer", resume=True))
                run["restarts"].append(now)
            except (OSError, ValueError) as exc:
                run["broken"] = cut  # The next look tries again.
                print(f"watchdog, could not set {lead} going again: {exc!r}", file=sys.stderr)
            return []
        run["restarts"] = []
        why = f"Restarts cut it off again and again: it was set going {TRIES} times within an hour. It may be what brings the factory down."
    return [message(f"Broke off: “{run['title'] or lead}”", lead, now,
                    f"{why} It doesn't carry on by itself: write to it, and it goes on from there.")]


def count(runs, row, is_busy, now, request):
    """Add what a session used since the last pass to the run it belongs to."""
    sid, used = row["id"], counters(row)
    lead = next((lead for lead, run in runs.items() if sid in run["members"]), None)
    if not lead:
        top = root(row, request)
        lead = top["id"]
        if lead not in runs and not is_busy:
            return
        if lead not in runs and lead != sid:
            count(runs, top, True, now, request)  # A helper works while its lead rests: the lead counts too.
    run = runs.setdefault(lead, dict(since=now, active=now, moved=now, stopped=None, quiet=False,
                                     busy=[], broken=[], members={}, title=""))
    if sid == lead:
        run["title"] = row.get("title") or ""
    # A session from before this run starts at its current count, a new one at nothing.
    known = run["members"].setdefault(sid, dict(
        last=[0] * 4 if row["time"]["created"] >= run["since"] else used, used=[0, 0], stopped=False))
    # An undone message lowers the counts. That's no use, and no reason to stop.
    new = [max(0, a - b) for a, b in zip(used, known["last"], strict=True)]
    known["last"] = used
    known["used"] = [known["used"][0] + sum(new[:3]), known["used"][1] + new[3]]
    if any(new):
        run["moved"], run["quiet"] = now, False


def judge(lead, run, limits, quiet, now, request):
    """Decide about one run. Returns what its owner should hear."""
    name = f"“{run['title'] or lead}”"
    if run["stopped"]:
        if wrote([lead, *run["busy"]], run["stopped"], request):
            fresh_start(run, now)
        return []
    used = total(run)
    over = (now - run["since"] >= (limits["timeout"] or float("inf")) * 1000
            or used[0] >= (limits["tokens"] or float("inf")) or used[1] >= (limits["cached"] or float("inf")))
    if over:
        if wrote([lead, *run["busy"]], run["since"], request):
            fresh_start(run, now)
            return []
        run["stopped"] = now
        return [message(f"Stopped: {name}", lead, now, "It reached the limit for one run since your last message: "
                        f"{amount(now - run['since'], used)}, with {len(run['members']) - 1} helpers. "
                        "It stays stopped until you write to it. That also gives it a fresh limit. "
                        "Commands it left in the background may still be running.")]
    news = []
    for sid, m in run["members"].items():
        if sid == lead or m["stopped"]:
            continue
        if any(cap and n >= cap for n, cap in zip(m["used"], (limits["worker_tokens"], limits["worker_cached"]))):
            m["stopped"] = True
            news.append(message(f"Stopped a helper of {name}", sid, now, "One helper reached the limit for a single "
                                f"helper: {amount(None, m['used'])}. The rest of the run carries on."))
    if run["busy"] and quiet and now - run["moved"] >= quiet * 1000 and not run["quiet"]:
        run["quiet"] = True
        news.append(message(f"Quiet: {name}", lead, now, f"It says it's working, but nothing has happened for "
                            f"{(now - run['moved']) // 60_000} minutes. It may be stuck, or waiting for a long command. "
                            "It hasn't been stopped."))
    return news


def fresh_start(run, now):
    run.update(since=now, moved=now, stopped=None, quiet=False)
    for m in run["members"].values():
        m.update(used=[0, 0], stopped=False)


def fetch(sid, request):
    try:
        return request("get", f"/api/session/{session_id(sid)}")["data"]
    except HTTPError as error:
        if error.code != 404:
            raise
        error.close()  # Deleted by its owner.


def parent(row):
    """The session that started this one, also when OpenChamber did it on an agent's behalf."""
    ours = (row.get("metadata") or {}).get("openchamber") or {}
    return row.get("parentID") or (ours.get("parentID") if ours.get("kind") == "operator-child" else None)


def root(row, request):
    seen = set()
    while (up := parent(row)) and up not in seen and (above := fetch(up, request)):
        seen.add(up)
        row = above
    return row


def wrote(sessions, after, request):
    """Did a person write to one of these since then?"""
    for sid in dict.fromkeys(sessions):
        row = fetch(sid, request)
        if not row or row.get("parentID"):
            continue  # Deleted, or a helper: its lead's instructions look just like a person's message.
        query = {"limit": 50, "order": "desc"}
        while query:
            page = request("get", f"/api/session/{sid}/message?" + urlencode(query))
            recent = [m for m in page["data"] if m["time"]["created"] > after]
            if any(m["type"] == "user" and not by_program(m.get("metadata") or {}) for m in recent):
                return True
            following = page["cursor"].get("next")
            query = {"cursor": following} if following and page["data"] and len(recent) == len(page["data"]) else None
    return False


def by_program(marks):
    """OpenChamber marks what agents and schedules send, OpenCode what comes from another session."""
    return any([(marks.get("openchamber") or {}).get("promptedBy"), marks.get("schedule"), marks.get("sessionOrigin")])


def total(run):
    return [sum(m["used"][i] for m in run["members"].values()) for i in (0, 1)]


def amount(elapsed, used):
    parts = [f"{elapsed / 3_600_000:.1f} hours"] if elapsed is not None else []
    return ", ".join(parts + [f"{used[0] / 1e6:.1f} million new tokens", f"{used[1] / 1e6:.1f} million re-read"])


def tell(path, title, sid, text):
    with locked(path) as state:
        state.setdefault("unsent", []).append(message(title, sid, time.time_ns() // 1_000_000, text))
        save(path, state)


def message(title, sid, now, text):
    return dict(key=f"{sid}-{now}", title=title, text=text, session=sid)
