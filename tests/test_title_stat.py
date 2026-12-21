import unittest
from pathlib import Path

from app.core.meta import auto_meta_json, battle_stat, ensure_stat, highlight_meta_json


class TitleStatTest(unittest.TestCase):
    def test_bigger_of_damage_and_assist(self):
        self.assertEqual(battle_stat("rec_battle_02_assist_6133_dmg_1156"), ("assist", 6133))
        self.assertEqual(battle_stat("battle_01_dmg_3837"), ("dmg", 3837))
        self.assertIsNone(battle_stat("Камбек на прохорівці"))

    def test_number_added_once(self):
        self.assertEqual(ensure_stat("Тримав фланг сам", ("dmg", 3837)), "3 837 шкоди — Тримав фланг сам")
        self.assertEqual(ensure_stat("3 837 шкоди на Т-34", ("dmg", 3837)), "3 837 шкоди на Т-34")   # уже є — не дублюємо
        self.assertEqual(ensure_stat("3837 dmg!", ("dmg", 3837)), "3837 dmg!")
        self.assertEqual(ensure_stat("Clutch", ("assist", 6133), "en"), "6,133 spotting damage — Clutch")

    def test_auto_meta_and_highlight(self):
        js = auto_meta_json(Path("rec_battle_02_assist_6133_dmg_1156.mp4"), "WoT", {})
        self.assertEqual(js["youtube"]["title"], "6 133 засвіту")   # рішення 21.12: лише число й що зроблено
        hl = highlight_meta_json(Path("rec_battle_01_dmg_7412 · хайлайт.mp4"), {})
        self.assertTrue(hl["youtube"]["title"].startswith("7 412 шкоди"))

    def test_ai_title_gets_number(self):
        from unittest import mock

        from app.core import ai
        cfg = {"ai": {"enabled": True}, "secrets": {"GEMINI_API_KEY": "x"}, "ffprobe": "", "ffmpeg": "",
               "auto_meta": {"hashtags": {"*": []}}}
        resp = mock.Mock(status_code=200, headers={"content-type": "application/json"})
        resp.json.return_value = {"candidates": [{"content": {"parts": [{"text":
            '{"title": "Тримав фланг до кінця", "description": "", "hashtags": [], "tiktok": "", "instagram": ""}'}]}}]}
        with mock.patch.object(ai, "extract_frames", return_value=[]), \
                mock.patch.object(ai.requests, "post", return_value=resp) as post:
            out = ai.generate(cfg, "rec_battle_01_dmg_3837.mp4", "WoT")
        self.assertEqual(out["title"], "3 837 шкоди")   # рішення 21.12: назва — лише число й що зроблено
        prompt = post.call_args.kwargs["json"]["contents"][0]["parts"][-1]["text"]
        self.assertIn("3 837 шкоди", prompt)


if __name__ == "__main__":
    unittest.main()
