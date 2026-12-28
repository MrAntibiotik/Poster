"""Розклад наперед: кожне відео в черзі одразу отримує свій час публікації."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core import config  # noqa: E402
from tests.test_flow import FlowBase  # noqa: E402


class PlanTest(FlowBase):
    def plan(self, now):
        config.FAKE_NOW = now
        return [(Path(it["mp4"]).stem, config.fmt_when(self.cfg, ts, now) if ts else None)
                for it, ts in self.app.scheduler.projection(now)]

    def test_times_assigned_on_queue_and_spill_to_next_days(self):
        for n in "abcdefg":
            self.make_short(n, age=1000 - ord(n))
        config.FAKE_NOW = self.ts(11, "08:00")
        self.app.scheduler.scan()
        self.assertEqual(self.plan(self.ts(11, "08:00")), [
            ("a", "сьогодні 10:00 (11.11)"), ("b", "сьогодні 13:00 (11.11)"), ("c", "сьогодні 16:00 (11.11)"), ("d", "сьогодні 19:00 (11.11)"),
            ("e", "сьогодні 21:00 (11.11)"), ("f", "завтра 10:00 (12.11)"), ("g", "завтра 13:00 (12.11)")])
        msg = [s[1] for s in self.app.bot.tg.sent if s[0] == "text" and "Нові шортси в черзі: 7" in s[1]]
        self.assertEqual(len(msg), 1)
        self.assertIn("#1 Титул a → <b>сьогодні 10:00 (11.11)</b>", msg[0])
        self.assertIn("#7 Титул g → <b>завтра 13:00 (12.11)</b>", msg[0])
        # черга в Telegram теж показує час і назву (не ім'я файлу)
        self.assertIn("Титул a → <b>сьогодні 10:00 (11.11)</b>", self.app.queue_text())
        kb = self.app.bot.queue_keyboard(0)
        self.assertTrue(kb["inline_keyboard"][0][0]["text"].startswith("#1 Титул a · "))

    def test_slot_plan_shows_queue_items_and_status(self):
        for n in "ab":
            self.make_short(n, age=1000 - ord(n))
        self.app.scheduler.tick(self.ts(11, "09:00"))  # a сповіщено на 10:00
        plan = self.app.scheduler.slot_plan(self.ts(11, "09:00"), 4)
        self.assertEqual([(p["kind"], Path(p["item"]["mp4"]).stem if p["item"] else None) for p in plan],
                         [("notified", "a"), ("planned", "b"), ("empty", None), ("empty", None)])
        self.assertIn("#2 b — 📦 з черги", self.app.status_text())

    def test_game_of_ignores_tool_folders(self):
        from app.engine.scheduler import game_of
        r = Path("/r")
        self.assertEqual(game_of(r / "battle_02_dmg_5004" / "x.mp4", r), "")
        self.assertEqual(game_of(r / "job_20261111_171232" / "battle_03_dmg_5051" / "x.mp4", r), "")
        self.assertEqual(game_of(r / "WoT" / "battle_01_assist_6133" / "x.mp4", r), "WoT")
        self.assertEqual(game_of(r / "Мир танков" / "x.mp4", r), "Мир танков")

    def test_announce_says_what_is_ahead(self):
        for n in "abc":
            self.make_short(n, age=1000 - ord(n))
        config.FAKE_NOW = self.ts(11, "08:00")
        self.app.scheduler.scan()
        for n in "de":
            self.make_short(n, age=500 - ord(n))
        self.app.scheduler.scan()
        msg = [s[1] for s in self.app.bot.tg.sent if s[0] == "text" and "Нові шортси в черзі: 2" in s[1]][0]
        self.assertIn("#4 Титул d → <b>сьогодні 19:00 (11.11)</b>", msg)
        self.assertIn("Перед ними в черзі ще 3 — займають слоти: сьогодні 10:00, сьогодні 13:00, сьогодні 16:00", msg)

    def test_notification_matches_plan_and_skip_shifts(self):
        for n in "abc":
            self.make_short(n, age=1000 - ord(n))
        sch = self.app.scheduler
        sch.tick(self.ts(11, "09:00"))  # a -> 10:00 (уже сповіщено), b -> 13:00, c -> 16:00
        notified = self.app.db.items("status='notified'")[0]
        self.assertEqual((Path(notified["mp4"]).stem, notified["slot_at"]), ("a", self.ts(11, "10:00")))
        self.assertEqual(self.plan(self.ts(11, "09:00")), [("b", "сьогодні 13:00 (11.11)"), ("c", "сьогодні 16:00 (11.11)")])
        sch.tick(self.ts(11, "10:00"))  # a не підтверджено -> у кінець черги
        self.assertEqual(self.plan(self.ts(11, "10:00")),
                         [("b", "сьогодні 13:00 (11.11)"), ("c", "сьогодні 16:00 (11.11)"), ("a", "сьогодні 19:00 (11.11)")])
        sch.tick(self.ts(11, "12:00"))  # сповіщення 13:00 — саме для b
        notified = self.app.db.items("status='notified'")[0]
        self.assertEqual(Path(notified["mp4"]).stem, "b")

    def test_pause_and_manual_slot(self):
        self.make_short("a")
        self.make_short("b", age=110)
        config.FAKE_NOW = self.ts(11, "11:00")
        self.app.scheduler.scan()
        self.assertEqual(self.plan(self.ts(11, "11:00")), [("a", "сьогодні 13:00 (11.11)"), ("b", "сьогодні 16:00 (11.11)")])
        self.app.scheduler.add_manual_slot(30)  # 11:30
        self.assertEqual(self.plan(self.ts(11, "11:00")), [("a", "сьогодні 11:30 (11.11)"), ("b", "сьогодні 13:00 (11.11)")])
        self.app.db.set("paused", "1")
        self.assertEqual(self.plan(self.ts(11, "11:00")), [("a", None), ("b", None)])
        self.assertIn("на паузі", self.app.queue_text())

    def test_when_format(self):
        now = self.ts(11, "08:00")  # середа
        self.assertEqual(config.fmt_when(self.cfg, self.ts(13, "16:00"), now), "пт 13.11 16:00")


if __name__ == "__main__":
    unittest.main()


class ItemLabelTest(unittest.TestCase):
    def test_label_from_json_or_file(self):
        import json
        import tempfile
        from app.core.meta import item_label
        with tempfile.TemporaryDirectory() as t:
            js = Path(t) / "2026-12-22 07-27_x.json"
            js.write_text(json.dumps({"youtube": {"title": "PTZ 78 — 10 096 шкоди 🔥"}}), encoding="utf-8")
            it = {"json": str(js), "mp4": str(js.with_suffix(".mp4")), "title_override": None}
            self.assertEqual(item_label(it), "PTZ 78 — 10 096 шкоди")
            self.assertEqual(item_label(dict(it, title_override="ІС-7 — 6 000 засвіту")), "ІС-7 — 6 000 засвіту")
            self.assertEqual(item_label(dict(it, json=str(Path(t) / "nope.json"))), "2026-12-22 07-27_x")
            self.assertEqual(len(item_label(dict(it, title_override="Д" * 80), 30)), 30)


class SubsFirstTest(FlowBase):
    def test_subscriber_replays_go_first_and_skip_threshold(self):
        self.cfg["min_battle_value"] = 5000
        self.make_short("a_battle_01_dmg_6000")
        self.make_short("b_battle_01_dmg_7000")
        self.app.scheduler.scan(self.ts(11, "08:00"))
        self.make_short("replay_sub_11-1_x_battle_01_dmg_3000")      # слабший за поріг, але від підписника
        self.make_short("replay_sub_12-2_y_battle_01_dmg_8000")
        self.app.scheduler.scan(self.ts(11, "08:01"))
        names = [Path(it["mp4"]).stem for it in self.app.db.queue("short")]
        self.assertEqual(names, ["replay_sub_11-1_x_battle_01_dmg_3000", "replay_sub_12-2_y_battle_01_dmg_8000",
                                 "a_battle_01_dmg_6000", "b_battle_01_dmg_7000"])
        first = self.app.scheduler.projection()[0][0]
        self.assertTrue(Path(first["mp4"]).name.startswith("replay_sub_11-1"))
