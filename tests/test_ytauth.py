"""YouTube: вхід з телефона через бота — посилання, адреса з браузера → токен збережено, нагадування прибрано."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.platforms import youtube  # noqa: E402
from tests.test_flow import FlowBase  # noqa: E402


class PhoneAuthTest(FlowBase):
    def setUp(self):
        super().setUp()
        self.calls = []
        test = self
        orig = (youtube.YouTube.phone_auth_begin, youtube.YouTube.phone_auth_finish,
                youtube.YouTube.phone_auth_listen, youtube.YouTube.check)
        self.addCleanup(lambda: [setattr(youtube.YouTube, n, f) for n, f in zip(
            ("phone_auth_begin", "phone_auth_finish", "phone_auth_listen", "check"), orig)])
        youtube.YouTube.phone_auth_begin = lambda self: {"url": "https://accounts.google.com/o?x=1",
                                                         "state": "S1", "verifier": "V"}

        def finish(self, flow, url):
            test.calls.append((flow["state"], url))
            if "state=S1" not in url:
                raise youtube.PublishError("Адреса від іншої спроби входу")
        youtube.YouTube.phone_auth_finish = finish
        youtube.YouTube.phone_auth_listen = lambda self, timeout=600: None
        youtube.YouTube.check = lambda self: "Мій канал"
        self.app.bot._bg = lambda fn, *a: fn(*a)

    def say(self, text):
        self.app.bot.handle({"update_id": 1, "message": {"message_id": 70, "text": text,
                                                          "chat": {"id": 42, "type": "private"}}})

    def test_button_link_then_pasted_url(self):
        self.app.bot.notify_reauth("youtube", "invalid_grant")
        self.assertIn("ytauth:0", str(self.app.bot.tg.sent[-1]))
        self.app.bot.handle({"update_id": 2, "callback_query": {"id": "c", "data": "ytauth:0",
                             "message": {"message_id": 5, "chat": {"id": 42}, "text": ""}}})
        self.assertIn("accounts.google.com", self.app.bot.tg.sent[-1][1])
        self.say("http://localhost:8766/?state=S1&code=4/abc&scope=x")
        self.assertEqual(self.calls, [("S1", "http://localhost:8766/?state=S1&code=4/abc&scope=x")])
        self.assertIn("YouTube підключено", self.app.bot.tg.sent[-1][1])
        self.assertIsNone(self.app.bot._yt_auth)

    def test_wrong_url_reports_error(self):
        self.say("/ytauth")
        self.say("http://localhost:8766/?state=OTHER&code=4/abc")
        self.assertIn("❌", self.app.bot.tg.sent[-1][1])

    def test_text_without_pending_auth_is_ignored(self):
        self.say("http://localhost:8766/?state=S1&code=4/abc")
        self.assertEqual(self.calls, [])


class FlowFinishTest(unittest.TestCase):
    def test_bad_url(self):
        yt = youtube.YouTube.__new__(youtube.YouTube)
        with self.assertRaises(youtube.PublishError):
            yt.phone_auth_finish({"state": "S", "verifier": "V"}, "http://localhost:8766/?state=S")


if __name__ == "__main__":
    unittest.main()
