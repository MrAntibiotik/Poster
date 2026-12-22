"""Разова публікація 22.12: усе підтверджене, що є на момент старту, — по одному, пауза 5 хв."""
import json
import unittest
from datetime import datetime

from app.core.config import load_config
from tests.test_flow import FlowBase


class BurstTest(FlowBase):
    def at(self, h, m, d=22):
        return int(datetime(2026, 12, d, h, m, tzinfo=self.tz).timestamp())

    def setUp(self):
        super().setUp()
        (self.tmp / "Хайлайти").mkdir()
        cfg = json.loads((self.tmp / "config.json").read_text(encoding="utf-8"))
        cfg["highlights"] = {"enabled": True, "folder": str(self.tmp / "Хайлайти"), "slots": ["18:00"]}
        (self.tmp / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
        self.cfg = load_config(self.tmp / "config.json")
        self.app = self._app()
        self.app.cfg["min_battle_value"] = 0
        db = self.app.db
        self.app.db.set("burst_2212", "wait")           # скан без разової публікації
        for n in ("rec_battle_01_dmg_7000", "rec_battle_02_dmg_8000", "rec_battle_03_dmg_9000"):
            self.make_short(n)
        self.app.scheduler.scan()
        self.a, self.b, self.c = [i["id"] for i in db.items(order="id")]
        db.update_item(self.a, status="approved")
        db.update_item(self.b, status="approved")       # c — ще не підтверджено: не публікуємо
        hl = self.make_short("2026-12-20 · rec · battle_05_dmg_7412 · хайлайт", game="WoT")
        self.h = db.add_item(str(hl), str(hl.with_suffix(".json")), "WoT", kind="highlight",
                             disabled=["tiktok", "instagram", "facebook"])
        db.update_item(self.h, status="approved")
        hl2 = self.make_short("2026-12-20 · rec · battle_6_dmg_7000 · хайлайт · 2", game="WoT")
        self.h2 = db.add_item(str(hl2), str(hl2.with_suffix(".json")), "WoT", kind="highlight",
                              disabled=["tiktok", "instagram", "facebook"])   # не підтверджено — не чіпаємо
        db.set("burst_2212", None)

    def test_one_by_one_with_gap(self):
        db, tick = self.app.db, self.app.scheduler.tick
        tick(self.at(22, 0))
        self.assertEqual(db.get("burst_2212"), "on")
        self.assertEqual(db.get_item(self.a)["status"], "posted")
        self.assertEqual(db.get_item(self.b)["status"], "approved")
        tick(self.at(22, 1))
        tick(self.at(22, 4))
        self.assertEqual(db.get_item(self.b)["status"], "approved")   # пауза 5 хв ще не минула
        tick(self.at(22, 7))
        self.assertEqual(db.get_item(self.b)["status"], "posted")
        for m in (8, 14):
            tick(self.at(22, m))
        self.assertEqual(db.get_item(self.h)["status"], "posted")     # хайлайт теж
        for m in (15, 21):
            tick(self.at(22, m))
        self.assertEqual(db.get("burst_2212"), "done")
        self.assertEqual(db.get_item(self.c)["status"], "queued")    # непідтверджений шортс — не чіпали
        self.assertNotEqual(db.get_item(self.h2)["status"], "posted")   # непідтверджений хайлайт теж
        sent = " ".join(str(m) for m in self.app.bot.tg.sent)
        self.assertIn("Разова публікація", sent)
        self.assertIn("завершена: випущено 3 з 3", self.app.scheduler.burst_status(self.at(22, 22)))

    def test_status_while_running(self):
        tick = self.app.scheduler.tick
        tick(self.at(22, 0))
        tick(self.at(22, 1))
        st = self.app.scheduler.burst_status(self.at(22, 2))
        self.assertIn("випущено 1, залишилось 2", st)
        self.assertIn("наступне через", st)
        self.assertIn("Разова публікація йде", self.app.status_text())

    def test_only_what_was_approved_at_start(self):
        """Разово: підтверджене вже після старту в цей список не потрапляє; стара разова (21.12) не заважає."""
        db, tick = self.app.db, self.app.scheduler.tick
        db.set("burst_2112", "on")
        tick(self.at(22, 0))
        self.assertEqual(db.get("burst_2112"), "done")
        db.update_item(self.c, status="approved", slot_at=self.at(23, 50, d=23))
        for m in range(1, 40):
            tick(self.at(22, m))
        self.assertEqual(db.get("burst_2212"), "done")
        self.assertEqual(db.get_item(self.c)["status"], "approved")   # чекає свого часу, як завжди

    def test_held_item_does_not_block(self):
        """Відео з разової публікації поставили на «⏸ Пауза», поки воно «публікується» — йдемо далі."""
        db, sch = self.app.db, self.app.scheduler
        db.set("burst_2212", "on")
        db.set("burst_2212_list", f"{self.a},{self.b}")
        db.set("burst_last", str(self.a))
        db.update_item(self.a, status="publishing")
        db.set(f"held:{self.a}", 1)
        sch.run_burst(self.at(22, 0))
        self.assertIsNone(db.get("burst_last"))
        sch.run_burst(self.at(22, 6))
        self.assertEqual(db.get_item(self.b)["status"], "posted")

    def test_not_after_deadline(self):
        self.app.scheduler.tick(self.at(0, 30, d=24))
        self.assertEqual(self.app.db.get("burst_2212"), "expired")
        self.assertEqual(self.app.db.get_item(self.a)["status"], "approved")


if __name__ == "__main__":
    unittest.main()
