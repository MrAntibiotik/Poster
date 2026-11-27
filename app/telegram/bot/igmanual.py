"""Instagram вручну (напівавтомат): поки Meta не приймає довгі відео через API, бот надсилає вам
готове відео й підпис — ви публікуєте з телефона («Поділитися → Instagram») і тиснете «✅ Опубліковано»."""
from __future__ import annotations

import json

from app.core import media
from app.core.config import now_ts
from app.telegram.api import TelegramError
from .common import esc, log

TG_BOT_LIMIT_MB = 47   # бот Telegram надсилає файли до 50 МБ


class IgManualMixin:
    def instagram_manual(self, item_id: int, meta) -> None:
        item = self.db.get_item(item_id)
        cfg = {**self.cfg, "platforms": {**self.cfg["platforms"], "instagram": {
            **(self.cfg["platforms"].get("instagram") or {}), "copy_target_mb": TG_BOT_LIMIT_MB}}}
        path = media.instagram_copy(item["mp4"], cfg)        # 1080×1920, ≤ 59,5 с, ≤ 47 МБ — бот може надіслати
        kb = {"inline_keyboard": [[{"text": "✅ Опубліковано в Instagram", "callback_data": f"igdone:{item_id}"}],
                                  [{"text": "🔁 Спробувати ще раз через API", "callback_data": f"igretry:{item_id}"}],
                                  [{"text": "⏭ Пропустити Instagram", "callback_data": f"igskip:{item_id}"}]]}
        caption = (f"📸 <b>Для Instagram</b> · #{item_id} · вертикальне 1080×1920, оригінальна якість файлу\n"
                   "1) Утримайте відео → «Поділитися» → Instagram → Reels\n"
                   "2) Скопіюйте підпис з наступного повідомлення (дотик по тексту) і вставте\n"
                   "3) Після публікації — «✅ Опубліковано»")
        text = meta.instagram_text or meta.yt_title
        info = media.probe(path, self.cfg["ffprobe"])   # розміри кадру — інакше Telegram показує квадрат/обрізає
        sent, file_id = [], None
        for cid in self.admins():
            try:
                v = self.tg.send_video(cid, file_id or path, caption, kb, width=info.get("width"),
                                       height=info.get("height"), duration=info.get("duration"))
                file_id = file_id or ((v.get("video") or {}).get("file_id"))   # інші адміни — той самий файл
                t = self.tg.send_message(cid, f"<code>{esc(text)}</code>")
                sent.append([cid, v["message_id"], t["message_id"]])
            except TelegramError as e:
                log.warning("Instagram вручну #%s → %s: %s", item_id, cid, e)
        if not sent:
            raise RuntimeError("Telegram не прийняв відео")
        self.db.set(f"igman:{item_id}", json.dumps(sent))
        log.info("#%s: відео й підпис для Instagram надіслано в Telegram (публікація вручну)", item_id)

    def instagram_manual_done(self, chat: int, item_id: int, done: bool, answer) -> None:
        item = self.db.get_item(item_id)
        if not item:
            return answer("Шортс не знайдено", True)
        results = dict(item["results"])
        prev = results.get("instagram") or {}
        results["instagram"] = ({"status": "ok", "url": "", "note": "опубліковано вручну з телефона",
                                 "published_at": now_ts(),
                                 **({"sent_at": prev["sent_at"]} if prev.get("sent_at") else {})} if done else
                                {"status": "skipped", "note": "Instagram пропущено вручну"})
        self.db.update_item(item_id, results=results)
        self.db.event(item_id, "instagram_manual", {"done": done, "by": chat})
        from app.insights import history
        history.record(self.app, item, "instagram", "manual_done" if done else "skipped")
        try:
            for cid, v, t in json.loads(self.db.get(f"igman:{item_id}") or "[]"):
                self._delete(cid, [v, t])
        except (ValueError, TypeError):
            pass
        self.db.set(f"igman:{item_id}", None)
        answer("✅ Позначено: опубліковано в Instagram" if done else "⏭ Instagram для цього шортса пропущено")
        self.refresh(item_id)

    def instagram_send_now(self, chat: int, item_id: int, answer) -> None:
        """Кнопка «📱 Надіслати мені для Instagram» під невдалим шортсом — незалежно від налаштування режиму."""
        item = self.db.get_item(item_id)
        if not item:
            return answer("Шортс не знайдено", True)
        from pathlib import Path
        if not Path(item["mp4"]).exists():
            return answer("Файлу шортса вже немає на диску", True)
        answer("📱 Готую відео для Instagram…")

        def work():
            from app.core.meta import apply_always_hashtags, load_meta
            try:
                meta = apply_always_hashtags(load_meta(item["json"], item["title_override"]), self.cfg)
                self.instagram_manual(item_id, meta)
                results = dict(self.db.get_item(item_id)["results"])
                results["instagram"] = {"status": "manual", "sent_at": now_ts(),
                                        "note": "надіслано в Telegram для публікації з телефона"}
                self.db.update_item(item_id, results=results)
                self.drop_failed_card(item_id)
                self.refresh(item_id)
            except Exception as e:  # noqa: BLE001
                log.warning("Instagram вручну #%s: %s", item_id, e)
                self.say(chat, f"⚠️ Не вдалося надіслати відео для Instagram: {e}", html_mode=False)
        self._bg(work)

    # ---------------- «📸 Не в Instagram»: список і повтор через API ----------------
    IG_NOT_DONE = ("manual", "error")   # надіслано вам, але не відмічено ✅ / помилка

    def ig_pending_items(self) -> list[dict]:
        """Шортси, що вийшли (або мали вийти) деінде, а в Instagram — ні: надіслано вручну без «✅» або помилка."""
        out = []
        for it in self.db.items("status IN ('posted','failed')", order="id"):
            if "instagram" in (it.get("disabled") or []):
                continue
            r = (it.get("results") or {}).get("instagram")
            if r and r.get("status") in self.IG_NOT_DONE:
                out.append(it)
        return out

    def ig_retry_list(self, chat: int) -> None:
        items = self.ig_pending_items()
        if not items:
            return self.say(chat, "✅ Усі шортси вже в Instagram (або ви їх пропустили).")
        lines = [f"📸 <b>Не в Instagram: {len(items)}</b>",
                 "⚠️ Якщо котрийсь ви вже виклали з телефона — натисніть під ним «✅ Опубліковано», інакше буде дубль.",
                 "Повтор іде через API по одному відео (між ними — пауза, Meta не перевантажуємо).", ""]
        for it in items[:30]:
            r = it["results"]["instagram"]
            how = "📱 надіслано вам, не відмічено" if r.get("status") == "manual" else "❌ " + esc(str(r.get("error") or
                                                                                                    "помилка")[:60])
            lines.append(f"#{it['id']} {esc(self._meta(it).yt_title[:45])} — {how}")
        if len(items) > 30:
            lines.append(f"… і ще {len(items) - 30}")
        rows, row = [], []
        for it in items[:30]:
            row.append({"text": f"🔁 #{it['id']}", "callback_data": f"igretry:{it['id']}"})
            if len(row) == 4:
                rows.append(row)
                row = []
        if row:
            rows.append(row)
        rows.append([{"text": f"🔁 Повторити всі ({len(items)})", "callback_data": "igretryall:0"}])
        self.say(chat, "\n".join(lines), reply_markup={"inline_keyboard": rows})

    def _ig_queue_retry(self, item_id: int) -> bool:
        """Поставити Instagram шортса в чергу повтору через API (по одному, як усе в Instagram). Ручне повідомлення
        з відео прибираємо — далі все робить програма."""
        item = self.db.get_item(item_id)
        r = ((item or {}).get("results") or {}).get("instagram") or {}
        if not item or r.get("status") not in self.IG_NOT_DONE:
            return False
        results = dict(item["results"])
        results["instagram"] = {"status": "ig_wait", "after": "повтор", "since": now_ts(),
                                "note": "у черзі на повтор через API"}
        self.db.update_item(item_id, results=results)
        self.db.event(item_id, "ig_retry_requested", {})
        try:
            for cid, v, t in json.loads(self.db.get(f"igman:{item_id}") or "[]"):
                self._delete(cid, [v, t])
        except (ValueError, TypeError):
            pass
        self.db.set(f"igman:{item_id}", None)
        self.refresh(item_id)
        return True

    def ig_retry(self, chat: int, item_id: int, answer, all_items: bool = False) -> None:
        ids = [it["id"] for it in self.ig_pending_items()] if all_items else [item_id]
        done = [i for i in ids if self._ig_queue_retry(i)]
        if not done:
            return answer("Нічого повторювати — уже в Instagram або в роботі", True)
        answer(f"🔁 У черзі на повтор: {len(done)} — по одному, через API")
        log.info("Instagram: повтор через API на прохання — %s", ", ".join(f"#{i}" for i in done))
        self._bg(lambda: self.app.publisher.finish_instagram(now_ts()))   # перший — одразу, решта — по черзі

    # ---------------- «🎵 TikTok»: опубліковані в TikTok — перезалити ----------------
    def tt_published_items(self) -> list[dict]:
        out = []
        for it in self.db.items("status='posted'", order="COALESCE(posted_at, 0), id"):
            r = (it.get("results") or {}).get("tiktok") or {}
            if r.get("status") == "ok":
                out.append(it)
        return out

    def tt_list(self, chat: int) -> None:
        from app.core.config import fmt_slot
        items = self.tt_published_items()
        redo = [it for it in self.app.publisher.tiktok_backlog()
                if ((it.get("results") or {}).get("tiktok") or {}).get("status") == "redo"]
        if not items and not redo:
            return self.say(chat, "🎵 У TikTok ще нічого не надіслано.")
        lines = [f"🎵 <b>Надіслано в TikTok: {len(items)}</b>",
                 "🔁 — надіслати це відео в TikTok ще раз (повний файл, чернеткою). Стару чернетку / допис у TikTok "
                 "видаліть самі. Повтор іде в межах ліміту TikTok (до 5 чернеток за добу), по одному.", ""]
        now = now_ts()
        for it in items[-40:]:
            r = it["results"]["tiktok"]
            when = fmt_slot(self.cfg, int(r.get("published_at") or it.get("posted_at") or now), now)
            lines.append(f"#{it['id']} {esc(self._meta(it).yt_title[:40])} — {when}")
        if redo:
            lines += ["", "⏳ Чекають повтору: " + ", ".join(f"#{it['id']}" for it in redo)]
        rows, row = [], []
        for it in items[-40:]:
            row.append({"text": f"🔁 #{it['id']}", "callback_data": f"ttredo:{it['id']}"})
            if len(row) == 4:
                rows.append(row)
                row = []
        if row:
            rows.append(row)
        if items:
            rows.append([{"text": f"🔁 Перезалити всі ({len(items)})", "callback_data": "ttredoall:0"}])
        self.say(chat, "\n".join(lines), reply_markup={"inline_keyboard": rows})

    def tt_redo(self, chat: int, item_id: int, answer, all_items: bool = False) -> None:
        ids = [it["id"] for it in self.tt_published_items()] if all_items else [item_id]
        done = []
        for i in ids:
            item = self.db.get_item(i)
            r = ((item or {}).get("results") or {}).get("tiktok") or {}
            if not item or r.get("status") != "ok" or self.app.publisher.is_active(i):
                continue
            results = dict(item["results"])
            results["tiktok"] = {"status": "redo", "since": now_ts(), "prev": r.get("id"),
                                 "note": "чекає повторного надсилання в TikTok"}
            self.db.update_item(i, results=results)
            self.db.set(f"ttfill:{i}", None)
            self.db.event(i, "tt_redo_requested", {})
            done.append(i)
        if not done:
            return answer("Нічого перезаливати", True)
        answer(f"🔁 У черзі на TikTok: {len(done)}")
        log.info("TikTok: перезалити на прохання — %s", ", ".join(f"#{i}" for i in done))
        self._bg(lambda: self.app.publisher.tiktok_backfill(now_ts()))
