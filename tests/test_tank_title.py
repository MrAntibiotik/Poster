"""Назва шортсу з танком від Різака: «Victorious — 6 133 шкоди»."""
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from app.core.meta import auto_meta_json, battle_tank, ensure_battle


class TankTitleTest(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def mp4(self, name, tank=None):
        p = self.d / f"{name}.mp4"
        p.write_bytes(b"x")
        if tank is not None:
            p.with_suffix(".battle.json").write_text(json.dumps({"tank": tank, "damage": 6133}), encoding="utf-8")
        return p

    def test_title_with_tank(self):
        p = self.mp4("rec_battle_01_dmg_6133", "Victorious")
        self.assertEqual(battle_tank(p), "Victorious")
        data = auto_meta_json(p, "WoT", {})
        self.assertEqual(data["youtube"]["title"], "Victorious — 6 133 шкоди")
        self.assertIn("Victorious — 6 133 шкоди", data["tiktok"]["caption"])

    def test_assist(self):
        p = self.mp4("rec_battle_02_dmg_900_assist_5200", "ІС-4")
        self.assertEqual(auto_meta_json(p, "WoT", {})["youtube"]["title"], "ІС-4 — 5 200 засвіту")

    def test_without_tank_as_before(self):
        p = self.mp4("rec_battle_01_dmg_6133")
        self.assertEqual(auto_meta_json(p, "WoT", {})["youtube"]["title"], "6 133 шкоди")   # без «епічний момент»
        p2 = self.mp4("rec_battle_03_dmg_7000", "")
        self.assertEqual(battle_tank(p2), "")

    def test_ensure_battle_for_ai(self):
        stat = ("dmg", 6133)
        self.assertEqual(ensure_battle("Неймовірний бій", stat, "Victorious"),
                         "Victorious — 6 133 шкоди — Неймовірний бій")
        self.assertEqual(ensure_battle("Victorious — 6 133 шкоди і камбек", stat, "Victorious"),
                         "Victorious — 6 133 шкоди і камбек")


if __name__ == "__main__":
    unittest.main()
