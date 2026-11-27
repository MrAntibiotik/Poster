"""TikTok: досилання вже опублікованих шортсів — по одному, з паузою, у межах ліміту за добу; обмеження TikTok
і відсутній токен зупиняють досилання; YouTube/Instagram вдруге не чіпаються."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core import config  # noqa: E402
from app.platforms import RateLimited, TokenExpired  # noqa: E402
from tests.test_flow import FlowBase  # noqa: E402
from tests.test_ig_background import Ok  # noqa: E402


class FakeTT:
    def __init__(self):
        self.n, self.fail = 0, None
        self.token_file = None

    def publish(self, path, meta):
        if self.fail:
            raise self.fail
        self.n += 1
        return {"id": f"t{self.n}", "url": f"https://tt/{self.n}"}


class BackfillTest(FlowBase):
    def setUp(self):
        super().setUp()
        self.cfg["dry_run"] = False
        self.yt, self.tt = Ok(), FakeTT()
        self.now = self.ts(11, "12:00")
        config.FAKE_NOW = self.now
        self.app.platforms = {"youtube": self.yt}
        self.cfg["platforms"]["tiktok"].update(backfill_gap_min=30, daily_max=3)
        for n in ("a", "b", "c", "d"):
            self.make_short(n)
        self.app.scheduler.scan(self.now)
        self.ids = [i["id"] for i in self.app.db.queue()]
        for i in self.ids:
            self.app.publisher.start(i)                      # опубліковано без TikTok (ще не був підключений)
        self.app.platforms["tiktok"] = self.tt

    def tick(self, minutes=0):
        self.now += minutes * 60
        config.FAKE_NOW = self.now
        self.app.publisher.tiktok_backfill(self.now)

    def tt_status(self, i):
        return (self.app.db.get_item(i)["results"].get("tiktok") or {}).get("status")

    def test_one_by_one_with_gap_and_daily_limit(self):
        self.assertEqual(len(self.app.publisher.tiktok_backlog()), 4)
        self.tick()
        self.assertEqual(self.tt.n, 1)
        self.tick(10)
        self.assertEqual(self.tt.n, 1)                                     # пауза 30 хв
        self.tick(21)
        self.tick(31)
        self.assertEqual(self.tt.n, 3)
        self.tick(31)
        self.assertEqual(self.tt.n, 3)                                     # 3 за добу — ліміт
        self.tick(24 * 60)
        self.assertEqual(self.tt.n, 4)
        self.cfg["platforms"]["tiktok"].update(daily_max=12, inbox=True)
        self.assertGreater(self.app.publisher.tiktok_next_at(self.now), self.now - 1)
        self.assertEqual([self.tt_status(i) for i in self.ids], ["ok"] * 4)
        self.assertEqual(self.yt.n, 4)                                     # YouTube вдруге не вантажимо
        self.assertEqual(self.app.publisher.tiktok_backlog(), [])

    def test_rate_limit_pauses(self):
        self.tt.fail = RateLimited("TikTok spam_risk_too_many_posts", self.now + 24 * 3600)
        self.tick()
        self.tt.fail = None
        self.tick(60)
        self.tick(120)
        self.assertEqual(self.tt.n, 0)                                     # до кінця паузи — нічого
        self.tick(24 * 60)
        self.assertEqual(self.tt.n, 1)

    def test_no_token_stops_until_reauth(self):
        self.tt.fail = TokenExpired("немає токена TikTok")
        self.app.bot.notify_reauth = lambda *a: None
        self.tick()
        self.tt.fail = None
        self.tick(60)
        self.assertEqual(self.tt.n, 0)

    def test_broken_item_skipped_after_two_tries(self):
        self.tt.fail = RuntimeError("TikTok: video too long")
        for _ in range(3):
            self.tick(31)
        self.tt.fail = None
        self.assertEqual(len(self.app.publisher.tiktok_backlog()), 3)      # #1 двічі не вийшло — пропускаємо
        self.tick(31)
        self.assertEqual(self.tt_status(self.ids[1]), "ok")

    def test_waits_for_regular_publishing(self):
        self.app.publisher.running = 999
        self.tick()
        self.assertEqual(self.tt.n, 0)

    def test_missing_file_skipped_without_waiting(self):
        Path(self.app.db.get_item(self.ids[0])["mp4"]).unlink()
        self.tick()
        self.assertEqual(self.tt.n, 1)                                     # одразу наступний, без паузи
        self.assertEqual(self.tt_status(self.ids[0]), "error")
        self.assertEqual(self.tt_status(self.ids[1]), "ok")

    def test_tiktok_error_not_in_failed_list(self):
        self.tt.fail = RuntimeError("TikTok: boom")
        self.tick()
        self.assertEqual(self.tt_status(self.ids[0]), "error")
        self.assertEqual(self.app.scheduler.failed_items(), [])            # дошле сама — не «невдала»
        self.tick(31)
        self.tick(31)                                                      # двічі не вийшло — тепер видно
        self.assertEqual([i["id"] for i in self.app.scheduler.failed_items()], [self.ids[0]])

    def test_redo_published_first(self):
        self.tick()
        a = self.ids[0]
        self.assertEqual(self.tt_status(a), "ok")
        bot = self.app.bot
        self.assertEqual([i["id"] for i in bot.tt_published_items()], [a])
        bot._bg = lambda fn, *args: None
        bot.tt_redo(42, a, lambda *x: None)
        self.assertEqual(self.tt_status(a), "redo")
        self.assertEqual(self.app.scheduler.failed_items(), [])
        self.assertEqual(self.app.publisher.tiktok_backlog()[0]["id"], a)   # повтор — першим
        self.tick(31)
        self.assertEqual(self.tt_status(a), "ok")
        self.assertEqual(self.tt.n, 2)
        bot.tt_list(42)


if __name__ == "__main__":
    unittest.main()
