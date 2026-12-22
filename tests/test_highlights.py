"""Хайлайти: окрема черга й свій час, лише YouTube як звичайне відео (не Shorts)."""
from __future__ import annotations

import json
import os
import sys
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core import config  # noqa: E402
from app.core.config import load_config  # noqa: E402
from tests.test_flow import FlowBase  # noqa: E402


class HighlightTest(FlowBase):
    def setUp(self):
        super().setUp()
        self.hl_dir = self.tmp / "Хайлайти"
        self.hl_dir.mkdir()
        cfg = json.loads((self.tmp / "config.json").read_text(encoding="utf-8"))
        cfg["highlights"] = {"enabled": True, "folder": str(self.hl_dir), "slots": ["18:00"]}
        (self.tmp / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
        self.cfg = load_config(self.tmp / "config.json")
        self.app = self._app()

    def make_highlight(self, name, with_json=True, age=120):
        mp4 = self.hl_dir / f"{name}.mp4"
        mp4.write_bytes(name.encode("utf-8") * 64 + b"\x00" * 1024)  # різний вміст — не «дублікат»
        if with_json:
            mp4.with_suffix(".json").write_text(json.dumps({
                "status": "ready_to_post", "kind": "highlight",
                "youtube": {"title": f"Хайлайт {name}", "description": "Опис", "tags": ["wot"],
                            "hashtags": ["#wot"]},
            }, ensure_ascii=False), encoding="utf-8")
        old = time.time() - age
        for f in (mp4, mp4.with_suffix(".json")):
            if f.exists():
                os.utime(f, (old, old))
        return mp4

    def plan(self, now):
        config.FAKE_NOW = now
        return [(Path(it["mp4"]).stem, it["kind"], config.fmt_when(self.cfg, ts, now) if ts else None)
                for it, ts in self.app.scheduler.projection(now)]

    def test_own_lane_does_not_shift_shorts(self):
        self.make_short("a", age=300)
        self.make_highlight("h1", age=200)
        self.make_highlight("h2", age=100)
        self.make_short("b", age=50)
        config.FAKE_NOW = self.ts(11, "08:00")
        self.app.scheduler.scan()
        self.assertEqual(self.plan(self.ts(11, "08:00")), [
            ("a", "short", "сьогодні 10:00 (11.11)"),
            ("h1", "highlight", "сьогодні 18:00 (11.11)"),
            ("h2", "highlight", "завтра 18:00 (12.11)"),
            ("b", "short", "сьогодні 13:00 (11.11)")])
        h1 = next(i for i in self.app.db.queue() if Path(i["mp4"]).stem == "h1")
        self.assertEqual(sorted(h1["disabled"]), ["facebook", "instagram", "tiktok"])
        self.assertIn("🎞 хайлайт", self.app.queue_text())

    def say(self, text):
        self.app.bot.handle({"update_id": 1, "message": {"message_id": 70, "text": text,
                                                          "chat": {"id": 42, "type": "private"}}})

    def test_notify_and_publish_youtube_only(self):
        self.make_short("a")
        self.make_highlight("h1")
        sch = self.app.scheduler
        sch.tick(self.ts(11, "09:00"))  # шортс на 10:00
        sch.tick(self.ts(11, "17:00"))  # хайлайт на 18:00
        hl = [i for i in self.app.db.items("status='notified'") if i["kind"] == "highlight"]
        self.assertEqual(len(hl), 1)
        self.assertEqual(hl[0]["slot_at"], self.ts(11, "18:00"))
        caps = [s[1] for s in self.app.bot.tg.sent if s[0] == "video" and "ХАЙЛАЙТ" in s[1]]
        self.assertEqual(len(caps), 1)
        item = hl[0]
        self.press(f"pub:{item['id']}", self.app.db.get_item(item["id"]))
        self.assertIn("назву", self.app.bot.tg.sent[-1][1])  # хайлайт: спершу назва
        self.say("Мій хайлайт")
        self.assertIn("прев'ю", self.app.bot.tg.sent[-1][1])  # далі — прев'ю
        self.say("-")  # без прев'ю
        self.app.bot.handle({"update_id": 1, "callback_query": {"id": "c", "data": f"tk:{item['id']}",
                             "message": {"message_id": 999, "chat": {"id": 42}, "text": ""}}})
        sch.tick(self.ts(11, "18:00"))
        item = self.app.db.get_item(item["id"])
        self.assertEqual(item["status"], "posted")
        self.assertEqual(list(item["results"]), ["youtube"])

    def cb(self, data):
        self.app.bot.handle({"update_id": 1, "callback_query": {"id": "c", "data": data,
                             "message": {"message_id": 999, "chat": {"id": 42}, "text": ""}}})

    def test_highlights_button_list_and_publish_now(self):
        self.make_short("a")
        self.make_highlight("h1", age=200)
        self.make_highlight("h2", age=100)
        config.FAKE_NOW = self.ts(11, "08:00")
        self.app.scheduler.scan()
        self.say("🎞 Хайлайти")
        text = self.app.bot.tg.sent[-1][1]
        self.assertIn("Хайлайти в черзі: 2", text)
        self.assertIn("Хайлайт h1", text)
        self.assertNotIn("Титул a", text)
        h2 = next(i for i in self.app.db.queue() if Path(i["mp4"]).stem == "h2")
        self.cb(f"hlt:{h2['id']}")
        self.assertIn("18:00", self.app.bot.tg.sent[-1][1] + str(self.app.bot.tg.sent[-1]))  # слоти хайлайтів
        self.cb(f"hln:{h2['id']}")
        for _ in range(4):    # хайлайт: назва / прев'ю, якщо програма питає
            st = self.app.bot.dialog_get(42)
            if not st:
                break
            self.say("-" if "прев" in self.app.bot.tg.sent[-1][1] else "Мій хайлайт")
            if self.app.db.get_item(h2["id"])["status"] == "approved":
                self.cb(f"tn:{h2['id']}")
        item = self.app.db.get_item(h2["id"])
        self.assertEqual(item["status"], "posted", self.app.bot.tg.sent[-3:])
        self.assertEqual(list(item["results"]), ["youtube"])

    def test_published_highlight_repeat_on_youtube(self):
        self.make_highlight("h1")
        config.FAKE_NOW = self.ts(11, "08:00")
        self.app.scheduler.scan()
        h = self.app.db.queue()[0]
        self.cb(f"hln:{h['id']}")
        for _ in range(4):
            if not self.app.bot.dialog_get(42):
                break
            self.say("-" if "прев" in self.app.bot.tg.sent[-1][1] else "Мій хайлайт")
            if self.app.db.get_item(h["id"])["status"] == "approved":
                self.cb(f"tn:{h['id']}")
        first = self.app.db.get_item(h["id"])["results"]["youtube"]["id"]
        pubs = lambda: len(self.app.db.q("SELECT 1 FROM events WHERE item_id=? AND kind='published'", (h["id"],)))  # noqa: E731
        self.assertEqual(pubs(), 1)
        self.say("🎞 Хайлайти")
        self.assertIn(f"hlr:{h['id']}", str(self.app.bot.tg.sent[-1]))
        self.cb(f"hlr:{h['id']}")
        self.assertIn("друге відео", self.app.bot.tg.sent[-1][1])          # спершу питаємо
        self.assertEqual(self.app.db.get_item(h["id"])["results"]["youtube"]["id"], first)
        self.cb(f"hlry:{h['id']}")
        item = self.app.db.get_item(h["id"])
        self.assertEqual(item["status"], "posted")
        self.assertEqual(pubs(), 2)                                            # завантажено ще раз
        self.assertEqual(list(item["results"]), ["youtube"])

    def test_thumbnail_from_chat(self):
        import shutil
        import subprocess
        if not shutil.which("ffmpeg"):
            self.skipTest("потрібен ffmpeg")
        self.make_highlight("h1")
        sch = self.app.scheduler
        sch.tick(self.ts(11, "17:00"))
        item = [i for i in self.app.db.items("status='notified'") if i["kind"] == "highlight"][0]
        src = self.tmp / "pic.png"
        subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "color=red:s=1920x1080",
                        "-frames:v", "1", str(src)], check=True)
        self.app.bot.tg.download = lambda file_id, dest: (Path(dest).parent.mkdir(parents=True, exist_ok=True),
                                                          shutil.copy(src, dest))[1]
        self.press(f"pub:{item['id']}", self.app.db.get_item(item["id"]))
        self.say("Назва")
        self.app.bot.handle({"update_id": 2, "message": {"message_id": 77, "chat": {"id": 42, "type": "private"},
                                                          "photo": [{"file_id": "small"}, {"file_id": "big"}]}})
        thumb = self.app.db.get(f"thumb:{item['id']}")
        self.assertTrue(thumb and Path(thumb).exists() and Path(thumb).stat().st_size < 2 * 1024 * 1024)
        self.assertIn("Крок 3/3", self.app.bot.tg.sent[-1][1])  # далі — час публікації

    def test_extra_channel_never_takes_highlights(self):
        from app.core import config as C
        raw = json.loads((self.tmp / "config.json").read_text(encoding="utf-8"))
        self.make_highlight("h1")
        self.app.scheduler.scan()
        hl = self.app.db.queue("highlight")
        self.assertTrue(hl)  # «основний канал» узяв хайлайт
        raw["channel"] = {"key": "en"}
        raw.pop("highlights", None)
        (self.tmp / "config.json").write_text(json.dumps(raw), encoding="utf-8")
        cfg = C.load_config(self.tmp / "config.json")
        self.assertFalse(cfg["highlights"]["enabled"])  # EN-канал без явного налаштування — без хайлайтів
        self.cfg["highlights"]["enabled"] = False
        self.app.scheduler.scan()
        it = self.app.db.get_item(hl[0]["id"])
        self.assertEqual(it["status"], "missing")
        self.assertTrue(Path(it["mp4"]).exists())  # файл лишився для основного каналу

    def test_auto_json_without_shorts_tag(self):
        self.make_highlight("2026-11-13 23-38 · rec1 · 05_бій5 · хайлайт", with_json=False)
        config.FAKE_NOW = self.ts(11, "08:00")
        self.app.scheduler.scan()
        it = self.app.db.queue("highlight")[0]
        data = json.loads(Path(it["json"]).read_text(encoding="utf-8"))
        self.assertEqual(data["kind"], "highlight")
        self.assertNotIn("#shorts", json.dumps(data, ensure_ascii=False).lower())
        self.assertFalse(data.get("auto_generated"))  # ШІ для Shorts хайлайти не переписує

    def test_same_time_as_short_slot_moves_one_minute(self):
        cfg = json.loads((self.tmp / "config.json").read_text(encoding="utf-8"))
        cfg["highlights"]["slots"] = ["13:00"]
        (self.tmp / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
        self.cfg = load_config(self.tmp / "config.json")
        self.app = self._app()
        self.make_highlight("h1")
        config.FAKE_NOW = self.ts(11, "08:00")
        self.app.scheduler.scan()
        self.assertEqual(self.plan(self.ts(11, "08:00")), [("h1", "highlight", "сьогодні 13:01 (11.11)")])


class YouTubeHighlightBody(unittest.TestCase):
    def test_regular_video_no_shorts(self):
        from app.core.meta import PostMeta
        from app.platforms.youtube import YouTube
        cfg = {"platforms": {"youtube": {"privacy": "private", "add_shorts_hashtag": True, "category_id": "20"}},
               "paths": {"tokens": "/tmp"}, "secrets": {},
               "highlights": {"privacy": "unlisted", "category_id": "20"}}
        yt = YouTube(cfg)
        sent = {}

        class Req:
            def next_chunk(self, num_retries=0):
                return None, {"id": "VID", "status": {"privacyStatus": "unlisted"}}

        class Videos:
            def insert(self, part, body, media_body, notifySubscribers):
                sent.update(body)
                return Req()

        yt._api = lambda: SimpleNamespace(videos=lambda: Videos())
        import googleapiclient.http as gh
        orig = gh.MediaFileUpload
        gh.MediaFileUpload = lambda *a, **k: SimpleNamespace(_fd=None)
        try:
            out = yt.publish("x.mp4", PostMeta(yt_title="Бій #shorts", yt_description="Опис",
                                               hashtags=["#wot", "#shorts"], kind="highlight"))
        finally:
            gh.MediaFileUpload = orig
        self.assertEqual(out["url"], "https://youtu.be/VID")
        self.assertNotIn("#shorts", (sent["snippet"]["title"] + sent["snippet"]["description"]).lower())
        self.assertEqual(sent["status"]["privacyStatus"], "unlisted")

    def test_youtube_upload_reports_progress(self):
        """Кожен шматок завантаження — «живе» підтвердження (картка не пише «можливо, зависло»)."""
        from types import SimpleNamespace
        from app.core.meta import PostMeta
        from app.platforms.youtube import YouTube
        yt = YouTube({"platforms": {"youtube": {}}, "paths": {"tokens": "/tmp"}, "secrets": {}})
        beats = []
        yt.report = beats.append
        chunks = iter([(SimpleNamespace(progress=lambda: 0.3), None), (SimpleNamespace(progress=lambda: 0.7), None),
                       (None, {"id": "V"})])

        class Req:
            def next_chunk(self, num_retries=0):
                return next(chunks)

        yt._api = lambda: SimpleNamespace(videos=lambda: SimpleNamespace(insert=lambda **k: Req()))
        import googleapiclient.http as gh
        orig = gh.MediaFileUpload
        gh.MediaFileUpload = lambda *a, **k: SimpleNamespace(_fd=None)
        try:
            yt.publish("x.mp4", PostMeta(yt_title="T", yt_description="D"))
        finally:
            gh.MediaFileUpload = orig
        self.assertEqual(len(beats), 3)
        self.assertTrue(all(b.startswith("завантажую на YouTube") for b in beats))

    def test_youtube_upload_stops_on_pause(self):
        from types import SimpleNamespace
        from app.core.meta import PostMeta
        from app.platforms import Stopped
        from app.platforms.youtube import YouTube
        yt = YouTube({"platforms": {"youtube": {}}, "paths": {"tokens": "/tmp"}, "secrets": {}})
        n = []

        class Req:
            def next_chunk(self, num_retries=0):
                n.append(1)
                return SimpleNamespace(progress=lambda: 0.1), None

        yt._api = lambda: SimpleNamespace(videos=lambda: SimpleNamespace(insert=lambda **k: Req()))
        yt.should_stop = lambda: len(n) >= 2
        import googleapiclient.http as gh
        orig = gh.MediaFileUpload
        gh.MediaFileUpload = lambda *a, **k: SimpleNamespace(_fd=None)
        try:
            with self.assertRaises(Stopped):
                yt.publish("x.mp4", PostMeta(yt_title="T", yt_description="D"))
        finally:
            gh.MediaFileUpload = orig
        self.assertEqual(len(n), 2)


if __name__ == "__main__":
    unittest.main()


class HighlightDescriptionTest(unittest.TestCase):
    RAW = ("Хайлайт бою: 5717 шкоди і 4411 засвіту. Найяскравіші моменти — на початку відео.\n\n"
           "Підпишись — підтримай ветерана 🎖️❤️\n\n#worldoftanks")

    def cfg(self, description="", battle=True):
        return {"highlights": {"description": description, "battle_line": battle},
                "always_hashtags": {"tags": ["#wot", "#wotua", "#mrantibiotik", "#танки"]}}

    def test_channel_description_with_battle_line_and_all_tags(self):
        from app.core.meta import PostMeta, highlight_description
        meta = PostMeta(yt_title="Бій #wot #wotua #mrantibiotik #танки", yt_description=self.RAW,
                        hashtags=["#worldoftanks", "#shorts"])
        d = highlight_description(meta, self.cfg("🔴 Стрім українською щодня.\n\n🔹 Twitch — https://x"), self.RAW)
        self.assertTrue(d.startswith("Хайлайт бою: 5717 шкоди і 4411 засвіту."))
        self.assertIn("🔴 Стрім українською щодня.\n\n🔹 Twitch — https://x", d)
        self.assertNotIn("Підпишись — підтримай ветерана", d)          # опис від різака замінено описом каналу
        self.assertTrue(d.endswith("#wot #wotua #mrantibiotik #танки #worldoftanks"))
        self.assertNotIn("#shorts", d.lower())

    def test_without_battle_line(self):
        from app.core.meta import PostMeta, highlight_description
        d = highlight_description(PostMeta(yt_title="Бій", yt_description=self.RAW), self.cfg("Мій канал", battle=False), self.RAW)
        self.assertTrue(d.startswith("Мій канал"))

    def test_empty_setting_keeps_cutter_text_but_adds_tags(self):
        from app.core.meta import PostMeta, highlight_description
        d = highlight_description(PostMeta(yt_title="Бій", yt_description=self.RAW), self.cfg(), self.RAW)
        self.assertIn("Підпишись — підтримай ветерана", d)
        self.assertTrue(d.endswith("#wot #wotua #mrantibiotik #танки #worldoftanks"))
        self.assertEqual(d.count("#worldoftanks"), 1)
