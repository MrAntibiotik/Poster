"""YouTube: обрив / повтор / «Пауза» продовжують ТОЙ САМИЙ запис (без нових «Обробка незабаром розпочнеться»);
разовий перезапуск YouTube для того, що з 21.12 так і не вийшло."""
import json
import time
import unittest
from datetime import datetime
from types import SimpleNamespace

from app.core.meta import PostMeta
from app.platforms.base import PublishError
from app.platforms.youtube import YouTube
from tests.test_flow import FlowBase


class Req:
    def __init__(self, script):
        self.script = script
        self.resumable_uri = None
        self._in_error_state = False
        self.calls = 0

    def next_chunk(self, num_retries=0):
        self.calls += 1
        step = self.script.pop(0)
        if self.resumable_uri is None:
            self.resumable_uri = "U-new"
        if isinstance(step, Exception):
            raise step
        return step


class YtResumeTest(unittest.TestCase):
    def setUp(self):
        import googleapiclient.http as gh
        self.gh, self.orig = gh, gh.MediaFileUpload
        gh.MediaFileUpload = lambda *a, **k: SimpleNamespace(_fd=None)
        self.yt = YouTube({"platforms": {"youtube": {}}, "paths": {"tokens": "/tmp"}, "secrets": {}})
        self.yt._sleep = lambda s: None
        self.store = {}
        self.yt.load_upload = lambda: self.store.get("s")
        self.yt.save_upload = lambda d: self.store.__setitem__("s", d)
        self.reqs = []

    def tearDown(self):
        self.gh.MediaFileUpload = self.orig

    def api(self, *scripts):
        scripts = list(scripts)

        def insert(**k):
            r = Req(scripts.pop(0))
            self.reqs.append(r)
            return r
        self.yt._api = lambda: SimpleNamespace(videos=lambda: SimpleNamespace(insert=insert))

    def publish(self):
        return self.yt.publish("x.mp4", PostMeta(yt_title="T", yt_description="D"))

    def test_network_drop_continues_same_upload(self):
        self.api([TimeoutError("timed out"), ConnectionResetError("reset"), (None, {"id": "V"})])
        out = self.publish()
        self.assertEqual(out["id"], "V")
        self.assertEqual(len(self.reqs), 1)            # один запис на YouTube, а не три
        self.assertEqual(self.reqs[0].calls, 3)
        self.assertIsNone(self.store["s"])              # завантажено — сеанс забуто

    def test_next_attempt_resumes_saved_session(self):
        self.store["s"] = {"uri": "U-old", "file": "x.mp4", "size": 0, "at": time.time() - 3600}
        self.api([(None, {"id": "V"})])
        self.publish()
        self.assertEqual(len(self.reqs), 1)
        self.assertEqual(self.reqs[0].resumable_uri, "U-old")
        self.assertTrue(self.reqs[0]._in_error_state)   # спершу питає YouTube, скільки вже дійшло

    def test_dead_session_starts_over(self):
        import httplib2
        from googleapiclient.errors import HttpError
        self.store["s"] = {"uri": "U-old", "file": "x.mp4", "size": 0, "at": time.time()}
        self.api([HttpError(httplib2.Response({"status": 404}), b"")], [(None, {"id": "V"})])
        self.assertEqual(self.publish()["id"], "V")
        self.assertEqual(len(self.reqs), 2)
        self.assertEqual(self.reqs[1].resumable_uri, "U-new")          # новий сеанс
        self.assertFalse(self.reqs[1]._in_error_state)

    def test_deleted_in_studio_starts_over(self):
        import httplib2
        from googleapiclient.errors import HttpError
        self.store["s"] = {"uri": "U-old", "file": "x.mp4", "size": 0, "at": time.time()}
        self.api([HttpError(httplib2.Response({"status": 403}), b"")], [(None, {"id": "V"})])
        self.assertEqual(self.publish()["id"], "V")
        self.assertEqual(len(self.reqs), 2)

    def test_highlight_chunks_500mb(self):
        sizes = []
        self.gh.MediaFileUpload = lambda *a, **k: sizes.append(k["chunksize"]) or SimpleNamespace(_fd=None)
        self.api([(None, {"id": "V"})], [(None, {"id": "V"})])
        self.yt.publish("x.mp4", PostMeta(yt_title="T", yt_description="D", kind="highlight"))
        self.publish()
        self.assertEqual(sizes, [16 * 2**20, 16 * 2**20])   # перший шматок помірний, далі — за швидкістю

    def test_chunk_adapts_to_speed_and_caps(self):
        """Шматок — на ~15 с за виміряною швидкістю, але не більше 500 МБ (хайлайт) і не менше 8 МБ."""
        media = SimpleNamespace(_fd=None, _chunksize=0)

        def mk(*a, **k):
            media._chunksize = k["chunksize"]
            return media
        self.gh.MediaFileUpload = mk
        seen = []
        clock = iter([0, 1, 1, 2, 2, 40, 40, 41])   # перший шматок 16 МБ за 1 с

        def chunk(**k):
            seen.append(media._chunksize)
            return (SimpleNamespace(progress=lambda: 0.5), None) if len(seen) < 3 else (None, {"id": "V"})
        import app.platforms.youtube as ytm
        real_time = ytm.time.time
        ytm.time.time = lambda: next(clock, 100)
        try:
            req = SimpleNamespace(next_chunk=chunk, resumable_uri="U", _in_error_state=False)
            self.yt._api = lambda: SimpleNamespace(videos=lambda: SimpleNamespace(insert=lambda **k: req))
            self.yt.publish("x.mp4", PostMeta(yt_title="T", yt_description="D", kind="highlight"))
        finally:
            ytm.time.time = real_time
        self.assertEqual(seen[0], 16 * 2**20)
        self.assertEqual(seen[1], 240 * 2**20)               # 16 МБ/с × 15 с
        self.assertTrue(all(8 * 2**20 <= x <= 500 * 2**20 for x in seen))

    def test_resumed_into_deleted_video_starts_over(self):
        """Продовжене завантаження дійшло, але запис видалили в Studio — не «опубліковано», а заново."""
        self.store["s"] = {"uri": "U-old", "file": "x.mp4", "size": 0, "at": time.time()}
        self.api([(None, {"id": "GONE"})])
        listing = SimpleNamespace(execute=lambda: {"items": []})
        api = self.yt._api
        self.yt._api = lambda: SimpleNamespace(videos=lambda: SimpleNamespace(
            insert=api().videos().insert, list=lambda **k: listing))
        with self.assertRaises(PublishError):
            self.publish()
        self.assertIsNone(self.store["s"])                  # наступна спроба — новий сеанс

    def test_other_file_is_not_resumed(self):
        self.store["s"] = {"uri": "U-old", "file": "other.mp4", "size": 0, "at": time.time()}
        self.api([(None, {"id": "V"})])
        self.publish()
        self.assertEqual(self.reqs[0].resumable_uri, "U-new")

    def test_too_many_drops_keeps_session_for_next_try(self):
        self.api([OSError("down")] * (YouTube.RESUME_TRIES + 1))
        with self.assertRaises(PublishError):
            self.publish()
        self.assertEqual(self.store["s"]["uri"], "U-new")
        self.assertEqual(self.store["s"]["file"], "x.mp4")


