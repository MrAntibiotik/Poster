"""Межа «бій від 5000»: слабкі бої не в черзі; підтверджені, ще не опубліковані — знову на погодження (раз)."""
import unittest
from pathlib import Path

from tests.test_flow import FlowBase


class BattleFilterTest(FlowBase):
    def ids(self, status):
        return sorted(i["id"] for i in self.app.db.items(f"status='{status}'"))

    def test_weak_hidden_strong_queued(self):
        self.make_short("rec_battle_01_dmg_3837")
        self.make_short("rec_battle_02_dmg_6133")
        self.make_short("rec_battle_03_dmg_900_assist_6500")
        self.make_short("my_own_clip")                      # не від Різака — без цифр, не чіпаємо
        self.app.scheduler.scan()
        names = {i["status"]: [] for i in self.app.db.items()}
        for i in self.app.db.items():
            names[i["status"]].append(i["mp4"].split("/")[-1].split("\\")[-1])
        self.assertEqual(names["hidden"], ["rec_battle_01_dmg_3837.mp4"])
        self.assertEqual(sorted(names["queued"]), ["my_own_clip.mp4", "rec_battle_02_dmg_6133.mp4",
                                                    "rec_battle_03_dmg_900_assist_6500.mp4"])

    def test_lower_limit_unhides(self):
        self.make_short("rec_battle_01_dmg_4500")
        self.app.scheduler.scan()
        self.assertEqual(len(self.ids("hidden")), 1)
        self.app.cfg["min_battle_value"] = 4000
        self.app.scheduler.scan()
        self.assertEqual(len(self.ids("hidden")), 0)
        self.assertEqual(len(self.ids("queued")), 1)

    def test_approved_stay_approved(self):
        """Підтверджені від 5000 лишаються підтвердженими (їх випускає разова публікація), слабкі — сховані."""
        self.app.cfg["min_battle_value"] = 0
        self.make_short("rec_battle_01_dmg_7000")
        self.make_short("rec_battle_03_dmg_2000")
        self.app.scheduler.scan()
        db = self.app.db
        a, c = [i["id"] for i in db.items(order="id")]
        db.update_item(a, status="approved")
        db.update_item(c, status="approved")
        self.app.cfg["min_battle_value"] = 5000
        self.app.scheduler.scan()
        self.assertEqual(db.get_item(a)["status"], "approved")
        self.assertEqual(db.get_item(c)["status"], "hidden")

    def test_retitle_and_reapprove(self):
        import json as _j
        db = self.app.db
        self.app.db.set("retitle_2112", "1")              # перший скан — без переназви
        self.make_short("rec_battle_01_dmg_7000")
        self.make_short("rec_battle_02_dmg_8000")
        self.app.scheduler.scan()
        a, b = [i["id"] for i in db.items(order="id")]
        for i, st in ((a, "notified"), (b, "queued")):
            it = db.get_item(i)
            data = _j.loads(Path(it["json"]).read_text(encoding="utf-8"))
            data["youtube"]["title"] = "7 000 шкоди — WoT — епічний момент 🔥"
            data["tiktok"]["caption"] = "7 000 шкоди — WoT — епічний момент 🔥 #wot"
            Path(it["json"]).write_text(_j.dumps(data, ensure_ascii=False), encoding="utf-8")
            db.update_item(i, status=st)
        db.set("retitle_2112", None)
        self.app.scheduler.scan()
        data = _j.loads(Path(db.get_item(a)["json"]).read_text(encoding="utf-8"))
        self.assertEqual(data["youtube"]["title"], "7 000 шкоди")
        self.assertEqual(data["tiktok"]["caption"], "7 000 шкоди #wot")
        self.assertEqual(db.get_item(a)["status"], "queued")      # знову на погодження
        self.assertLess(db.get_item(a)["qpos"], db.get_item(b)["qpos"])   # першим

    def test_extra_channel_no_limit(self):
        from app.core.config import load_config
        import json
        p = self.tmp / "config.json"
        raw = json.loads(p.read_text(encoding="utf-8"))
        raw["channel"] = {"key": "en", "name": "EN"}
        p.write_text(json.dumps(raw), encoding="utf-8")
        self.assertEqual(load_config(p)["min_battle_value"], 0)
        self.assertEqual(self.cfg["min_battle_value"], 5500)
        raw.pop("channel")
        raw["min_battle_value"] = 5000                          # старе збережене 5000 → 5500 (рішення 29.12)
        p.write_text(json.dumps(raw), encoding="utf-8")
        self.assertEqual(load_config(p)["min_battle_value"], 5500)
        raw["min_battle_value"] = 6000
        p.write_text(json.dumps(raw), encoding="utf-8")
        self.assertEqual(load_config(p)["min_battle_value"], 6000)


if __name__ == "__main__":
    unittest.main()
