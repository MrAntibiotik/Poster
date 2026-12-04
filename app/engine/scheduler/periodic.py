"""Періодичні задачі: денний звіт, статистика, AI-підписи, перевірка ключів."""
from __future__ import annotations

import threading
from app.core.config import local_dt
from app.core.config import now_ts
from app.core.meta import read_json
from .common import (
    log,
)


class PeriodicMixin:
    def maybe_daily_report(self, now: int) -> None:
        dt = local_dt(self.cfg, now)
        if dt.strftime("%H:%M") < self.cfg["reports"]["daily_time"]:
            return
        day = dt.strftime("%Y-%m-%d")
        if self.db.get("daily_report_day") == day:
            return
        self.db.set("daily_report_day", day)
        weekly = dt.weekday() == int(self.cfg["reports"].get("weekly_day", 6))

        def work():
            from app.insights.reports import collect, daily_report, weekly_top
            stats = None
            try:
                stats = collect(self.app)
            except Exception:  # noqa: BLE001
                log.exception("Збір статистики для звіту")
            self.app.bot.send(daily_report(self.app, now, stats), html_mode=True, to="all", kind="daily")
            if weekly and stats:
                self.app.bot.send(weekly_top(self.app, stats), html_mode=True, to="all", kind="weekly")
        if getattr(self.app.publisher, "sync", False):
            work()
        else:
            threading.Thread(target=work, daemon=True, name="daily-report").start()

    def maybe_stats(self, now: int) -> None:
        if self._stats_thread and self._stats_thread.is_alive():
            return
        hours = float(self.cfg["reports"]["stats_after_hours"])
        due = self.db.items("status='posted' AND stats_sent=0 AND posted_at<=?", (now - int(hours * 3600),),
                            order="posted_at")
        if not due:
            return
        from app.insights.reports import send_stats

        def work():
            for item in due[:5]:
                send_stats(self.app, item)
        if getattr(self.app.publisher, "sync", False):
            work()
        else:
            self._stats_thread = threading.Thread(target=work, daemon=True, name="stats")
            self._stats_thread.start()

    def maybe_ai(self) -> None:
        """Шортсам із текстами «з імені файлу» замовляє тексти в ШІ (у фоні, до сповіщення)."""
        from app.core import ai
        if not ai.enabled(self.cfg) or (self._ai_thread and self._ai_thread.is_alive()):
            return
        todo = []
        for item in self.db.items("status IN ('queued','notified') AND kind!='highlight'"):
            if int(self.db.get(f"ai_tries:{item['id']}") or 0) >= 3:
                continue
            try:
                data = read_json(item["json"])
            except (OSError, ValueError):
                continue
            if data.get("auto_generated") and not data.get("ai_generated"):
                todo.append(item)
        if not todo:
            return

        def work():
            for item in todo[:5]:
                key = f"ai_tries:{item['id']}"
                self.db.set(key, int(self.db.get(key) or 0) + 1)
                try:
                    if ai.enrich(self.cfg, item):
                        self.db.event(item["id"], "ai_texts")
                        fresh = self.db.get_item(item["id"])
                        if fresh and fresh["status"] in ("notified", "approved"):
                            self.app.bot.refresh(item["id"], texts=True)
                except ai.AIError as e:
                    log.warning("ШІ для #%s: %s", item["id"], e)
                    if "ліміт" in str(e):
                        break
                except Exception:  # noqa: BLE001
                    log.exception("ШІ для #%s", item["id"])
        if getattr(self.app.publisher, "sync", False):
            work()
        else:
            self._ai_thread = threading.Thread(target=work, daemon=True, name="ai")
            self._ai_thread.start()

    def maybe_ig_watch(self, now: int) -> None:
        """Поки Instagram вимкнено (бо Meta відкидає довгі відео через API) — раз на добу тест без публікації:
        згенерований ролик 59 с. Щойно пройде — повідомлення в Telegram (один раз)."""
        ig = (self.cfg.get("platforms") or {}).get("instagram") or {}
        sec = self.cfg.get("secrets") or {}
        if (ig.get("enabled", True) and not ig.get("manual")) or not ig.get("watch_long_video", True) \
                or self.cfg.get("dry_run"):
            return
        if not (sec.get("IG_USER_ID") and (sec.get("META_PAGE_TOKEN") or sec.get("META_IG_TOKEN"))):
            return
        if self.db.get("igwatch_kind") != "complex":   # старі перевірки були на чорному кадрі — перевірити заново
            self.db.set("igwatch_ts", 0)
            self.db.set("igwatch_kind", "complex")
        # раз на 2 доби: кожна перевірка створює контейнер в Instagram — зайвий раз не турбуємо
        if now - int(self.db.get("igwatch_ts") or 0) < 48 * 3600 or getattr(self, "_igwatch_busy", False):
            return
        if local_dt(self.cfg, now).hour < 11:   # удень, не вночі (і не під час ранкових слотів)
            return
        self.db.set("igwatch_ts", now)
        self._igwatch_busy = True

        def work():
            from pathlib import Path
            from app.platforms import get_class
            try:
                ok, line = get_class("instagram")(self.cfg).long_video_ok(Path(self.cfg["paths"]["data"]) / "previews")
                log.info("Щоденна перевірка Instagram (довге відео, без публікації): %s", line)
                self.db.set("igwatch_last", f"{line}")
                if ok:
                    self.app.bot.send("✅ <b>Instagram знову приймає довгі відео</b> через API (тест: складне відео 59 с, "
                                      "~22 МБ, без публікації — пройшов).\nУвімкніть: «🔌 Платформи» → Instagram ✅ (а в панелі вимкніть «📱 Instagram вручну»). "
                                      "Шортси, що не пішли в Instagram, — «⚠️ Невдалі» → «🔁 Повторити» (по одному).", html_mode=True, keep="igwatch")
            except Exception as e:  # noqa: BLE001
                log.warning("Щоденна перевірка Instagram: %s", e)
            finally:
                self._igwatch_busy = False
        threading.Thread(target=work, daemon=True, name="ig-watch").start()

    def maybe_health_check(self, now: int) -> None:
        """Раз на день (і при запуску) перевіряє доступ до платформ, щоб про протерміновані
        токени дізнатися до слоту, а не під час публікації."""
        if self.cfg.get("dry_run") or (self._health_thread and self._health_thread.is_alive()):
            return
        dt = local_dt(self.cfg, now)
        day = dt.strftime("%Y-%m-%d")
        if not self._health_started:
            self._health_started = True
            # після перезапуску (оновлення!) — лише якщо давно не перевіряли: Meta не турбуємо зайвими запитами
            if now - int(self.db.get("health_ts") or 0) < 12 * 3600:
                return
        else:
            if dt.strftime("%H:%M") < self.cfg["reports"]["health_check_time"] or self.db.get("health_day") == day:
                return
            self.db.set("health_day", day)

        if getattr(self.app.publisher, "sync", False):
            self.health_check()
        else:
            self._health_thread = threading.Thread(target=self.health_check, daemon=True, name="health")
            self._health_thread.start()

    def health_check(self) -> dict[str, str]:
        from app.platforms import TokenExpired

        out = {}
        for key, plat in self.app.platforms.items():
            try:
                info = plat.check()
                out[key] = f"✅ {info}"
                self.app.bot.resolve(f"reauth_{key}")  # доступ є — повідомлення «потрібна авторизація» прибираємо
                warn = plat.token_warning()
                if warn:
                    out[key] = f"⚠️ {warn}"
                    if self.db.get(f"warn_{key}") != local_dt(self.cfg, now_ts()).strftime("%Y-%m-%d"):
                        self.db.set(f"warn_{key}", local_dt(self.cfg, now_ts()).strftime("%Y-%m-%d"))
                        if key == "youtube" and hasattr(self.app.bot, "admins"):   # підключити з телефона — кнопкою
                            for cid in self.app.bot.admins():
                                self.app.bot.say(cid, warn + "\n\n📱 Або прямо тут:", html_mode=False, reply_markup={
                                    "inline_keyboard": [[{"text": "🔑 Авторизувати YouTube", "callback_data": "ytauth:0"}]]})
                        else:
                            self.app.bot.send(warn)
            except TokenExpired as e:
                out[key] = f"🔑 потрібна авторизація: {e}"
                self.app.bot.notify_reauth(key, str(e))
            except Exception as e:  # noqa: BLE001 — мережа тощо: не тривожимо, лише журнал
                out[key] = f"❓ не вдалося перевірити: {str(e)[:150]}"
                log.warning("Перевірка %s: %s", key, e)
            self.db.set(f"health_{key}", out[key])
        self.db.set("health_ts", now_ts())
        log.info("Перевірка доступів: %s", out)
        return out
