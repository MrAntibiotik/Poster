"""Вхід у YouTube (Google) з телефона через бота: посилання → вхід → адресу з рядка браузера надіслати боту.
Якщо посилання відкрили на самому ПК — програма ловить повернення сама."""
from __future__ import annotations

import time

from app.core.config import now_ts
from .common import esc, log

AUTH_TTL = 15 * 60


class YtAuthMixin:
    def yt_auth_start(self, chat: int) -> None:
        from app.platforms.youtube import YouTube
        try:
            yt = YouTube(self.cfg)
            flow = yt.phone_auth_begin()
        except Exception as e:  # noqa: BLE001
            return self.say(chat, f"❌ Не вдалося почати вхід у YouTube: {esc(str(e)[:300])}")
        self._yt_auth = {**flow, "chat": chat, "ts": now_ts()}
        self.say(chat, "🔑 <b>Вхід у YouTube</b>\n"
                       f"1. Відкрийте посилання: <a href=\"{esc(flow['url'])}\">увійти в Google</a> "
                       "(краще в Safari / Chrome: «⋯» → «Відкрити в браузері»).\n"
                       "2. Оберіть акаунт каналу → «Продовжити» → дозвольте доступ.\n"
                       "3. Браузер покаже помилку «не вдається підключитися до localhost» — <b>це нормально</b>. "
                       "Скопіюйте адресу з рядка браузера (починається з <code>http://localhost:8766/?state=</code>) "
                       "і надішліть її сюди повідомленням.\n"
                       "Якщо відкрили посилання на ПК — нічого копіювати не треба, підключиться саме.\n"
                       "Посилання дійсне 15 хв.")
        flow_ref = self._yt_auth

        def listen():
            path = yt.phone_auth_listen(timeout=AUTH_TTL)
            if path and getattr(self, "_yt_auth", None) is flow_ref:
                self.yt_auth_finish(chat, "http://localhost:8766" + path)
        self._bg(listen)

    def yt_auth_pending(self, text: str) -> bool:
        st = getattr(self, "_yt_auth", None)
        return bool(st and "code=" in text and now_ts() - st["ts"] < AUTH_TTL)

    def yt_auth_finish(self, chat: int, text: str) -> None:
        from app.platforms.youtube import YouTube
        st = getattr(self, "_yt_auth", None)
        if not st:
            return
        url = next((w for w in text.split() if "code=" in w), text)
        try:
            yt = YouTube(self.cfg)
            yt.phone_auth_finish(st, url)
            who = yt.check()
        except Exception as e:  # noqa: BLE001
            log.warning("YouTube: вхід з телефона не вдався: %s", e)
            return self.say(chat, f"❌ {esc(str(e)[:300])}\nСпробуйте ще раз: /ytauth")
        self._yt_auth = None
        self.db.set("reauth_youtube", None)
        if hasattr(self, "resolve"):
            self.resolve("reauth_youtube")
        log.info("YouTube підключено з бота: %s", who)
        time.sleep(0)
        self.say(chat, f"✅ <b>YouTube підключено</b>: {esc(str(who))}\nНаступне нагадування — за 6 днів "
                       "(Google у режимі «Testing» відкликає доступ через 7 днів).")
