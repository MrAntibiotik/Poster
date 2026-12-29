"""Рішення користувача 29.12: поки йде гра — Poster нічого не завантажує й не публікує."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.system import power  # noqa: E402
from tests.test_flow import FlowBase  # noqa: E402

_orig = power.running_processes


class GamingPauseTest(FlowBase):
    def setUp(self):
        super().setUp()
        self.procs = set()
        power.running_processes = lambda *a: self.procs
        self.sch = self.app.scheduler

    def tearDown(self):
        power.running_processes = _orig
        super().tearDown()

    def test_no_scan_no_publish_while_game(self):
        self.procs = {"worldoftanks.exe"}
        self.make_short("a")
        self.sch.tick(self.ts(11, "09:00"))
        self.assertEqual(self.app.db.get("gaming"), "1")
        self.assertEqual(self.app.db.items(), [])               # навіть папку не скануємо (ffprobe)
        self.assertTrue(any("Йде гра" in str(m) for m in self.app.bot.tg.sent))
        self.procs = set()
        self.sch.tick(self.ts(11, "09:01"))
        self.assertIsNone(self.app.db.get("gaming"))
        self.assertEqual(len(self.app.db.items()), 1)

    def test_approved_waits_for_game_end(self):
        self.make_short("a")
        self.sch.tick(self.ts(11, "09:00"))
        it = self.app.db.items("status='notified'")[0]
        self.app.db.update_item(it["id"], status="approved")
        self.procs = {"worldoftanks.exe"}
        self.sch.tick(self.ts(11, "10:00"))                     # слот настав, але гра
        self.assertEqual(self.app.db.get_item(it["id"])["status"], "approved")
        self.app.publisher.start(it["id"])                      # навіть вручну — після гри
        self.assertEqual(self.app.db.get_item(it["id"])["status"], "publishing")
        self.assertFalse(self.app.publisher.is_active(it["id"]))
        self.procs = set()
        self.sch.tick(self.ts(11, "10:30"))
        self.assertEqual(self.app.db.get_item(it["id"])["status"], "posted")

    def test_upload_stops_when_game_starts(self):
        self.app.db.set("gaming", "1")
        self.assertTrue(self.app.publisher.halted())
        self.app.db.set("gaming", None)
        self.assertFalse(self.app.publisher.halted())

    def test_setting_off(self):
        self.cfg["power"]["pause_while_gaming"] = False
        self.procs = {"worldoftanks.exe"}
        self.assertFalse(self.sch.update_gaming(self.ts(11, "09:00")))


if __name__ == "__main__":
    unittest.main()
