import json
from io import StringIO
import os
from pathlib import Path
import stat
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from opencode_api import api
from run_state import save
from watch import check, duration, main, register, serve


def session(sid, created=1, directory="/work", **extra):
    return dict(id=sid, time={"created": created}, location={"directory": directory}, **extra,
                tokens={"input": 0, "output": 0, "reasoning": 0, "cache": {"read": 0, "write": 0}})


class WatchTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "watch"
        self.lead = session("ses_lead")
        self.worker = session("ses_worker")
        self.local = session("ses_inference", directory="/work/local-inference")
        self.worker["tokens"]["input"] = 300_000
        self.local["tokens"]["cache"]["read"] = 9_000_000
        self.rows = [self.lead, self.local, self.worker, session("ses_old", parentID="ses_lead")]
        self.stops = []
        self.fault = None
        self.limits = dict(tokens=100_000, cached=2_000_000, timeout=None)
        self.started = register(self.path, "ses_lead", ["ses_worker", "ses_worker"],
                                self.limits, self.api)["armed"]

    def api(self, method, path):
        if method == "get":
            if path.startswith("/api/session/"):
                sid = path.split("/")[-1]
                return {"data": next(row for row in self.rows if row["id"] == sid)}
            if self.fault == "offline":
                raise TimeoutError
            if path == "/api/session?limit=100":
                return {"data": self.rows[:2], "cursor": {"next":"more+"}}
            if path != "/api/session?cursor=more%2B":
                raise AssertionError(path)
            return {"data": self.rows[2:], "cursor": {}}
        self.assertEqual(method, "post")
        self.assertRegex(path, r"^/api/session/ses_\w+/interrupt$")
        sid = path.split("/")[3]
        self.stops.append(sid)
        owner, = (run for run in self.read_all().values() if sid in run["last"])
        self.assertNotIn(owner["status"], ["armed", "checking"] if self.fault != "storage" else ["armed"])
        if sid == self.fault:
            raise TimeoutError
        return {"interrupted": True}

    def read_all(self):
        return json.loads(self.path.read_text())

    def read(self):
        return self.read_all()["ses_lead"]

    def check(self):
        return check(self.path, self.api)["ses_lead"]

    def test_combined_limit_and_restart(self):
        child = session("ses_own", self.started + 1, metadata={
            "openchamber": {"kind": "operator-child", "parentID": "ses_worker"}})
        grandchild = session("ses_grand", self.started + 2, parentID="ses_own")
        self.rows += [grandchild, child, session("ses_other", self.started + 3, parentID="ses_inference")]
        self.lead["tokens"]["input"] = 50_000
        self.worker["tokens"]["output"] = 20_000
        child["tokens"]["reasoning"] = 29_999
        self.assertEqual(self.check()["totals"], [99_999, 0])
        self.assertEqual(self.check()["totals"], [99_999, 0])
        self.assertFalse(self.stops)
        grandchild["tokens"]["output"] = 1
        self.assertEqual(self.check()["status"], "tokens")
        self.assertCountEqual(self.stops, ["ses_lead", "ses_worker", "ses_own", "ses_grand"])
        self.stops.clear()
        self.rows.append(session("ses_late", self.started + 5, parentID="ses_lead"))
        self.assertEqual(self.check()["status"], "tokens")
        self.assertCountEqual(self.stops, ["ses_lead", "ses_worker", "ses_own", "ses_grand", "ses_late"])
        with self.assertRaises(ValueError):
            register(self.path, "ses_lead", [], self.limits, self.api)

    def test_cache_limit_retry_interrupt(self):
        self.lead["tokens"]["cache"]["read"] = 1_999_999
        self.assertEqual(self.check()["status"], "armed")
        self.worker["tokens"]["cache"]["read"] = 1
        self.fault = "ses_lead"
        with self.assertRaises(RuntimeError):
            self.check()
        self.assertEqual(self.read()["status"], "cached")
        self.assertCountEqual(self.stops, ["ses_lead", "ses_worker"])
        self.fault = None
        self.assertEqual(self.check()["totals"], [0, 2_000_000])
        self.assertEqual(len(self.stops), 4)

    def assert_closed(self, expected=("ses_lead", "ses_worker")):
        with self.assertRaises(RuntimeError):
            self.check()
        self.assertEqual(self.read()["status"], "tracking failed")
        self.assertCountEqual(self.stops, expected)

    def test_regression(self):
        self.worker["tokens"]["input"] -= 1
        self.assert_closed()

    def test_malformed(self):
        self.lead["tokens"]["reasoning"] = False
        self.assert_closed()

    def test_missing(self):
        self.rows.remove(self.worker)
        self.assert_closed(["ses_lead"])

    def test_outage(self):
        self.fault = "offline"
        self.assert_closed()
        self.fault = None
        self.assertEqual(self.check()["status"], "tracking failed")

    def test_incomplete_check(self):
        save(self.path, {"ses_lead": {**self.read(), "status": "checking"}})
        self.assertEqual(self.check()["status"], "interrupted check")
        self.assertEqual(self.stops, ["ses_lead", "ses_worker"])

    def test_cli_transport(self):
        with patch.dict("os.environ", OPENCODE_BIN="/fake/bin/opencode"), \
             patch("opencode_api.subprocess.run") as command:
            command.return_value.stdout = b'{"interrupted":true}'
            path = "/api/session/ses_worker/interrupt"
            self.assertTrue(api("post", path)["interrupted"])
            command.assert_called_once_with(["/fake/bin/opencode", "api", "post", path],
                                            capture_output=True, check=True, timeout=10)

    def test_storage_failure_after_durable_marker(self):
        self.fault = "storage"
        def disk(path, state):
            if state["ses_lead"]["status"] == "checking":
                return save(path, state)
            raise OSError("simulated failure")
        with patch("watch.save", disk):
            with self.assertRaisesRegex(RuntimeError, "^stop persistence unconfirmed;"):
                self.check()
        self.assertEqual(self.read()["status"], "checking")
        self.assertCountEqual(self.stops, ["ses_lead", "ses_worker"])

    def test_directory_sync_failure_after_rename(self):
        sync = os.fsync

        def fail_after_replace(fd):
            if stat.S_ISDIR(os.fstat(fd).st_mode) and self.read()["status"] == "armed":
                raise OSError("directory sync failed")
            sync(fd)

        self.lead["tokens"]["input"] = 12
        with patch("run_state.os.fsync", fail_after_replace):
            with self.assertRaisesRegex(RuntimeError, "^latched; .*storage failed"):
                self.check()
        self.assertEqual(self.read()["status"], "storage failed")
        self.assertEqual(self.read()["totals"], [12, 0])
        self.assertEqual(self.stops, ["ses_lead", "ses_worker"])
        self.stops.clear()
        self.assertEqual(self.check()["status"], "storage failed")
        self.assertEqual(self.stops, ["ses_lead", "ses_worker"])

    def test_time_only_restart_and_distinct_runs(self):
        second = session("ses_second")
        del second["tokens"]
        self.rows.append(second)
        limits = dict(timeout=duration("30m"), tokens=None, cached=None)
        with patch("watch.millis", return_value=5000):
            register(self.path, "ses_second", [], limits, self.api)
        with patch("watch.millis", return_value=1804999):
            self.assertEqual(check(self.path, self.api)["ses_second"]["status"], "armed")
        with patch("watch.millis", return_value=1805000):
            self.assertEqual(check(self.path, self.api)["ses_second"]["status"], "timeout")
        self.assertEqual(self.stops, ["ses_second"])
        self.assertEqual(self.read()["status"], "armed")
        self.assertEqual(duration("1h"), 3600)

    def test_independent_token_limits_and_rearm(self):
        for key in ["tokens", "cached"]:
            with self.subTest(limit=key):
                row = session("ses_" + key)
                self.rows.append(row)
                limits = dict(tokens=None, cached=None, timeout=3600 if key == "tokens" else None)
                limits[key] = 5
                register(self.path, row["id"], [], limits, self.api)
                row["tokens"]["input"] = 4 if key == "tokens" else 10**7
                row["tokens"]["cache"]["read"] = 4 if key == "cached" else 10**7
                self.assertEqual(check(self.path, self.api)[row["id"]]["status"], "armed")
                row["tokens"]["input"] += 1
                row["tokens"]["cache"]["read"] += 1
                self.assertEqual(check(self.path, self.api)[row["id"]]["status"], key)
                register(self.path, row["id"], [], {}, self.api, rearm=True)
                self.assertEqual(check(self.path, self.api)[row["id"]]["totals"], [0, 0])
        self.assertEqual(self.stops, ["ses_tokens", "ses_cached"])

    def test_manual_stop_before_listing_and_late_child(self):
        self.rows.append(session("ses_new", self.started + 7, parentID="ses_lead"))
        def observe(method, path):
            if path == "/api/session?limit=100":
                self.assertEqual(self.stops, ["ses_lead", "ses_worker"])
            return self.api(method, path)
        check(self.path, observe, stop="ses_lead")
        self.assertEqual(self.stops, ["ses_lead", "ses_worker", "ses_new"])
        self.stops.clear()
        self.assertEqual(self.check()["status"], "manual")
        self.assertCountEqual(self.stops, ["ses_lead", "ses_worker", "ses_new"])
        self.stops.clear()
        register(self.path, "ses_lead", [], {}, self.api, rearm=True)
        self.assertEqual(self.check()["status"], "armed")
        self.assertFalse(self.stops)

    def test_overlap_and_local_inference(self):
        self.rows.append(session("ses_pending", self.started + 1, parentID="ses_lead"))
        for sid in ["ses_worker", "ses_inference", "ses_pending"]:
            with self.assertRaises(ValueError):
                register(self.path, sid, [], self.limits, self.api)
        self.local.update(parentID="ses_lead", time={"created": self.started + 2})
        self.assertEqual(self.check()["totals"], [0, 0])
        self.worker["location"] = self.local["location"]
        self.assert_closed(["ses_lead", "ses_pending"])

    def test_service_retries_without_live_calls(self):
        self.fault = "offline"
        def wait(seconds):
            self.assertEqual(seconds, 15)
            if self.fault:
                self.fault = None
                return
            raise KeyboardInterrupt
        with patch("watch.time.sleep", wait), patch("watch.print"), self.assertRaises(KeyboardInterrupt):
            serve(self.path, 15, self.api)
        self.assertEqual(self.read()["status"], "tracking failed")
        self.assertCountEqual(self.stops, ["ses_lead", "ses_worker"] * 2)

    def test_malformed_metadata_stops_and_service_retries(self):
        bad = session("ses_bad", self.started + 1, metadata=["not an object"])
        self.rows.append(bad)

        def wait(seconds):
            if bad in self.rows:
                self.assertEqual(self.read()["status"], "tracking failed")
                self.assertEqual(self.stops, ["ses_lead", "ses_worker"])
                self.rows.remove(bad)
                return
            raise KeyboardInterrupt

        with patch("watch.time.sleep", wait), patch("watch.print"), self.assertRaises(KeyboardInterrupt):
            serve(self.path, 15, self.api)
        self.assertEqual(self.stops, ["ses_lead", "ses_worker"] * 2)

    def test_rearm_racing_a_stale_interrupt(self):
        def race(method, path):
            if path == "/api/session/ses_lead":
                register(self.path, "ses_lead", [], {}, self.api, rearm=True)
            return self.api(method, path)
        check(self.path, race, stop="ses_lead")
        self.assertEqual(self.read()["status"], "armed")
        self.assertEqual(self.stops, [])

    def test_cli_lifecycle_against_fake_opencode(self):
        self.path = self.path.parent / "watchdog/runs.json"
        def transport(command, **options):
            self.assertEqual(command[:2], ["/fake/bin/opencode", "api"])
            return SimpleNamespace(stdout=json.dumps(self.api(*command[2:])).encode())
        def cli(*args):
            with patch("sys.argv", ["watch.py", *args]), patch("sys.stdout", new_callable=StringIO) as out:
                main()
                return out.getvalue()
        with patch.dict("os.environ", OPENCODE_BIN="/fake/bin/opencode",
                        XDG_STATE_HOME=str(self.path.parent.parent)), \
             patch("opencode_api.subprocess.run", side_effect=transport) as command:
            self.assertIn("No runs", cli("status"))
            with self.assertRaises(ValueError):
                cli("register", "ses_lead")
            command.assert_not_called()
            cli("register", "ses_lead", "ses_worker", "--timeout", "1h", "--tokens", "9")
            self.assertIn("tokens=0/9", cli("status"))
            cli("stop", "ses_lead")
            self.assertEqual(self.stops, ["ses_lead", "ses_worker"])
            self.assertIn("manual", cli("status"))
            cli("rearm", "ses_lead")
            self.assertIn("armed", cli("status"))
            cli("unregister", "ses_lead")
            self.assertIn("No runs", cli("status"))
            command.reset_mock()
            self.assertEqual(check(self.path), {})
            command.assert_not_called()
