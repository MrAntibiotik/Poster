"""YouTube Shorts (і хайлайти — звичайні відео) через YouTube Data API v3 (OAuth)."""
from __future__ import annotations

import logging
import os
import re
import time

from .base import Platform, PublishError, RateLimited, Stopped, TokenExpired

log = logging.getLogger("youtube")

PRIVACY_UA = {"public": "відкрите", "unlisted": "за посиланням", "private": "приватне"}

SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.readonly",
]


def _next_pacific_midnight(now: float | None = None) -> int:
    """Коли YouTube скидає денні ліміти: північ за тихоокеанським часом."""
    from datetime import datetime, timedelta, timezone
    try:
        from zoneinfo import ZoneInfo
        tz = ZoneInfo("America/Los_Angeles")
    except Exception:  # noqa: BLE001 — на Windows без tzdata: зимовий час (UTC−8)
        tz = timezone(timedelta(hours=-8))
    dt = datetime.fromtimestamp(now if now is not None else time.time(), tz)
    nxt = (dt + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return int(nxt.timestamp())


def _net_errors() -> tuple:
    """Обриви зв'язку (тайм-аут, скинуте з'єднання, DNS) — не відповідь YouTube."""
    errs = [OSError, TimeoutError, ConnectionError]
    try:
        import httplib2
        errs.append(httplib2.HttpLib2Error)
    except ImportError:
        pass
    return tuple(errs)


def _clean(text: str) -> str:
    return re.sub(r"[<>]", "", text or "")


class YouTube(Platform):
    key = "youtube"
    name = "YouTube"

    @property
    def token_file(self):
        return self.tokens_dir / "youtube_token.json"

    # ---------- авторизація ----------
    @property
    def authorized_file(self):
        return self.tokens_dir / "youtube_authorized_at.txt"

    REAUTH_DAYS = 7   # проєкт Google у режимі «Testing»: Google відкликає доступ через 7 днів

    def token_warning(self) -> str | None:
        """Нагадування за день до того, як Google відкличе доступ (режим «Testing» — 7 днів).
        Вимкнути (якщо проєкт Google опубліковано): platforms.youtube.weekly_reauth_reminder = false."""
        if not self.pcfg.get("weekly_reauth_reminder", True):
            return None
        try:
            since = int(self.authorized_file.read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            return None
        left = self.REAUTH_DAYS * 86400 - (time.time() - since)
        if left > 36 * 3600:
            return None
        when = time.strftime("%d.%m %H:%M", time.localtime(since + self.REAUTH_DAYS * 86400))
        return ("⏳ YouTube скоро відключиться — Google відкликає доступ через 7 днів після підключення "
                f"(приблизно {when}). Підключіть знову: панель → YouTube → «🔑 Авторизувати YouTube».")

    def authorize(self, on_url=None, timeout_s: int | None = None) -> None:
        """Вхід у Google. on_url(посилання) — показати посилання (якщо браузер сам не відкрився, напр. панель
        запущена у фоні); timeout_s — не чекати вічно."""
        import webbrowser as _wb

        import google_auth_oauthlib.flow as gflow
        from google_auth_oauthlib.flow import InstalledAppFlow

        class _Browser:                        # спершу — посилання в панель, потім спроба відкрити браузер
            @staticmethod
            def get(using=None):
                return _Browser

            @staticmethod
            def open(url, new=0, autoraise=True):
                if on_url:
                    on_url(url)
                try:
                    return _wb.open(url, new=new, autoraise=autoraise)
                except Exception:  # noqa: BLE001 — браузер не відкрився: є посилання в панелі
                    return False

        secrets = self.pcfg["client_secrets_file"]
        flow = InstalledAppFlow.from_client_secrets_file(secrets, SCOPES)
        orig = gflow.webbrowser
        gflow.webbrowser = _Browser
        try:
            creds = flow.run_local_server(port=0, access_type="offline", prompt="consent",
                                          authorization_prompt_message="Відкрийте в браузері: {url}",
                                          success_message="Готово! Можна закрити вкладку.",
                                          timeout_seconds=timeout_s)
        except Exception as e:  # noqa: BLE001
            if type(e).__name__ == "WSGITimeoutError" or "timed out" in str(e).lower():
                raise RuntimeError("Час вийшов — вхід у Google не завершено. Натисніть «Авторизувати» ще раз "
                                   "і відкрийте посилання.") from e
            raise
        finally:
            gflow.webbrowser = orig
        self.tokens_dir.mkdir(parents=True, exist_ok=True)
        self.token_file.write_text(creds.to_json(), encoding="utf-8")
        self.authorized_file.write_text(str(int(time.time())), encoding="utf-8")   # для нагадування на 6-й день
        print(f"Токен YouTube збережено: {self.token_file}")

    # ---------- вхід з телефона (через бота) ----------
    PHONE_REDIRECT = "http://localhost:8766/"

    def phone_auth_begin(self) -> dict:
        """Посилання на вхід у Google, яке можна відкрити з будь-якого пристрою. Google поверне на
        http://localhost:8766/?code=… — на телефоні сторінка не відкриється, адресу надсилаєте боту."""
        from google_auth_oauthlib.flow import Flow
        flow = Flow.from_client_secrets_file(self.pcfg["client_secrets_file"], SCOPES,
                                             redirect_uri=self.PHONE_REDIRECT)
        url, state = flow.authorization_url(access_type="offline", prompt="consent")
        return {"url": url, "state": state, "verifier": flow.code_verifier}

    def phone_auth_finish(self, flow_data: dict, redirected: str) -> None:
        from urllib.parse import parse_qs, urlparse

        from google_auth_oauthlib.flow import Flow
        q = parse_qs(urlparse(redirected.strip()).query)
        code = (q.get("code") or [""])[0]
        if not code:
            raise PublishError("В адресі немає code= — скопіюйте адресу з рядка браузера повністю")
        if q.get("state") and q["state"][0] != flow_data["state"]:
            raise PublishError("Адреса від іншої спроби входу — натисніть «Авторизувати» ще раз")
        flow = Flow.from_client_secrets_file(self.pcfg["client_secrets_file"], SCOPES,
                                             redirect_uri=self.PHONE_REDIRECT, state=flow_data["state"],
                                             code_verifier=flow_data["verifier"])
        try:
            flow.fetch_token(code=code)
        except Exception as e:  # noqa: BLE001
            raise PublishError(f"Google не видав токен: {e}") from e
        self.tokens_dir.mkdir(parents=True, exist_ok=True)
        self.token_file.write_text(flow.credentials.to_json(), encoding="utf-8")
        self.authorized_file.write_text(str(int(time.time())), encoding="utf-8")

    def phone_auth_listen(self, timeout: int = 600) -> str | None:
        """Якщо посилання відкрили на цьому ПК — Google повернеться сюди сам: ловимо адресу (без копіювання)."""
        from http.server import BaseHTTPRequestHandler, HTTPServer
        got: dict = {}

        class H(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                got["path"] = self.path
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write("<h2>Готово! YouTube підключено — вкладку можна закрити.</h2>".encode())

            def log_message(self, *a):
                pass
        try:
            srv = HTTPServer(("127.0.0.1", 8766), H)
        except OSError:
            return None
        srv.timeout = 5
        deadline = time.time() + timeout
        try:
            while "path" not in got and time.time() < deadline:
                srv.handle_request()
        finally:
            srv.server_close()
        return got.get("path")

    def _creds(self):
        from google.auth.exceptions import RefreshError
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials

        if not self.token_file.exists():
            raise TokenExpired("немає токена YouTube")
        creds = Credentials.from_authorized_user_file(str(self.token_file), SCOPES)
        if not creds.valid:
            if not creds.refresh_token:
                raise TokenExpired("токен YouTube недійсний")
            try:
                creds.refresh(Request())
            except RefreshError as e:
                raise TokenExpired(f"не вдалося оновити токен YouTube: {e}") from e
            self.token_file.write_text(creds.to_json(), encoding="utf-8")
        return creds

    NET_TIMEOUT_S = 120   # без відповіді YouTube 2 хв — обрив і повтор шматка, а не вічне очікування

    def _api(self):
        from googleapiclient.discovery import build

        creds = self._creds()
        try:
            import google_auth_httplib2
            import httplib2
            raw = httplib2.Http(timeout=self.NET_TIMEOUT_S)
            # 308 у завантаженні YouTube — «шматок прийнято, давай далі», а не переадресація. Без цього httplib2
            # кидав «Redirected but the response is missing a Location: header» на КОЖНОМУ шматку (стандартний
            # build_http() з googleapiclient робить так само).
            raw.redirect_codes = raw.redirect_codes - {308}
            http = google_auth_httplib2.AuthorizedHttp(creds, http=raw)
            return build("youtube", "v3", http=http, cache_discovery=False)
        except ImportError:
            return build("youtube", "v3", credentials=creds, cache_discovery=False)

    @staticmethod
    def _http_error(e) -> Exception:
        status = getattr(getattr(e, "resp", None), "status", 0)
        text = str(e)
        if status == 401:
            return TokenExpired(f"YouTube 401: {text[:200]}")
        if status == 429 and "quota" not in text.lower() and "upload" not in text.lower():
            return RateLimited("YouTube: забагато запитів — повторю за 15 хв", int(time.time()) + 900)
        if status == 429 or "Video Uploads per day" in text or "uploadLimitExceeded" in text:
            # денний ліміт завантажень YouTube — до скидання (опівночі за тихоокеанським часом) не смикаємо
            return RateLimited("YouTube: вичерпано денний ліміт завантажень відео. Продовжу сам після "
                               "скидання ліміту (близько 10:00 за Києвом)", _next_pacific_midnight() + 300)
        if "quotaExceeded" in text:
            return PublishError("Вичерпано денну квоту YouTube API (скидається опівночі за тихоокеанським часом)")
        if "uploadLimitExceeded" in text:
            return PublishError("YouTube: перевищено ліміт завантажень для каналу")
        return PublishError(f"YouTube HTTP {status}: {text[:300]}")

    # ---------- публікація ----------
    UPLOAD_KEEP_S = 6 * 86400   # сеанс завантаження YouTube живе ~тиждень — продовжуємо, якщо молодший за 6 діб
    # Шматок одного запиту. Ціле відео одним запитом — обрив на 99% = усе заново (і без «живих» підтверджень).
    # 8 МБ для хайлайта на 3,5 ГБ — понад 400 запитів; 64 МБ — ~55. Шортс (до ~60 МБ) іде одним шматком.
    CHUNK_MB = 64
    HIGHLIGHT_CHUNK_MB = 500    # рішення користувача 22.12: хайлайти — шматками по 500 МБ (3,5 ГБ ≈ 7 запитів)
    # 30.12: шматок — не довше ~15 с (розмір підбирається за швидкістю), щоб «⏸»/гра зупиняли завантаження
    # за секунди, а не за хвилини; 64/500 МБ — верхня межа
    CHUNK_TARGET_S = 15
    CHUNK_MIN_MB = 8
    RESUME_TRIES = 8            # обривів підряд в одній спробі, далі — помилка (наступна спроба продовжить)

    def _remember(self, req, sig: dict) -> None:
        """Адресу сеансу завантаження — в базу: повтор / перезапуск / «Продовжити» продовжать ТОЙ САМИЙ запис."""
        uri = getattr(req, "resumable_uri", None)
        if uri:
            saved = self.load_upload() or {}
            if saved.get("uri") != uri:
                self.save_upload({"uri": uri, "at": time.time(), **sig})

    @staticmethod
    def _exists(yt, vid: str) -> bool:
        """Чи є відео на каналі (1 одиниця квоти; лише після продовженого завантаження)."""
        try:
            return bool(yt.videos().list(part="id", id=vid).execute().get("items"))
        except Exception as e:  # noqa: BLE001 — не вдалося перевірити: вважаємо, що є
            log.warning("YouTube: не вдалося перевірити відео %s: %s", vid, e)
            return True

    def _wait(self, n: int) -> None:
        for _ in range(min(300, 10 * 2 ** n) // 5):   # пауза перед продовженням; «Пауза»/«Стоп» — одразу
            if self.should_stop():
                raise Stopped("зупинено під час завантаження на YouTube")
            self._sleep(5)

    _sleep = staticmethod(time.sleep)

    def publish(self, video_path: str, meta) -> dict:
        from googleapiclient.errors import HttpError
        from googleapiclient.http import MediaFileUpload

        highlight = getattr(meta, "kind", "short") == "highlight"
        title = _clean(meta.yt_title)[:100].strip() or ("World of Tanks" if highlight else "Shorts")
        desc = _clean(meta.yt_description)
        tags_line = " ".join(t for t in meta.hashtags if t.lower() not in desc.lower())
        if tags_line:
            desc = f"{desc}\n\n{tags_line}".strip()
        # Рішення користувача (23.12): #Shorts не ставити ніколи (YouTube і так визначає шортс за форматом)
        desc = re.sub(r"(?i)\s*#shorts\b", "", desc).strip()
        title = re.sub(r"(?i)\s*#shorts\b", "", title).strip() or "World of Tanks"
        tags, total = [], 0
        for t in meta.yt_tags:
            t = _clean(t).lstrip("#")[:100]
            if t and total + len(t) + 3 <= 480:
                tags.append(t)
                total += len(t) + 3
        lang = self.pcfg.get("language") or "uk"
        privacy = self.pcfg.get("privacy", "public")
        category = str(self.pcfg.get("category_id", "20"))
        if highlight:
            hl = self.cfg.get("highlights") or {}
            privacy = hl.get("privacy") or privacy
            category = str(hl.get("category_id") or category)
        body = {
            "snippet": {"title": title, "description": desc[:5000], "tags": tags,
                        "categoryId": category,
                        "defaultLanguage": lang, "defaultAudioLanguage": lang},
            "status": {"privacyStatus": privacy, "selfDeclaredMadeForKids": False, "embeddable": True},
        }
        media = None
        size = os.path.getsize(video_path) if os.path.exists(video_path) else 0
        size_mb = size / 2**20
        sig = {"file": os.path.basename(video_path), "size": size}
        chunk_mb = self.HIGHLIGHT_CHUNK_MB if highlight else self.CHUNK_MB
        step = 256 * 1024
        cur_chunk = min(chunk_mb, 16) * 2**20      # перший шматок — помірний, далі — за виміряною швидкістю
        try:
            yt = self._api()

            def new_request(resume: dict | None = None):
                nonlocal media
                if media is not None and getattr(media, "_fd", None):
                    media._fd.close()
                media = MediaFileUpload(video_path, mimetype="video/mp4", chunksize=cur_chunk, resumable=True)
                r = yt.videos().insert(part="snippet,status", body=body, media_body=media,
                                       notifySubscribers=bool(self.pcfg.get("notify_subscribers", True)))
                if resume:   # продовжуємо ТОЙ САМИЙ запис на YouTube — без нового «Обробка незабаром розпочнеться»
                    r.resumable_uri = resume["uri"]
                    r._in_error_state = True
                return r

            saved = self.load_upload() or {}
            resumed = bool(saved.get("uri") and saved.get("file") == sig["file"] and saved.get("size") == size
                           and time.time() - float(saved.get("at") or 0) < self.UPLOAD_KEEP_S)
            if resumed:
                log.info("YouTube: продовжую незавершене завантаження %s (а не нове)", sig["file"])
            req = new_request(saved if resumed else None)
            resp = None
            fails = 0
            self.report(f"завантажую на YouTube ({size_mb:.0f} МБ)")
            while resp is None:
                if self.should_stop():   # «⏸ Пауза» / «⛔ Стоп» — після «Продовжити» завантаження піде далі з того ж місця
                    raise Stopped("зупинено під час завантаження на YouTube")
                t_chunk = time.time()
                try:
                    status, resp = req.next_chunk(num_retries=5)
                    took = time.time() - t_chunk
                    if took > 0.5 and getattr(media, "_chunksize", 0):
                        want = media._chunksize / took * self.CHUNK_TARGET_S
                        want = max(self.CHUNK_MIN_MB * 2**20, min(chunk_mb * 2**20, want))
                        cur_chunk = max(step, int(want) // step * step)
                        media._chunksize = cur_chunk
                except HttpError as e:
                    code = getattr(getattr(e, "resp", None), "status", 0)
                    if resumed and 400 <= code < 500 and code not in (401, 429):
                        # старий сеанс завантаження вже не дійсний (прострочений або запис видалено в Studio)
                        log.warning("YouTube: незавершене завантаження більше не дійсне (%s) — починаю заново", code)
                        self.save_upload(None)
                        resumed = False
                        req = new_request()
                        continue
                    if code >= 500 and fails < self.RESUME_TRIES:
                        self._remember(req, sig)
                        fails += 1
                        self.warn(f"YouTube відповів {code} — продовжую з того ж місця ({fails}/{self.RESUME_TRIES})")
                        req._in_error_state = True
                        self._wait(fails)
                        continue
                    raise
                except _net_errors() as e:   # обрив / тайм-аут — продовжуємо той самий
                    self._remember(req, sig)
                    fails += 1
                    if fails > self.RESUME_TRIES:
                        raise PublishError(f"YouTube: зв'язок обривається ({e}). Завантаження продовжиться з того ж "
                                           "місця при наступній спробі") from e
                    log.warning("YouTube: обрив під час завантаження (%s) — продовжую з того ж місця (%d/%d)",
                                e, fails, self.RESUME_TRIES)
                    self.warn(f"обрив зв'язку з YouTube ({str(e)[:120]}) — продовжую з того ж місця "
                              f"({fails}/{self.RESUME_TRIES})")
                    req._in_error_state = True
                    self._wait(fails)
                    continue
                self._remember(req, sig)
                fails = 0
                if status:   # кожен шматок — «живе» підтвердження для картки й «Статусу»
                    log.info("YouTube: завантажено %d%% з %.0f МБ", int(status.progress() * 100), size_mb)
                    self.report(f"завантажую на YouTube ({size_mb:.0f} МБ)")
        except HttpError as e:
            raise self._http_error(e) from e
        finally:  # інакше на Windows файл лишається заблокованим і не переноситься в posted/
            fd = getattr(media, "_fd", None)
            if fd:
                fd.close()
        self.save_upload(None)   # завантажено повністю
        vid = resp["id"]
        if resumed and not self._exists(yt, vid):
            # продовжували запис, який тим часом видалили в Studio, — відео немає; наступна спроба — з нуля
            raise PublishError("YouTube: запис цього завантаження видалено в Studio — завантажу заново")
        out = {"id": vid, "url": f"https://youtu.be/{vid}" if highlight else f"https://youtube.com/shorts/{vid}"}
        real = (resp.get("status") or {}).get("privacyStatus") or privacy
        out["privacy"] = real
        thumb = getattr(meta, "thumbnail", "")
        if thumb:
            try:  # власне прев'ю: YouTube дозволяє лише для підтвердженого каналу (телефон у налаштуваннях)
                yt.thumbnails().set(videoId=vid, media_body=MediaFileUpload(thumb, mimetype="image/jpeg")).execute()
                out["thumbnail"] = True
            except Exception as e:  # noqa: BLE001 — відео вже опубліковано, прев'ю — не критично
                log.warning("YouTube прев'ю %s: %s", vid, e)
                out["note"] = (f"прев'ю не встановлено ({str(e)[:150]}). Перевірте, що канал підтверджено "
                               "телефоном: youtube.com/verify")
        if real != privacy:
            out["note"] = (f"YouTube зробив відео «{PRIVACY_UA.get(real, real)}», хоча в налаштуваннях "
                           f"«{PRIVACY_UA.get(privacy, privacy)}». Так Google робить для API-проєктів без аудиту: "
                           "подайте форму YouTube API Services Audit (https://support.google.com/youtube/contact/yt_api_form), "
                           "а поки відкривайте відео вручну в YouTube Studio → Контент → Видимість.")
        return out

    def get_views(self, result: dict) -> int | None:
        from googleapiclient.errors import HttpError

        try:
            r = self._api().videos().list(part="statistics", id=result["id"]).execute()
        except HttpError as e:
            raise self._http_error(e) from e
        items = r.get("items") or []
        return int(items[0]["statistics"].get("viewCount", 0)) if items else None

    def get_stats(self, result: dict) -> dict:
        from googleapiclient.errors import HttpError

        try:
            r = self._api().videos().list(part="statistics", id=result["id"]).execute()
        except HttpError as e:
            raise self._http_error(e) from e
        items = r.get("items") or []
        if not items:
            return {}
        st = items[0].get("statistics") or {}
        num = lambda k: int(st[k]) if k in st else None  # noqa: E731
        return {"views": num("viewCount"), "likes": num("likeCount"), "comments": num("commentCount")}

    def account_stats(self) -> dict:
        from googleapiclient.errors import HttpError

        try:
            r = self._api().channels().list(part="statistics", mine=True).execute()
        except HttpError as e:
            raise self._http_error(e) from e
        items = r.get("items") or []
        if not items:
            return {}
        st = items[0].get("statistics") or {}
        subs = None if st.get("hiddenSubscriberCount") else int(st.get("subscriberCount") or 0)
        return {"followers": subs, "views": int(st.get("viewCount") or 0), "videos": int(st.get("videoCount") or 0)}

    def check(self) -> str:
        from googleapiclient.errors import HttpError

        try:
            r = self._api().channels().list(part="snippet", mine=True).execute()
        except HttpError as e:
            raise self._http_error(e) from e
        items = r.get("items") or []
        return f"канал «{items[0]['snippet']['title']}»" if items else "канал не знайдено"