class YtRestartOnceTest(FlowBase):
    def at(self, d, h, m=0):
        return int(datetime(2026, 12, d, h, m, tzinfo=self.tz).timestamp())

    def test_restart_items_not_on_youtube(self):
        db, sch = self.app.db, self.app.scheduler
        db.set("burst_3112", "wait")
        self.app.cfg["min_battle_value"] = 0
        for n in ("rec_battle_01_dmg_7000", "rec_battle_02_dmg_8000", "rec_battle_03_dmg_9000",
                  "rec_battle_04_dmg_9100"):
            self.make_short(n)
        sch.scan()
        a, b, c, d = [i["id"] for i in db.items(order="id")]
        err = {"youtube": {"status": "error", "error": "timed out"}, "tiktok": {"status": "ok"}}
        db.update_item(a, status="failed", results=err)                     # падав на YouTube після 21.12
        db.x("INSERT INTO history(ts, item_id, platform, result) VALUES (?,?,?,?)", (self.at(22, 3), a, "youtube", "error"))
        db.update_item(b, status="publishing")                              # завис на «⏸ Пауза»
        db.set(f"held:{b}", 1)
        db.event(b, "approved", {})
        db.update_item(c, status="posted", results={"youtube": {"status": "ok", "url": "u"}})   # уже на YouTube
        db.update_item(d, status="failed", results=err)                     # старе, до 21.12 — не чіпаємо
        db.x("INSERT INTO history(ts, item_id, platform, result) VALUES (?,?,?,?)", (self.at(19, 3), d, "youtube", "error"))
        db.x("UPDATE events SET ts=? WHERE item_id=?", (self.at(19, 3), d))
        sch.yt_restart_once(self.at(23, 9))
        self.assertEqual(db.get("ytredo_2212"), f"{a},{b}")
        self.assertEqual(db.get_item(a)["status"], "posted")
        self.assertEqual(db.get_item(b)["status"], "posted")
        self.assertIsNone(db.get(f"held:{b}"))
        self.assertEqual(db.get_item(d)["status"], "failed")
        sent = " ".join(str(m) for m in self.app.bot.tg.sent)
        self.assertIn("Перезапускаю на YouTube 2 відео", sent)
        sch.yt_restart_once(self.at(23, 10))                                # лише раз
        self.assertEqual(db.get("ytredo_2212"), f"{a},{b}")

    def test_waits_while_stopped(self):
        self.app.db.set("stopped", "1")
        self.app.scheduler.yt_restart_once(self.at(23, 9))
        self.assertIsNone(self.app.db.get("ytredo_2212"))


