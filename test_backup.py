import json
import os
from pathlib import Path
import tempfile
import time
import unittest

import backup


class BackupTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.note, self.state = Path(tmp.name) / "backup", Path(tmp.name) / "state.json"

    def leave(self, text, hours=0):
        self.note.write_text(text + "\n")
        os.utime(self.note, (time.time() - hours * 3600,) * 2)

    def cards(self, looks=1):
        for _ in range(looks):
            backup.look(self.note, 26 * 3600, self.state)
        return [m["text"] for m in json.loads(self.state.read_text()).get("unsent", [])] if self.state.exists() else []

    def test_says_nothing_about_a_good_backup_or_none_ever(self):
        self.assertEqual(self.cards(300), [])
        self.leave("ok", 25)
        self.assertEqual(self.cards(300), [])

    def test_tells_each_failure_once(self):
        self.leave("the disk is full", 24)
        text, = self.cards(300)
        self.assertIn("the disk is full", text)
        self.leave("the disk is full")
        self.assertEqual(len(self.cards(3)), 2)

    def test_a_missing_backup_gets_an_hour_to_catch_up(self):
        self.leave("ok", 72)
        self.assertEqual(self.cards(backup.CATCH_UP - 1), [])
        self.leave("ok")
        self.assertEqual(self.cards(), [])
        self.leave("ok", 72)
        self.assertEqual(self.cards(backup.CATCH_UP - 1), [])
        text, = self.cards()
        self.assertIn("72 hours ago", text)
        self.assertEqual(len(self.cards(300)), 1)


if __name__ == "__main__":
    unittest.main()
