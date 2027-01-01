import json
import socket
import stat
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

import space


class SpaceTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state, self.folder = Path(tmp.name) / "state.json", Path(tmp.name) / "tmp"
        (self.folder / "opencode/big").mkdir(parents=True)
        (self.folder / "opencode/big/core").write_bytes(b"x" * 200_000)
        (self.folder / "opencode/big/new").write_text("x")
        (self.folder / "opencode/forgotten").mkdir()
        (self.folder / "opencode/forgotten/file").write_text("x")
        (self.folder / "small").write_text("x")
        (self.folder / "terminal").mkdir()
        with socket.socket(socket.AF_UNIX) as s:
            s.bind(str(self.folder / "terminal/s"))

        self.asked = []

    def request(self, method, path, body=None):
        if path.endswith("/active"):
            return {"data": {"ses_a": {}}}
        self.asked.append((path, body))

    def look(self, free):
        with patch("shutil.disk_usage", return_value=type("Disk", (), dict(total=100, free=free))):
            space.look(self.folder, self.state, self.request)
        return [m["text"] for m in json.loads(self.state.read_text()).get("unsent", [])]

    def test_warns_once_and_names_the_biggest(self):
        self.assertEqual(self.look(20), [])
        text, = self.look(14)
        self.assertIn("The biggest: opencode/big", text)
        self.assertEqual(len(self.look(5)), 1)
        (path, body), = self.asked  # Once.
        self.assertEqual((path, body["resume"]), ("/api/session/ses_a/synthetic", False))
        self.assertIn("opencode/big", body["text"])
        self.look(50)
        self.assertEqual(len(self.look(10)), 2)

    def test_warns_again_when_it_gets_worse_but_not_when_it_hovers(self):
        self.assertEqual([len(self.look(free)) for free in (14, 16, 14, 4, 6, 4, 25, 14)], [1, 1, 1, 2, 2, 2, 2, 3])

    def test_data_disk_warns_and_touches_nothing(self):
        def look(free):
            with patch("shutil.disk_usage", return_value=type("Disk", (), dict(total=100e9, free=free * 1e9))):
                space.look_at_data(self.folder, self.state)
            return [m["text"] for m in json.loads(self.state.read_text()).get("unsent", [])] if self.state.exists() else []
        before = sorted(self.folder.rglob("*"))
        self.assertEqual(look(50), [])
        text, = look(14)
        self.assertIn("14 GB of 100 GB", text)
        self.assertEqual([len(look(free)) for free in (16, 14, 4)], [1, 1, 2])
        self.assertEqual((sorted(self.folder.rglob("*")), self.asked), (before, []))

    def test_sweep_takes_a_whole_folder_or_nothing(self):
        old = time.time() - 9 * 86400
        with patch.object(Path, "lstat", autospec=True, side_effect=lambda p: self.aged(p, old)):
            space.sweep(self.folder, time.time() - space.FORGOTTEN)
        self.assertEqual(sorted(str(p.relative_to(self.folder)) for p in self.folder.rglob("*")),
                         ["opencode", "opencode/big", "opencode/big/core", "opencode/big/new", "terminal", "terminal/s"])

    def aged(self, path, old):
        """Everything is old, but one file in opencode/big, and a socket."""
        when = time.time() if path.name == "new" else old
        return type("Info", (), dict(st_mode=stat.S_IFSOCK if path.name == "s" else stat.S_IFREG, st_blocks=1, st_mtime=when, st_ctime=when))


if __name__ == "__main__":
    unittest.main()