class PublisherStoresSessionTest(FlowBase):
    def test_session_key_per_item(self):
        fake = SimpleNamespace(key="youtube", publish=lambda path, meta: {"id": "V", "url": "u"})
        self.make_short("rec_battle_01_dmg_7000")
        self.app.scheduler.scan()
        item = self.app.db.items()[0]
        self.app.platforms["youtube"] = fake
        self.app.publisher._publish_one_raw("youtube", item, PostMeta(yt_title="T"))
        fake.save_upload({"uri": "U"})                      # Publisher дав платформі сховище саме цього відео
        self.assertEqual(fake.load_upload(), {"uri": "U"})
        self.assertEqual(json.loads(self.app.db.get(f"upload:youtube:{item['id']}")), {"uri": "U"})
        fake.save_upload(None)
        self.assertIsNone(fake.load_upload())


if __name__ == "__main__":
    unittest.main()


class YtHttpTest(unittest.TestCase):
    def test_308_is_not_a_redirect(self):
        """Без цього кожен шматок завантаження падав «Redirected but the response is missing a Location»."""
        import googleapiclient.discovery as d
        yt = YouTube({"platforms": {"youtube": {}}, "paths": {"tokens": "/tmp"}, "secrets": {}})
        yt._creds = lambda: SimpleNamespace()
        seen, orig = {}, d.build
        d.build = lambda *a, **k: seen.update(k)
        try:
            yt._api()
        finally:
            d.build = orig
        raw = seen["http"].http
        self.assertNotIn(308, raw.redirect_codes)
        self.assertEqual(raw.timeout, YouTube.NET_TIMEOUT_S)


class WarnOnCardTest(FlowBase):
    def test_warning_shown_and_cleared(self):
        db = self.app.db
        self.make_short("rec_battle_01_dmg_7000")
        self.app.scheduler.scan()
        item = db.items()[0]
        seen = {}

        def publish(path, meta):
            fake.warn("обрив зв'язку з YouTube — продовжую з того ж місця (1/8)")
            seen["card"] = self.app.bot._warn_text(item["id"])
            return {"id": "V", "url": "u"}
        fake = SimpleNamespace(key="youtube", publish=publish)
        self.app.platforms["youtube"] = fake
        self.app.cfg["dry_run"] = False
        self.app.publisher._ensure_file = lambda it: it
        res = self.app.publisher._publish_one_raw("youtube", item, PostMeta(yt_title="T"))
        self.assertEqual(res["status"], "ok")
        self.assertIn("⚠️", seen["card"])
        self.assertIn("обрив зв&#x27;язку з YouTube", seen["card"])
        self.assertEqual(self.app.bot._warn_text(item["id"]), "")    # вийшло — попередження зникло


