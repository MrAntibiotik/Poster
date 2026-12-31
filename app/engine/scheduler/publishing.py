"""Публікація у слот, пропуск/скасування/відновлення, сповіщення."""
from __future__ import annotations

from app.core import media
from app.core.config import fmt_slot
from app.core.config import now_ts
from app.core.meta import move_pair
from app.core.meta import read_json
from app.core.meta import write_json
from pathlib import Path
from .common import (
    log,
)


class PublishingMixin:
    def resume_publishing(self) -> None:
        for item in self.db.items("status='publishing'"):
            if self.db.get(f"held:{item['id']}"):
                continue   # «⏸ Пауза» на цьому шортсі — чекає «▶️ Продовжити»
            if not self.app.publisher.is_active(item["id"]):
                log.info("Відновлюю перервану публікацію #%s", item["id"])
                self.app.publisher.start(item["id"])

    def process_due_slots(self, now: int) -> None:
        for s in self.db.q("SELECT * FROM slots WHERE state='retry' AND slot_at<=? ORDER BY slot_at", (now,)):
            self.db.set_slot(s["slot_at"], state="done")
            item = self.db.get_item(s["item_id"]) if s["item_id"] else None
            if item and item["status"] in ("failed", "posted"):
                log.info("Повторна публікація #%s за розкладом", item["id"])
                self.app.publisher.start(item["id"])
        for s in self.db.q("SELECT * FROM slots WHERE state='waiting' ORDER BY slot_at"):
            item = self.db.get_item(s["item_id"]) if s["item_id"] else None
            if not item or item["slot_at"] != s["slot_at"] or item["status"] not in ("notified", "approved"):
                self.db.set_slot(s["slot_at"], state="done")
            elif item["status"] == "approved" and (self.cfg.get("power") or {}).get("hold_during_stream") \
                    and self.stream_reason(now):
                continue  # чекаємо кінця стріму
            elif item["status"] == "approved" and self.db.get(self.BURST) == "on":
                self.db.set_slot(s["slot_at"], state="done")   # разова публікація випустить його сама
            elif item["status"] == "approved":  # підтвердили після слоту — публікуємо одразу
                self.db.set_slot(s["slot_at"], state="done")
                log.info("#%s підтверджено після слоту — публікую зараз", item["id"])
                self.app.publisher.start(item["id"])
        for s in self.db.q("SELECT * FROM slots WHERE state IN ('pending','notified') AND slot_at<=? "
                           "ORDER BY slot_at", (now,)):
            if s["state"] == "pending":
                self.db.set_slot(s["slot_at"], state="empty")
                self.db.event(None, "empty_slot", {"slot": s["slot_at"]})
                continue
            item = self.db.get_item(s["item_id"]) if s["item_id"] else None
            if not item or item["slot_at"] != s["slot_at"]:
                self.db.set_slot(s["slot_at"], state="done")
                continue
            if item["status"] == "approved" and (self.cfg.get("power") or {}).get("hold_during_stream") \
                    and self.stream_reason(now):
                self.db.set_slot(s["slot_at"], state="waiting")
                log.info("Стрім — публікацію #%s відкладено до його завершення", item["id"])
                self.app.bot.send(f"🎮 Йде стрім — публікацію #{item['id']} відкладено, опублікую одразу після нього.")
                continue
            if item["status"] == "approved" and self.db.get(self.BURST) == "on":
                self.db.set_slot(s["slot_at"], state="done")   # разова публікація випустить його сама (пауза 5 хв)
                continue
            if item["status"] == "approved":
                # підтверджено, час настав або минув (навіть давно — ПК був вимкнений) — публікуємо зараз;
                # кілька таких — по одному (черга публікацій)
                self.db.set_slot(s["slot_at"], state="done")
                log.info("Слот %s: публікую #%s", fmt_slot(self.cfg, s["slot_at"]), item["id"])
                self.app.publisher.start(item["id"])
            elif item["status"] == "notified":
                mode = self.cfg.get("on_missed_approval", "wait")
                if mode == "auto":
                    self.db.set_slot(s["slot_at"], state="done")
                    self.db.update_item(item["id"], status="approved")
                    self.db.event(item["id"], "approved", {"by": "auto"})
                    log.info("Слот %s: #%s не підтверджено — публікую автоматично", fmt_slot(self.cfg, s["slot_at"]), item["id"])
                    self.app.publisher.start(item["id"])
                elif mode == "wait":
                    self.db.set_slot(s["slot_at"], state="waiting")
                    self.db.event(item["id"], "waiting", {"slot": s["slot_at"]})
                    log.info("Слот %s: #%s чекає на підтвердження", fmt_slot(self.cfg, s["slot_at"]), item["id"])
                    self.app.bot.refresh(item["id"])
                else:
                    self.db.set_slot(s["slot_at"], state="skipped")
                    self.skip(item)
            else:
                self.db.set_slot(s["slot_at"], state="done")
        self._publish_overdue_approved(now)
        self.yt_wake(now)
        self.yt_restart_once(now)
        self.run_burst(now)

    def yt_wake(self, now: int) -> None:
        """Денний ліміт YouTube скинуто — усе, що на нього чекало, у чергу публікацій разом
        (шортси спершу, хайлайти після них; публікуються по одному)."""
        if not self.db.get("ytlimit_migr_2212"):   # один раз: повтори, заплановані до 211 поодинці, — разом після скидання
            self.db.set("ytlimit_migr_2212", "1")
            found = False
            for it in self.db.items("status IN ('failed','posted','publishing')"):
                r = it["results"].get("youtube") or {}
                if r.get("status") == "error" and "денний ліміт" in str(r.get("error") or ""):
                    self.db.update_item(it["id"], results={**it["results"], "youtube": {**r, "yt_limit": True}})
                    self.db.x("UPDATE slots SET state='done' WHERE state='retry' AND item_id=?", (it["id"],))
                    found = True
            if found and not self.db.get("yt_wake"):
                from app.platforms.youtube import _next_pacific_midnight
                self.db.set("yt_wake", max(int(float(self.db.get("yt_blocked_until") or 0)),
                                           _next_pacific_midnight(now) + 300))
        wake = int(float(self.db.get("yt_wake") or 0))
        if not wake or now < wake:
            return
        self.db.set("yt_wake", None)
        pub = self.app.publisher
        items = [it for it in self.db.items("status IN ('failed','posted','publishing')", order="slot_at IS NULL, slot_at, id")
                 if (it["results"].get("youtube") or {}).get("yt_limit")
                 and (it["results"].get("youtube") or {}).get("status") == "error"
                 and not pub.is_active(it["id"]) and not self.db.get(f"held:{it['id']}")]
        items.sort(key=lambda i: i.get("kind") == "highlight")
        if items:
            log.info("Ліміт YouTube скинуто — у черзі: %s", ", ".join(f"#{i['id']}" for i in items))
        for it in items:
            pub.start(it["id"])

    # ------------------------------------------------------------------ разовий перезапуск YouTube (22.12)
    YT_REDO = "ytredo_2212"
    YT_REDO_SINCE = "2026-12-21T20:00:00+02:00"    # з початку масових публікацій
    YT_REDO_DEADLINE = "2026-12-26T00:00:00+02:00"

    def yt_restart_items(self, since: int) -> list[dict]:
        """Відео, які з початку масових публікацій пробували викласти на YouTube (або «висять» у публікації /
        на паузі), а на YouTube вони так і не вийшли."""
        pub = self.app.publisher
        tried = {r["item_id"] for r in self.db.q("SELECT DISTINCT item_id FROM history WHERE platform='youtube' "
                                                 "AND ts>=? AND item_id IS NOT NULL", (since,))}
        touched = {r["item_id"] for r in self.db.q("SELECT DISTINCT item_id FROM events WHERE ts>=? "
                                                   "AND item_id IS NOT NULL", (since,))}
        out = []
        for it in self.db.items("status IN ('publishing','failed','posted')", order="slot_at IS NULL, slot_at, id"):
            if "youtube" not in pub.targets(it) or pub.is_active(it["id"]):
                continue
            if (it["results"].get("youtube") or {}).get("status") in ("ok", "skipped", "manual"):
                continue
            stuck = it["status"] == "publishing" or self.db.get(f"held:{it['id']}")
            if it["id"] in tried or (stuck and it["id"] in touched):
                out.append(it)
        return out

    def yt_restart_once(self, now: int) -> None:
        """ОДИН РАЗ (рішення користувача 22.12): усе, що з 21.12 так і не вийшло на YouTube, — знову на YouTube,
        по одному. Пауза на цих відео знімається (ви попросили перезапустити всі)."""
        from datetime import datetime
        if self.db.get(self.YT_REDO) or self.db.get("stopped") == "1":
            return                     # «⛔ Стоп публікацій» — почнемо після «Відновити»
        if not (datetime.fromisoformat(self.YT_REDO_SINCE).timestamp() <= now
                <= datetime.fromisoformat(self.YT_REDO_DEADLINE).timestamp()):
            if now > datetime.fromisoformat(self.YT_REDO_DEADLINE).timestamp():
                self.db.set(self.YT_REDO, "expired")
            return
        items = self.yt_restart_items(int(datetime.fromisoformat(self.YT_REDO_SINCE).timestamp()))
        self.db.set(self.YT_REDO, ",".join(str(i["id"]) for i in items) or "none")
        if not items:
            log.info("Перезапуск YouTube: нічого не висить")
            return
        log.info("Перезапуск YouTube: %s", ", ".join(f"#{i['id']}" for i in items))
        if hasattr(self.app.bot, "send"):
            self.app.bot.send(
                f"🔁 Перезапускаю на YouTube {len(items)} відео, які з 21.12 так і не вийшли: "
                + ", ".join(f"#{i['id']}" for i in items) + ". По одному; недовантажене продовжиться з того ж "
                "місця.\n\nЗаписи «Обробка незабаром розпочнеться» в YouTube Studio — це недовантажені старі "
                "спроби, вони вже не оживуть: їх можна видалити (Studio → Контент → вибрати → Видалити назавжди).")
        for it in items:
            self.db.set(f"held:{it['id']}", None)
            self.db.event(it["id"], "yt_restart", {})
            self.app.publisher.start(it["id"])

    def _publish_overdue_approved(self, now: int) -> None:
        """Підтверджене відео, чий час минув, а публікація так і не почалась (слот уже «використано», час змінено
        тощо), — публікуємо зараз, по одному. Чекаємо лише «⏸ Пауза» на відео і стрім (якщо так налаштовано)."""
        if self.db.get(self.BURST) == "on":
            return                                       # разова публікація — сама, по одному з паузою
        for item in self.db.items("status='approved' AND slot_at IS NOT NULL AND slot_at<=?", (now - 60,),
                                  order="slot_at"):
            if self.app.publisher.is_active(item["id"]) or self.db.get(f"held:{item['id']}"):
                continue
            slot = self.db.slot(item["slot_at"])
            if slot and slot["item_id"] == item["id"] and slot["state"] in ("pending", "notified"):
                continue   # звичайний шлях вище (цей самий тік)
            if (self.cfg.get("power") or {}).get("hold_during_stream"):
                why = self.stream_reason(now)
                if why:
                    if self.db.get(f"stream_told:{item['id']}") != "1":
                        self.db.set(f"stream_told:{item['id']}", "1")
                        log.info("#%s: час минув, але %s — публікую після стріму", item["id"], why)
                    continue
            if slot and slot["item_id"] == item["id"]:
                self.db.set_slot(item["slot_at"], state="done")
            log.info("#%s підтверджено, час %s минув — публікую зараз", item["id"], fmt_slot(self.cfg, item["slot_at"]))
            self.app.publisher.start(item["id"])

    # ------------------------------------------------------------------ разова публікація (31.12)
    # Попередні (21.12 — burst_2112, 22.12 — burst_2212) відпрацювали. Третя — за командою 31.12: УСІ відео в черзі
    # на момент старту (підтверджені, ті, що чекають підтвердження, і ще не надіслані), спершу шортси, потім
    # хайлайти, по одному з паузою 7 хв. Нові відео після старту — як завжди.
    BURST = "burst_3112"
    BURST_OLD = "burst_2212"
    BURST_LIST = "burst_3112_list"
    BURST_TRIED = "burst_3112_tried"
    BURST_GAP_S = 7 * 60          # пауза між відео
    BURST_FROM = "2026-12-31T00:00:00+02:00"       # команда дана 31.12 — раніше (напр. у тестах) не запускається
    BURST_DEADLINE = "2027-01-03T00:00:00+02:00"   # не почалась до цього часу — не запускається зовсім

    def _burst_ids(self, key: str) -> list[str]:
        return [x for x in (self.db.get(key) or "").split(",") if x]

    def burst_items(self) -> list[dict]:
        """Що ще публікуємо: відео зі списку на момент старту (шортси, потім хайлайти), ще не опубліковані."""
        tried = set(self._burst_ids(self.BURST_TRIED))
        out = []
        for x in self._burst_ids(self.BURST_LIST):
            i = self.db.get_item(int(x))
            if i and i["status"] == "approved" and x not in tried and not self.db.get(f"held:{i['id']}"):
                out.append(i)
        return out

    def start_burst(self, now: int) -> None:
        """ОДИН РАЗ (рішення користувача 31.12): випустити ВСЕ, що є в черзі (і непідтверджене), — по одному,
        з паузою 7 хв, спершу шортси. Запускається один раз після оновлення (лише основний канал)."""
        from datetime import datetime
        if self.db.get(self.BURST) or self.cfg.get("channel"):
            return
        if now < datetime.fromisoformat(self.BURST_FROM).timestamp():
            return
        if now > datetime.fromisoformat(self.BURST_DEADLINE).timestamp():
            self.db.set(self.BURST, "expired")
            return
        if self.db.get(self.BURST_OLD) == "on":
            self.db.set(self.BURST_OLD, "done")          # перша разова — далі її продовжує ця
        items = [i for i in self.db.items("status IN ('approved','notified','queued')",
                                          order="slot_at IS NULL, slot_at, qpos, id")
                 if not self.db.get(f"held:{i['id']}")]
        items.sort(key=lambda i: i.get("kind") == "highlight")   # спершу шортси, потім хайлайти
        for i in items:   # рішення користувача: «усі в черзі» — непідтверджені теж; далі звичайний шлях підтверджених
            if i["status"] != "approved":
                self.db.update_item(i["id"], status="approved")
                self.db.event(i["id"], "approved", {"by": "burst_3112"})
                if hasattr(self.app.bot, "refresh"):
                    try:
                        self.app.bot.refresh(i["id"])
                    except Exception:  # noqa: BLE001
                        pass
        self.db.set(self.BURST_LIST, ",".join(str(i["id"]) for i in items))
        self.db.set(self.BURST, "on")
        n_s = sum(1 for i in items if i.get("kind") != "highlight")
        log.info("Разова публікація: шортсів %s, хайлайтів %s — по одному, пауза 7 хв", n_s, len(items) - n_s)
        if hasattr(self.app.bot, "send"):
            self.app.bot.send(f"🚀 Разова публікація всього з черги: шортсів — {n_s}, хайлайтів — "
                              f"{len(items) - n_s}. Публікую по одному (спершу шортси), пауза 7 хв між відео.")

    def burst_status(self, now: int) -> str:
        """Рядок для «🕐 Статус»: як іде разова публікація (порожньо — її не було)."""
        st = self.db.get(self.BURST)
        if not st or st == "wait":
            return ""
        tried = self._burst_ids(self.BURST_TRIED)
        posted = sum(1 for x in tried if (self.db.get_item(int(x)) or {}).get("status") == "posted")
        if st == "done":
            return f"🚀 Разова публікація завершена: випущено {posted} з {len(tried)}."
        if st == "expired":
            return "🚀 Разова публікація не запускалась (оновлення прийшло після 03.01 00:00)."
        left = len(self.burst_items())
        why = ""
        if self.db.get("stopped") == "1":
            why = " — ⛔ зупинено кнопкою «Стоп публікацій»"
        elif (self.cfg.get("power") or {}).get("hold_during_stream") and self.stream_reason(now):
            why = " — чекає кінця стріму"
        elif self.db.get("burst_last"):
            why = f" — зараз публікується #{self.db.get('burst_last')}"
        else:
            nxt = int(float(self.db.get("burst_next") or 0))
            if nxt > now:
                why = f" — наступне через {max(1, (nxt - now + 59) // 60)} хв"
        return f"🚀 Разова публікація йде: випущено {posted}, залишилось {left}{why}."

    def run_burst(self, now: int) -> None:
        self.start_burst(now)
        if self.db.get(self.BURST) != "on" or self.db.get("stopped") == "1":
            return
        if (self.cfg.get("power") or {}).get("hold_during_stream") and self.stream_reason(now):
            return
        pub = self.app.publisher
        last = self.db.get("burst_last")
        if last:
            item = self.db.get_item(int(last))
            if item and not self.db.get(f"held:{item['id']}") and (pub.is_active(item["id"])
                                                                   or item["status"] == "publishing"):
                return                                  # ще публікується (на «⏸ Пауза» — не чекаємо, далі)
            self.db.set("burst_last", None)
            self.db.set("burst_next", now + self.BURST_GAP_S)
            return
        if pub.active or now < int(float(self.db.get("burst_next") or 0)):
            return                                      # іде інша публікація або пауза 7 хв
        items = self.burst_items()
        if not items:
            self.db.set(self.BURST, "done")
            log.info("Разова публікація завершена")
            if hasattr(self.app.bot, "send"):
                self.app.bot.send("✅ Разова публікація завершена — усе з черги випущено.")
            return
        item = items[0]
        if item["slot_at"]:
            self.db.x("UPDATE slots SET state='done' WHERE slot_at=? AND item_id=?", (item["slot_at"], item["id"]))
        self.db.set("burst_last", str(item["id"]))
        self.db.set(self.BURST_TRIED, ",".join(self._burst_ids(self.BURST_TRIED) + [str(item["id"])]))
        log.info("Разова публікація: #%s", item["id"])
        pub.start(item["id"])

    def skip(self, item: dict) -> None:
        skips = item["skips"] + 1
        title = self._title(item)
        self.db.event(item["id"], "skipped", {"title": title, "skips": skips})
        if skips >= int(self.cfg["max_skips"]):
            try:
                mp4, js = move_pair(item["mp4"], item["json"], Path(self.cfg["paths"]["skipped"]))
            except OSError as e:
                log.error("#%s: не вдалося перенести в skipped/: %s", item["id"], e)
                mp4, js = item["mp4"], item["json"]
            media.drop_previews(item["mp4"], self.cfg)
            try:
                data = read_json(js)
                data["status"] = "skipped"
                write_json(js, data)
            except Exception:  # noqa: BLE001
                pass
            self.db.update_item(item["id"], status="skipped", skips=skips, mp4=mp4, json=js)
            self.db.event(item["id"], "moved_to_skipped", {"title": title})
            if hasattr(self.app.bot, "remove_item_msgs"):
                self.app.bot.remove_item_msgs(item["id"])   # більше не актуальний — з чату прибираємо
            else:
                self.app.bot.refresh(item["id"])
            self.app.bot.send(f"🗑 Шортс #{item['id']} «{title}» пропущено {skips} рази — "
                              f"файли перенесено в skipped/.")
            log.info("#%s → skipped/", item["id"])
        else:
            self.db.update_item(item["id"], status="queued", skips=skips, qpos=self.db.next_qpos())
            self.app.bot.refresh(item["id"])
            self.db.update_item(item["id"], slot_at=None)
            log.info("#%s пропущено (%s/%s) → у кінець черги", item["id"], skips, self.cfg["max_skips"])

    def cancel(self, item_id: int, by="") -> dict:
        """Скасувати шортс: файл — у папку «скасовані», слот звільняється, черга зсувається (наступний — у цей слот)."""
        item = self.db.get_item(item_id)
        if not item or item["status"] not in ("queued", "notified", "approved"):
            raise ValueError("Цей шортс уже не можна скасувати (публікується, опублікований або прибраний)")
        if self.app.publisher.is_active(item_id):
            raise ValueError("Шортс уже публікується")
        now = now_ts()
        origin = str(Path(item["mp4"]).parent)
        try:
            mp4, js = move_pair(item["mp4"], item["json"], Path(self.cfg["paths"]["cancelled"]))
        except OSError as e:
            raise ValueError(f"Не вдалося перенести файл у папку скасованих: {e}") from e
        media.drop_previews(item["mp4"], self.cfg)
        if item["slot_at"]:
            if item["slot_at"] > now:  # слот ще попереду — віддаємо його наступному в черзі
                self.db.x("UPDATE slots SET state='pending', item_id=NULL WHERE slot_at=? AND item_id=?",
                          (item["slot_at"], item_id))
            else:
                self.db.x("UPDATE slots SET state='done' WHERE slot_at=? AND item_id=?", (item["slot_at"], item_id))
        self.db.update_item(item_id, status="cancelled", mp4=mp4, json=js, note=None)
        self.db.set(f"cancel_from:{item_id}", origin)
        self.db.event(item_id, "cancelled", {"by": by, "title": self._title(self.db.get_item(item_id))})
        log.info("#%s скасовано → %s", item_id, mp4)
        if hasattr(self.app.bot, "remove_item_msgs"):
            self.app.bot.remove_item_msgs(item_id)   # чат — лише актуальне; повернути можна в панелі («Скасовані»)
        else:
            self.app.bot.refresh(item_id)
        self.process_notifications(now, min_lead=60)  # наступний із черги — одразу в цей слот
        return self.db.get_item(item_id)

    def restore(self, item_id: int) -> dict:
        """Повернути скасований шортс: файл назад у папку з шортсами, першим у черзі."""
        item = self.db.get_item(item_id)
        if not item or item["status"] != "cancelled":
            raise ValueError("Цей шортс не скасований")
        if not Path(item["mp4"]).exists():
            raise ValueError("Файл у папці скасованих не знайдено")
        origin = Path(self.db.get(f"cancel_from:{item_id}") or self.cfg["paths"]["ready"])
        ready = Path(self.cfg["paths"]["ready"]).resolve()
        if ready != origin.resolve() and ready not in origin.resolve().parents:
            origin = ready  # папку з шортсами змінили — повертаємо в поточну
        mp4, js = move_pair(item["mp4"], item["json"], origin)
        self.db.update_item(item_id, status="queued", mp4=mp4, json=js, slot_at=None, qpos=self.db.first_qpos(),
                            note="↩️ Повернуто зі скасованих — перший у черзі")
        self.db.set(f"cancel_from:{item_id}", None)
        self.db.event(item_id, "restored", {})
        self.app.bot.refresh(item_id)
        self.db.update_item(item_id, note=None)
        return self.db.get_item(item_id)

    def process_notifications(self, now: int, min_lead: int | None = None) -> None:
        if self.db.get("paused") == "1":
            return  # пауза: нові шортси не надсилаються, слоти минають порожніми
        lead = int(self.cfg["notify_before_minutes"]) * 60
        forced = min_lead
        min_lead = int(self.cfg["min_notify_lead_minutes"]) * 60
        if (self.cfg.get("power") or {}).get("sleep_between_slots"):
            min_lead = 60  # ПК прокидається за 5 хв — сповіщення має встигнути
        if forced is not None:
            min_lead = forced
        for s in self.db.q("SELECT * FROM slots WHERE state='pending' AND slot_at>? AND slot_at<=? "
                           "ORDER BY slot_at", (now + min_lead, now + lead)):
            item = self._next_item(s.get("lane") or "short")
            if not item:
                continue  # для цієї доріжки (шортси / хайлайти) черга порожня
            with self.db.tx():
                self.db.conn.execute("UPDATE slots SET item_id=?, state='notified' WHERE slot_at=?",
                                     (item["id"], s["slot_at"]))
                self.db.conn.execute("UPDATE items SET status='notified', slot_at=? WHERE id=?",
                                     (s["slot_at"], item["id"]))
            try:
                self.app.bot.notify_item(item["id"])
            except Exception as e:  # noqa: BLE001
                log.error("Не вдалося надіслати сповіщення #%s: %s — спробую пізніше", item["id"], e)
                with self.db.tx():
                    self.db.conn.execute("UPDATE slots SET item_id=NULL, state='pending' WHERE slot_at=?",
                                         (s["slot_at"],))
                    self.db.conn.execute("UPDATE items SET status='queued', slot_at=NULL WHERE id=?", (item["id"],))
                return
            self.db.event(item["id"], "notified", {"slot": s["slot_at"]})
            log.info("Сповіщення: #%s на слот %s", item["id"], fmt_slot(self.cfg, s["slot_at"]))
