import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

import every_run
import nod

M = 60_000
LIMITS = dict(timeout=3600, tokens=1000, cached=None, worker_tokens=400, worker_cached=None)


class EveryRunTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "every-run.json"
        self.rows, self.messages, self.busy, self.stops, self.now = {}, {}, [], [], 1_000_000
        self.stubborn = None
        self.add("ses_lead")

    def add(self, sid, busy=True, **extra):
        self.rows[sid] = dict(id=sid, title=sid[4:], time={"created": self.now}, **extra,
                              tokens={"input": 0, "output": 0, "reasoning": 0, "cache": {"read": 0, "write": 0}})
        self.messages[sid] = []
        if busy:
            self.busy.append(sid)

    def request(self, method, path, body=None):
        parts = path.split("?")[0].split("/")
        if method == "post":
            if parts[1] == "api" and parts[2] == "openchamber" and parts[3] == "sessions":
                sid = parts[4]
                if sid == self.stubborn:
                    raise HTTPError(path, 429, "out of quota", {}, None)
                self.body = body
                self.stops.append(f"{sid} {parts[5]}")
                return {"action": parts[5], "sessionId": sid}
            if parts[3] == self.stubborn:
                raise HTTPError(path, 500, "no", {}, None)
            self.body = body
            self.stops.append(parts[3] if parts[4] == "interrupt" else f"{parts[3]} {parts[4]}")
            return {"interrupted": True}
        if parts[3] == "active":
            return {"data": {sid: {} for sid in self.busy}}
        if parts[3] not in self.rows:
            raise HTTPError(path, 404, "gone", {}, None)
        if parts[-1] == "message":
            return {"data": self.messages[parts[3]][::-1], "cursor": {}}
        return {"data": self.rows[parts[3]]}

    def write(self, sid, **metadata):
        self.now += 1
        self.messages[sid].append(dict(type="user", time={"created": self.now},
                                       metadata={"openchamber": metadata} if metadata else None))

    def use(self, sid, n):
        self.rows[sid]["tokens"]["input"] += n

    def look(self, minutes=1, refusal_model=None):
        self.now += minutes * M
        self.stops.clear()
        every_run.look(self.path, LIMITS, 1800, self.now, self.request, refusal_model=refusal_model)
        state = json.loads(self.path.read_text())
        self.titles = [m["title"] for m in state["unsent"]]
        return state["runs"]

    def test_helpers_count_together_and_the_run_stays_stopped_until_a_person_writes(self):
        self.look()
        self.add("ses_a", parentID="ses_lead")
        self.add("ses_b", metadata={"openchamber": {"kind": "operator-child", "parentID": "ses_a"}})
        self.add("ses_other")
        self.use("ses_lead", 300); self.use("ses_a", 350); self.use("ses_b", 340); self.use("ses_other", 390)
        self.look()
        self.assertEqual(self.stops, [])
        self.use("ses_lead", 10)
        self.look()
        self.assertCountEqual(self.stops, ["ses_lead", "ses_a", "ses_b"])
        self.assertEqual(self.titles, ["Stopped: “lead”"])
        self.write("ses_lead", promptedBy={"sessionID": "ses_other"})
        self.look()
        self.assertIn("ses_lead", self.stops)
        self.write("ses_lead")
        self.look()
        self.look()
        self.assertEqual((self.stops, len(self.titles)), ([], 1))

    def test_instructions_from_programs_are_not_the_owner(self):
        self.look()
        self.add("ses_a", parentID="ses_lead")
        self.write("ses_a")  # A lead's instructions to a helper it starts carry no mark.
        for marks in ({"sessionOrigin": {"sessionID": "ses_x"}}, {"schedule": {"id": "task"}}):
            self.write("ses_lead")
            self.messages["ses_lead"][-1]["metadata"] = marks
        self.use("ses_lead", 1000)
        for _ in range(2):
            self.look()
            self.assertCountEqual(self.stops, ["ses_lead", "ses_a"])
            self.write("ses_a")  # Nor does it release a stopped run.

    def test_deleting_a_stopped_session_leaves_the_other_limits_on(self):
        self.look()
        self.use("ses_lead", 1000)
        self.look()
        self.busy.remove("ses_lead")
        del self.rows["ses_lead"]
        self.add("ses_other")
        self.look()
        self.use("ses_other", 1000)
        self.look()
        self.assertEqual(self.stops, ["ses_other"])

    def test_one_that_cannot_be_stopped_does_not_save_the_others(self):
        self.add("ses_other")
        self.look()
        self.use("ses_lead", 1000); self.use("ses_other", 1000)
        for self.stubborn, stopped in (("ses_lead", "ses_other"), ("ses_other", "ses_lead")):
            self.look()
            self.assertEqual(self.stops, [stopped])

    def test_a_full_disk_does_not_save_a_runaway(self):
        self.look()
        self.use("ses_lead", 1000)
        with patch("every_run.save", side_effect=OSError("full")), self.assertRaises(OSError):
            self.look()
        self.assertEqual(self.stops, ["ses_lead"])
        self.look()  # There's room again: now it's written down, and the owner hears it.
        self.assertEqual((self.stops, self.titles), (["ses_lead"], ["Stopped: “lead”"]))

    def test_a_conversation_is_not_cut_off(self):
        self.look()
        self.use("ses_lead", 1500)
        self.write("ses_lead")
        self.look()
        self.assertEqual(self.stops, [])
        self.use("ses_lead", 1500)
        self.look()
        self.assertEqual(self.stops, ["ses_lead"])

    def test_one_helper_over_its_own_limit(self):
        self.look()
        self.add("ses_a", parentID="ses_lead")
        self.use("ses_a", 500)
        for _ in range(2):
            self.look()
            self.assertEqual(self.stops, ["ses_a"])
        self.assertEqual(self.titles, ["Stopped a helper of “lead”"])

    def test_a_resting_lead_is_part_of_the_run(self):
        self.busy.clear()
        self.add("ses_a", parentID="ses_lead")
        run = self.look()["ses_lead"]
        self.assertEqual((run["title"], list(run["members"]), run["busy"]), ("lead", ["ses_lead", "ses_a"], ["ses_a"]))

    def test_time_quiet_and_rest(self):
        self.look()
        self.look(31)
        self.look(1)
        self.assertEqual((self.titles, self.stops), (["Quiet: “lead”"], []))
        self.use("ses_lead", 5)
        self.look(1)
        self.look(29)
        self.assertEqual((len(self.titles), self.stops), (2, ["ses_lead"]))  # An hour has passed: stopped.
        self.add("ses_next")
        self.look()
        self.busy.remove("ses_next")
        self.assertIn("ses_next", self.look(14))
        self.assertNotIn("ses_next", self.look(2))

    def test_what_is_written_to_the_cache_is_new_input(self):
        self.look()
        self.rows["ses_lead"]["tokens"]["cache"] = {"read": 5000, "write": 999}
        self.look()
        self.assertEqual(self.stops, [])
        self.rows["ses_lead"]["tokens"]["cache"]["write"] += 1
        self.look()
        self.assertEqual(self.stops, ["ses_lead"])

    def end(self, sid, outcome=None):
        """It isn't at work any more. Without an outcome, a restart cut it off."""
        self.busy.remove(sid)
        self.rows[sid]["time"] |= dict(busy=self.now, **({"idle": self.now + 1} if outcome else {}))
        self.rows[sid]["outcome"] = outcome

    def test_work_that_a_restart_cut_off_goes_on_by_itself(self):
        for sid in ("ses_a", "ses_b", "ses_c", "ses_d", "ses_e"):
            self.add(sid)
        self.add("ses_helper", parentID="ses_lead")
        self.add("ses_left", parentID="ses_e")
        self.look()
        self.use("ses_d", 1000)
        self.look()  # This one reached its limit.
        self.end("ses_lead", "succeeded")  # It rests, and waits for a helper that will never answer.
        self.end("ses_helper")
        self.end("ses_a", "succeeded"); self.end("ses_b", "interrupted"); self.end("ses_c"); self.end("ses_d")
        self.end("ses_e", "interrupted"); self.end("ses_left")  # Its owner stopped the lead, not the helper.
        self.look(30)  # The desktop was off for a while.
        self.assertEqual(self.stops, [])
        self.stubborn = "ses_c"  # OpenChamber isn't ready for this one yet.
        self.look()
        self.assertEqual(self.stops, ["ses_lead synthetic"])
        self.assertTrue(self.body["resume"])
        self.assertIn("ses_helper", self.body["text"])
        for _ in range(4):  # These don't count as cut off again.
            self.look()
        self.stubborn = None
        self.look()
        self.assertEqual(self.stops, ["ses_c synthetic"])
        self.look()
        self.assertEqual((self.titles, self.stops), (["Stopped: “d”"], []))

    def test_work_that_brings_the_factory_down_is_not_set_going_forever(self):
        self.look()
        for tries in (3, 3):
            for n in range(tries + 1):
                self.end("ses_lead")
                self.look()
                self.look()
                self.assertEqual(self.stops, ["ses_lead synthetic"] if n < tries else [])
                self.busy.append("ses_lead")  # At work again; the last time because its owner wrote.
                self.write("ses_lead")
                self.look()
        self.assertEqual(self.titles, ["Broke off: “lead”"] * 2)
        for _ in range(5):  # Now and then is no reason to give up.
            self.end("ses_lead")
            self.look(); self.look()
            self.assertEqual(self.stops, ["ses_lead synthetic"])
            self.busy.append("ses_lead")
            self.write("ses_lead")
            self.look(25)

    def test_work_that_openchamber_picks_up_again_is_no_news(self):
        self.look()
        self.end("ses_lead")
        self.look()
        self.busy.append("ses_lead")
        self.look(); self.look()
        self.assertEqual((self.titles, self.stops), ([], []))

    def test_work_that_fails_is_told_once_with_the_reason(self):
        self.add("ses_helper", parentID="ses_lead")
        self.look()
        self.end("ses_helper", "failed")  # Its lead is told by OpenCode.
        self.look(); self.look()
        self.assertEqual(self.titles, [])
        self.end("ses_lead", "failed")
        self.messages["ses_lead"].append(dict(type="idle", time={"created": self.now}, error={"message": "no login"}))
        self.look(); self.look(); self.look()
        self.assertEqual((self.titles, self.stops), (["Broke off: “lead”"], []))
        self.assertIn("no login", json.loads(self.path.read_text())["unsent"][0]["text"])

    def test_refusal_switches_lead_and_worker_to_mythos_without_looping(self):
        self.rows["ses_lead"]["location"] = {"directory": "/work/sec"}
        self.add("ses_worker", parentID="ses_lead", location={"directory": "/work/sec"})
        self.look(refusal_model="claude-agent/claude-mythos-5-2")
        # Worker on Astra hits provider.content-filter -> switches to Mythos at same effort.
        self.end("ses_worker", "failed")
        self.messages["ses_worker"].append(dict(
            id="msg_ref1", type="assistant", time={"created": self.now}, finish="error",
            model={"id": "gpt-6.3-astra", "providerID": "openai", "variant": "high"},
            error={"type": "provider.content-filter", "message": "cyber_policy: flagged"},
        ))
        self.look(refusal_model="claude-agent/claude-mythos-5-2")
        self.assertEqual(self.stops, ["ses_worker send"])
        self.assertEqual(self.body["providerID"], "claude-agent")
        self.assertEqual(self.body["modelID"], "claude-mythos-5-2")
        self.assertEqual(self.body["variant"], "high")
        self.assertEqual(self.body["directory"], "/work/sec")
        self.assertEqual(self.body["promptedBySessionId"], "ses_worker")
        self.assertEqual(self.titles, ["Switched to Mythos: “worker”"])
        # Same refused message is never handed off twice.
        self.look(refusal_model="claude-agent/claude-mythos-5-2")
        self.assertEqual(self.stops, [])
        # Lead on Opus hits safety filter -> switches to Mythos too.
        self.end("ses_lead", "failed")
        self.messages["ses_lead"].append(dict(
            id="msg_ref2", type="assistant", time={"created": self.now}, finish="error",
            model={"id": "claude-opus-5-6", "providerID": "claude-agent", "variant": "xhigh"},
            error={"type": "provider.content-filter", "message": "Opus's safeguards flagged this message."},
        ))
        self.look(refusal_model="claude-agent/claude-mythos-5-2")
        self.assertEqual(self.stops, ["ses_lead send"])
        self.assertEqual(self.body["variant"], "xhigh")
        self.assertEqual(self.titles[-1], "Switched to Mythos: “lead”")

    def test_mythos_refusal_does_not_loop_and_failed_handoff_alerts(self):
        self.look(refusal_model="claude-agent/claude-mythos-5-2")
        # Already on Mythos -> no handoff, reports normal Broke off card after second look.
        self.end("ses_lead", "failed")
        self.messages["ses_lead"].append(dict(
            id="msg_m1", type="assistant", time={"created": self.now}, finish="error",
            model={"id": "claude-mythos-5-2", "providerID": "claude-agent", "variant": "high"},
            error={"type": "provider.content-filter", "message": "blocked"},
        ))
        self.look(refusal_model="claude-agent/claude-mythos-5-2")
        self.look(refusal_model="claude-agent/claude-mythos-5-2")
        self.assertEqual(self.stops, [])
        self.assertEqual(self.titles, ["Broke off: “lead”"])
        # Failed Mythos handoff (e.g. out of allowance 429) alerts clearly.
        self.add("ses_other")
        self.look(refusal_model="claude-agent/claude-mythos-5-2")
        self.stubborn = "ses_other"
        self.end("ses_other", "failed")
        self.messages["ses_other"].append(dict(
            id="msg_m2", type="assistant", time={"created": self.now}, finish="error",
            model={"id": "claude-opus-5-6", "providerID": "claude-agent", "variant": "high"},
            error={"type": "provider.content-filter", "message": "cyber_policy"},
        ))
        self.look(refusal_model="claude-agent/claude-mythos-5-2")
        self.assertEqual(self.titles[-1], "Refusal handoff failed: “other”")

    def test_trouble_stops_nothing(self):
        self.use("ses_lead", 900)
        self.look()  # Work from before this run doesn't count.
        self.use("ses_lead", -800)
        self.add("ses_gone", parentID="ses_lead")
        self.look()
        del self.rows["ses_gone"]
        self.look()
        self.assertEqual((self.titles, self.stops), ([], []))
        with self.assertRaises(TimeoutError):
            every_run.look(self.path, LIMITS, 1800, self.now, lambda *_: (_ for _ in ()).throw(TimeoutError()))
        self.assertEqual(self.look()["ses_lead"]["stopped"], None)

    def test_a_message_waits_until_nod_takes_it(self):
        every_run.tell(self.path, "Stopped: x", "ses_x", "why")
        with patch.dict("os.environ", NOD_SERVER="http://nod"), patch("nod.send", side_effect=OSError):
            self.assertRaises(OSError, nod.deliver, self.path)
        with patch.dict("os.environ", NOD_SERVER="http://nod"), patch("nod.send") as send:
            nod.deliver(self.path)
            nod.deliver(self.path)
        self.assertEqual(send.call_count, 1)

    def test_a_card_nod_refuses_does_not_hold_up_the_rest(self):
        every_run.tell(self.path, "Bad", "ses_x", "why")
        every_run.tell(self.path, "Good", "ses_y", "why")
        for code, tries, left in ((401, 1, 2), (503, 1, 2), (422, 2, 0)):  # A wrong key or a server that's down: they wait.
            refused = [HTTPError("", code, "no", {}, None), None]
            with patch.dict("os.environ", NOD_SERVER="http://nod"), patch("nod.send", side_effect=refused) as send:
                try:
                    nod.deliver(self.path)
                except HTTPError:
                    pass
            self.assertEqual((send.call_count, len(json.loads(self.path.read_text())["unsent"])), (tries, left))


if __name__ == "__main__":
    unittest.main()
