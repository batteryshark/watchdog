from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import tempfile
from threading import Thread
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

import every_run
from opencode_api import api
from watch import main, millis, serve, status, try_on

LIMITS = dict(timeout=3600, tokens=None, cached=None, worker_tokens=None, worker_cached=None)


class WatchTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder, self.stops = Path(tmp.name), []

    def test_signs_in_when_refused_and_again_after_a_restart(self):
        sessions, seen = set(), []

        class OpenChamber(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["content-length"])))
                seen.append(self.path)
                cookie = (self.headers["cookie"] or "").removeprefix("s=")
                if self.path == "/auth/session" and body == {"password": "a word"}:
                    sessions.add(str(len(seen)))
                    self.send_response(200)
                    self.send_header("set-cookie", f"s={len(seen)}; Path=/")
                else:
                    self.send_response(200 if cookie in sessions else 401)
                self.end_headers()
                self.wfile.write(b'{"interrupted":true}')

            def log_message(self, *args):
                pass

        server = HTTPServer(("127.0.0.1", 0), OpenChamber)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        Thread(target=server.serve_forever, daemon=True).start()
        password = self.folder / "password"
        password.write_text("a word\n")
        path = "/api/session/ses_worker/interrupt"
        with patch.dict("os.environ", WATCHDOG_SERVER=f"http://127.0.0.1:{server.server_port}",
                        OPENCHAMBER_UI_PASSWORD_FILE=str(password)):
            for _ in range(2):
                self.assertTrue(api("post", path)["interrupted"])
            self.assertEqual(seen, [path, "/auth/session", path, path])
            sessions.clear()
            self.assertTrue(api("post", path)["interrupted"])
            password.write_text("wrong")
            sessions.clear()
            with self.assertRaises(HTTPError):
                api("post", path)

    def request(self, method, path):
        if path.endswith("/active"):
            return {"data": {}}
        if method == "post":
            self.stops.append(path)
            return {"interrupted": False}
        if "/message" in path:
            return {"data": [], "cursor": {}}
        return {"data": dict(id="ses_a", title="a", time={"created": 1},
                             tokens={"input": 0, "output": 0, "reasoning": 0, "cache": {"read": 0, "write": 0}})}

    def test_try_stops_only_that_session_and_says_so_when_it_cannot(self):
        self.assertTrue(try_on("ses_a", self.request))
        self.assertEqual(self.stops, ["/api/session/ses_a/interrupt"])
        self.assertFalse(try_on("ses_a", self.refuse))

    def refuse(self, method, path):
        if method == "post":
            raise HTTPError(path, 500, "no", {}, None)
        return self.request(method, path)

    def test_the_service_carries_on_after_trouble_in_any_part(self):
        path = self.folder / "every-run.json"
        self.assertIn("hasn't looked", status(path))
        done = []
        with patch("watch.every_run.look", side_effect=TimeoutError), patch("watch.space.look", side_effect=OSError), \
             patch("watch.nod.deliver", side_effect=done.append), patch("watch.print"), \
             patch("watch.time.sleep", side_effect=[None, KeyboardInterrupt]), self.assertRaises(KeyboardInterrupt):
            serve(path, 15, LIMITS, folder="/tmp")
        self.assertEqual(done, [path, path])
        with patch("watch.nod.deliver"), patch("watch.print"), patch("watch.time.sleep", side_effect=KeyboardInterrupt), \
             self.assertRaises(KeyboardInterrupt):
            serve(path, 15, LIMITS, request=self.request)
        self.assertIn("last looked 0 seconds ago", status(path))

    def test_status_names_the_conversation(self):
        path = self.folder / "every-run.json"
        rows = {"ses_a": "Fix the\n\x1b\ud83dlogin page", "ses_b": ""}

        def request(method, where):
            if where.endswith("/active"):
                return {"data": {sid: {} for sid in rows}}
            sid = where.split("/")[3]
            return {"data": self.request(method, where)["data"] | dict(id=sid, title=rows[sid])}

        every_run.look(path, LIMITS, None, millis(), request)
        lines = status(path).splitlines()
        self.assertEqual(len(lines), 3)
        self.assertTrue(any(line.startswith("ses_a “Fix the login page” working 0.0 hours") for line in lines), lines)
        self.assertTrue(any(line.startswith("ses_b working 0.0 hours") for line in lines), lines)  # No title yet.

    def test_it_needs_a_limit(self):
        with patch("sys.argv", ["watch.py", "serve", "--quiet", "30m"]), patch("sys.stderr"), self.assertRaises(SystemExit):
            main()


if __name__ == "__main__":
    unittest.main()