class YtQuotaTest(unittest.TestCase):
    def test_daily_upload_quota_waits_until_pacific_midnight(self):
        import httplib2
        from googleapiclient.errors import HttpError
        from app.platforms.base import RateLimited
        from app.platforms.youtube import _next_pacific_midnight
        e = HttpError(httplib2.Response({"status": 429}),
                      b"Quota exceeded for quota metric 'Video Uploads' and limit 'Video Uploads per day'")
        r = YouTube._http_error(e)
        self.assertIsInstance(r, RateLimited)
        self.assertGreater(r.retry_at, time.time())
        self.assertLessEqual(r.retry_at - time.time(), 86400 + 600)
        # 22.12 08:54 за Києвом (=22.12 06:54 UTC) → скидання 22.12 08:00 UTC (10:00 за Києвом)
        at = datetime(2026, 12, 22, 6, 54, tzinfo=__import__("datetime").timezone.utc).timestamp()
        self.assertEqual(_next_pacific_midnight(at), int(datetime(2026, 12, 22, 8, 0,
                                                                  tzinfo=__import__("datetime").timezone.utc).timestamp()))


class CleanStaleFailedTest(FlowBase):
    def test_failed_card_dropped_when_republishing(self):
        db, bot = self.app.db, self.app.bot
        self.make_short("rec_battle_01_dmg_7000")
        self.app.scheduler.scan()
        item = db.items()[0]
        db.update_item(item["id"], status="failed", results={"youtube": {"status": "error", "error": "x"}})
        db.set(f"keep:42:failed{item['id']}", 777)
        self.assertTrue(bot._failed_still_actual(item["id"]))
        self.app.publisher.sync = False
        self.app.publisher._drain = lambda: None
        self.app.publisher.start(item["id"])
        self.assertIsNone(db.get(f"keep:42:failed{item['id']}"))       # повтор почався — стару картку прибрано
        self.assertIn(777, bot.tg.deleted)
        self.assertFalse(bot._failed_still_actual(item["id"]))

    def test_tt_caption_button_and_expiry(self):
        db, bot = self.app.db, self.app.bot
        db.set("keep:42:ttcap5", 555)
        db.set("ttcap_at:5", 1000)
        bot.drop_old_tt_captions(1000 + 3600)
        self.assertEqual(db.get("keep:42:ttcap5"), "555")
        bot.drop_old_tt_captions(1000 + 86400)
        self.assertIsNone(db.get("keep:42:ttcap5"))
        self.assertIsNone(db.get("ttcap_at:5"))


class YtDailyLimitTest(FlowBase):
    def test_one_message_and_no_more_requests(self):
        from app.platforms.base import RateLimited
        db, bot = self.app.db, self.app.bot
        for n in ("rec_battle_01_dmg_7000", "rec_battle_02_dmg_8000"):
            self.make_short(n)
        self.app.scheduler.scan()
        a, b = [i["id"] for i in db.items(order="id")]
        calls = []

        def publish(path, meta):
            calls.append(path)
            raise RateLimited("YouTube: вичерпано денний ліміт завантажень відео", int(time.time()) + 3 * 3600)
        self.app.platforms = {"youtube": SimpleNamespace(key="youtube", publish=publish)}
        self.app.cfg["dry_run"] = False
        self.app.publisher._ensure_file = lambda it: it
        before = len(bot.tg.sent)
        self.app.publisher.start(a)
        self.app.publisher.start(b)
        self.assertEqual(len(calls), 1)                         # друге відео YouTube не смикало
        new = " ".join(str(m) for m in bot.tg.sent[before:])
        self.assertEqual(new.count("вичерпано денний ліміт"), 1)
        self.assertNotIn("Не опубліковано", new)
        self.assertTrue(db.get("keep:42:ytlimit"))
        self.app.platforms["youtube"] = SimpleNamespace(key="youtube", publish=lambda p, m: {"id": "V", "url": "u"})
        db.set("yt_blocked_until", int(time.time()) - 1)
        self.app.publisher.start(a)
        self.assertIsNone(db.get("yt_blocked_until"))
        self.assertIsNone(db.get("keep:42:ytlimit"))           # ліміт минув — повідомлення прибрано


class ShortsFirstTest(FlowBase):
    def setUp(self):
        super().setUp()
        db = self.app.db
        self.app.cfg["min_battle_value"] = 0
        for n in ("rec_battle_01_dmg_7000", "rec_battle_02_dmg_8000"):
            self.make_short(n)
        self.app.scheduler.scan()
        self.a, self.b = [i["id"] for i in db.items(order="id")]
        hl = self.make_short("2026-12-20 · rec · battle_05_dmg_7412 · хайлайт", game="WoT")
        self.h = db.add_item(str(hl), str(hl.with_suffix(".json")), "WoT", kind="highlight",
                             disabled=["tiktok", "instagram", "facebook"])
        pub = self.app.publisher
        pub.sync = False
        pub._worker = SimpleNamespace(is_alive=lambda: True)    # потік «зайнятий» — лише черга

    def test_shorts_jump_ahead_of_highlights(self):
        pub = self.app.publisher
        pub.start(self.h)
        pub.start(self.a)
        pub.start(self.b)
        self.assertEqual(pub.waiting, [self.a, self.b, self.h])

    def test_after_youtube_limit_all_together_shorts_first(self):
        db, sch = self.app.db, self.app.scheduler
        lim = {"youtube": {"status": "error", "error": "YouTube: вичерпано денний ліміт завантажень відео",
                           "retry_at": 100}}
        for i in (self.h, self.a, self.b):
            db.update_item(i, status="failed", results=lim)
        db.x("INSERT INTO slots(slot_at, item_id, state) VALUES (?,?, 'retry')", (now := int(time.time()) + 50, self.h))
        sch.yt_wake(int(time.time()))                              # разова міграція: повтори поодинці → разом
        self.assertEqual(db.slot(now)["state"], "done")
        self.assertTrue(db.get_item(self.h)["results"]["youtube"]["yt_limit"])
        wake = int(float(db.get("yt_wake")))
        sch.yt_wake(wake - 10)
        self.assertEqual(self.app.publisher.waiting, [])
        sch.yt_wake(wake + 1)
        self.assertEqual(self.app.publisher.waiting, [self.a, self.b, self.h])
        self.assertIsNone(db.get("yt_wake"))


class HighlightTitleNoTagsTest(FlowBase):
    def test_highlight_title_without_hashtags(self):
        db = self.app.db
        self.app.cfg["always_hashtags"] = {"tags": ["#wot", "#wotua", "#mrantibiotik", "#танки"]}
        hl = self.make_short("2026-12-20 · rec · battle_05_dmg_5300 · хайлайт", game="WoT")
        h = db.add_item(str(hl), str(hl.with_suffix(".json")), "WoT", kind="highlight",
                        disabled=["tiktok", "instagram", "facebook"])
        seen = {}

        def publish(path, meta):
            seen["title"], seen["desc"] = meta.yt_title, meta.yt_description
            return {"id": "V", "url": "u"}
        self.app.platforms = {"youtube": SimpleNamespace(key="youtube", publish=publish)}
        self.app.cfg["dry_run"] = False
        self.app.publisher._ensure_file = lambda it: it
        self.app.publisher.start(h)
        self.assertNotIn("#", seen["title"])
        self.assertIn("#mrantibiotik", seen["desc"])            # хештеги — в описі


class FooterEverywhereTest(unittest.TestCase):
    def test_multiline_footer_in_short_and_highlight_description(self):
        from app.core.meta import apply_always_hashtags, highlight_description
        footer = "🔴 Стрім українською.\n\n🔥 Соцмережі:\n🔹 Twitch — https://m.twitch.tv/x"
        cfg = {"footer": {"text": footer, "in_description": True, "in_captions": False},
               "always_hashtags": {"tags": ["#wot", "#танки"]}, "highlights": {"description": ""}}
        short = apply_always_hashtags(PostMeta(yt_title="Бій", yt_description="Гарний бій #wot",
                                               instagram_text="Гарний бій"), cfg)
        self.assertIn(footer, short.yt_description)
        self.assertNotIn("Twitch", short.instagram_text)               # у підписи — ні
        hl = apply_always_hashtags(PostMeta(yt_title="Бій", yt_description="Хайлайт #wot"), cfg)
        d = highlight_description(hl, cfg, "Хайлайт #wot")
        self.assertIn(footer, d)
        self.assertTrue(d.rstrip().endswith("#танки"))
