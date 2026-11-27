"""TikTok через Content Posting API (Direct Post, FILE_UPLOAD)."""
from __future__ import annotations

import hashlib
import json
import logging
import os
import secrets as pysecrets
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlencode, urlparse

import requests

from .base import Platform, PublishError, RateLimited, TokenExpired

log = logging.getLogger("tiktok")

API = "https://open.tiktokapis.com"
AUTH_URL = "https://www.tiktok.com/v2/auth/authorize/"
SCOPES = "user.info.basic,user.info.stats,video.publish,video.upload,video.list"
MB = 1024 * 1024
# обмеження TikTok → не стукати до кінця паузи (секунди)
LIMIT_ERRORS = {"rate_limit_exceeded": 3600, "spam_risk_too_many_posts": 24 * 3600,
                "spam_risk_too_many_pending_share": 6 * 3600, "spam_risk_user_banned_from_posting": 24 * 3600,
                "spam_risk": 24 * 3600, "reached_active_user_cap": 24 * 3600}
# помилки, які повтор не виправить — без повторних спроб, з поясненням
PERMANENT_ERRORS = {
    "unaudited_client_can_only_post_to_private_accounts":
        "застосунок TikTok ще не пройшов перевірку — він може публікувати лише в ПРИВАТНИЙ акаунт. "
        "Зробіть акаунт приватним (TikTok → Налаштування → Конфіденційність → Приватний акаунт) або подайте застосунок на перевірку",
    "privacy_level_option_mismatch": "TikTok не дозволяє обраний рівень приватності",
    "duration_check_failed": "відео задовге для TikTok",
    "file_format_check_failed": "TikTok не прийняв формат файлу",
}
TOKEN_ERRORS = {"access_token_invalid", "token_not_authorized_for_specified_scope",
                "scope_not_authorized", "invalid_token"}


class TikTok(Platform):
    key = "tiktok"
    name = "TikTok"

    @property
    def token_file(self):
        return self.tokens_dir / "tiktok_token.json"

    # ---------- токени ----------
    def _save(self, j: dict) -> dict:
        now = int(time.time())
        tok = {
            "access_token": j["access_token"],
            "refresh_token": j.get("refresh_token"),
            "open_id": j.get("open_id"),
            "scope": j.get("scope"),
            "expires_at": now + int(j.get("expires_in", 86400)),
            "refresh_expires_at": now + int(j.get("refresh_expires_in", 365 * 86400)),
        }
        self.tokens_dir.mkdir(parents=True, exist_ok=True)
        self.token_file.write_text(json.dumps(tok, indent=2), encoding="utf-8")
        return tok

    def _oauth(self, **data) -> dict:
        data.update(client_key=self.secrets["TIKTOK_CLIENT_KEY"],
                    client_secret=self.secrets["TIKTOK_CLIENT_SECRET"])
        try:
            r = requests.post(f"{API}/v2/oauth/token/", data=data, timeout=60,
                              headers={"Content-Type": "application/x-www-form-urlencoded"})
            return r.json()
        except (requests.RequestException, ValueError) as e:
            raise PublishError(f"TikTok OAuth: {e}") from e

    def _token(self) -> str:
        if not self.token_file.exists():
            raise TokenExpired("немає токена TikTok")
        tok = json.loads(self.token_file.read_text(encoding="utf-8"))
        if tok.get("expires_at", 0) - 300 > time.time():
            return tok["access_token"]
        if not tok.get("refresh_token") or tok.get("refresh_expires_at", 0) < time.time():
            raise TokenExpired("refresh-токен TikTok протерміновано")
        j = self._oauth(grant_type="refresh_token", refresh_token=tok["refresh_token"])
        if "access_token" not in j:
            raise TokenExpired(f"не вдалося оновити токен TikTok: {j.get('error_description') or j}")
        return self._save(j)["access_token"]

    def _post(self, path: str, body: dict, params: dict | None = None) -> dict:
        headers = {"Authorization": f"Bearer {self._token()}",
                   "Content-Type": "application/json; charset=UTF-8"}
        try:
            r = requests.post(f"{API}{path}", headers=headers, json=body, params=params, timeout=60)
            j = r.json()
        except (requests.RequestException, ValueError) as e:
            raise PublishError(f"TikTok {path}: {e}") from e
        err = j.get("error") or {}
        code = err.get("code")
        if code and code != "ok":
            msg = f"TikTok {code}: {err.get('message')}"
            if code in TOKEN_ERRORS or r.status_code == 401:
                raise TokenExpired(msg)
            if code in PERMANENT_ERRORS:
                e = PublishError(f"{msg} — {PERMANENT_ERRORS[code]}")
                e.permanent = True
                raise e
            if code in LIMIT_ERRORS or r.status_code == 429:
                raise RateLimited(msg, int(time.time()) + LIMIT_ERRORS.get(code, 3600))
            raise PublishError(msg)
        return j.get("data") or {}

    def token_warning(self) -> str | None:
        if not self.token_file.exists():
            return None
        tok = json.loads(self.token_file.read_text(encoding="utf-8"))
        days = (tok.get("refresh_expires_at", 0) - time.time()) / 86400
        if days < 14:
            return (f"⏳ Refresh-токен TikTok спливає через {max(0, int(days))} дн. "
                    f"Оновіть заздалегідь: {self.reauth_hint}")
        return None

    # ---------- авторизація (Login Kit, PKCE) ----------
    def auth_begin(self) -> dict:
        """Крок 1: адреса для входу в TikTok. Повертає {'url', 'verifier', 'state', 'local'}."""
        if not self.secrets["TIKTOK_CLIENT_KEY"] or not self.secrets["TIKTOK_CLIENT_SECRET"]:
            raise PublishError("Спершу заповніть Client key і Client secret TikTok")
        redirect = self.pcfg["redirect_uri"]
        verifier = pysecrets.token_urlsafe(64)[:64]
        challenge = hashlib.sha256(verifier.encode()).hexdigest()  # TikTok (desktop) очікує hex
        state = pysecrets.token_hex(8)
        url = AUTH_URL + "?" + urlencode({
            "client_key": self.secrets["TIKTOK_CLIENT_KEY"], "response_type": "code", "scope": SCOPES,
            "redirect_uri": redirect, "state": state,
            "code_challenge": challenge, "code_challenge_method": "S256"})
        local = urlparse(redirect).hostname in ("localhost", "127.0.0.1")
        return {"url": url, "verifier": verifier, "state": state, "local": local}

    def auth_wait_local(self, flow: dict, timeout: int = 600) -> str:
        """Крок 2 (redirect на localhost): чекає, поки браузер повернеться з кодом. Повертає URL-запит."""
        u = urlparse(self.pcfg["redirect_uri"])
        got: dict = {}

        class H(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                q = parse_qs(urlparse(self.path).query)
                got.update({k: v[0] for k, v in q.items()})
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                ok = "code" in got
                self.wfile.write(("<h2>Готово! TikTok підключено, вкладку можна закрити.</h2>" if ok
                                  else "<h2>Помилка авторизації TikTok</h2>").encode())

            def log_message(self, *a):
                pass

        srv = HTTPServer((u.hostname, u.port or 80), H)
        srv.timeout = 5
        deadline = time.time() + timeout
        try:
            while "code" not in got and "error" not in got and time.time() < deadline:
                srv.handle_request()
        finally:
            srv.server_close()
        if "code" not in got:
            raise PublishError(f"TikTok не повернув код: {got.get('error_description') or got.get('error') or 'час вийшов'}")
        return "?" + urlencode(got)

    def auth_finish(self, flow: dict, redirected_url: str) -> dict:
        """Крок 3: обмін коду на токени; redirected_url — адреса, на яку повернув TikTok."""
        q = parse_qs(urlparse(redirected_url.strip()).query)
        code = (q.get("code") or [""])[0]
        if not code:
            raise PublishError("В адресі немає параметра code — скопіюйте адресу повністю")
        if q.get("state") and q["state"][0] != flow["state"]:
            raise PublishError("Адреса від іншої спроби входу — почніть авторизацію заново")
        j = self._oauth(grant_type="authorization_code", code=code, redirect_uri=self.pcfg["redirect_uri"],
                        code_verifier=flow["verifier"])
        if "access_token" not in j:
            raise PublishError(f"TikTok не видав токен: {j.get('error_description') or j}")
        return self._save(j)

    def authorize(self) -> None:
        """Авторизація з консолі."""
        try:
            flow = self.auth_begin()
        except PublishError as e:
            print(e)
            return
        print("Відкрийте посилання та дозвольте доступ:\n", flow["url"])
        threading.Thread(target=lambda: webbrowser.open(flow["url"]), daemon=True).start()
        try:
            back = self.auth_wait_local(flow) if flow["local"] else \
                input("Вставте повну адресу, на яку вас перенаправило: ")
            tok = self.auth_finish(flow, back)
        except PublishError as e:
            print("Помилка авторизації:", e)
            return
        print(f"Токен TikTok збережено: {self.token_file} (scope: {tok.get('scope')})")

    def token_info(self) -> dict:
        if not self.token_file.exists():
            return {"connected": False}
        tok = json.loads(self.token_file.read_text(encoding="utf-8"))
        return {"connected": True, "refresh_expires_at": tok.get("refresh_expires_at"), "scope": tok.get("scope")}

    # ---------- публікація ----------
    def _creator(self) -> dict:
        return self._post("/v2/post/publish/creator_info/query/", {})

    def publish(self, video_path: str, meta) -> dict:
        if self.pcfg.get("inbox", True):
            return self._publish_inbox(video_path)
        creator = self._creator()
        username = creator.get("creator_username") or ""
        options = creator.get("privacy_level_options") or []
        want = "PUBLIC_TO_EVERYONE" if self.pcfg.get("public") else "SELF_ONLY"
        note = ""
        if options and want not in options:
            note = f"TikTok не дозволяє {want}, опубліковано як SELF_ONLY"
            want = "SELF_ONLY"

        size, chunk, count = self._chunks(video_path)
        init = self._post("/v2/post/publish/video/init/", {
            "post_info": {
                "title": meta.tiktok_text[:2200],
                "privacy_level": want,
                "disable_comment": bool(self.pcfg.get("disable_comment")),
                "disable_duet": bool(self.pcfg.get("disable_duet")),
                "disable_stitch": bool(self.pcfg.get("disable_stitch")),
                "video_cover_timestamp_ms": 1000,
            },
            "source_info": {"source": "FILE_UPLOAD", "video_size": size,
                            "chunk_size": chunk, "total_chunk_count": count},
        })
        publish_id, upload_url = init["publish_id"], init["upload_url"]
        self._upload(video_path, upload_url, size, chunk, count)

        out = {"id": publish_id, "url": f"https://www.tiktok.com/@{username}" if username else "",
               "privacy": want}
        deadline = time.time() + 15 * 60
        while time.time() < deadline:
            time.sleep(10)
            try:
                st = self._post("/v2/post/publish/status/fetch/", {"publish_id": publish_id})
            except PublishError as e:
                log.warning("TikTok status: %s", e)
                continue
            status = st.get("status")
            if status == "FAILED":
                raise PublishError(f"TikTok: {st.get('fail_reason')}")
            if status == "PUBLISH_COMPLETE":
                ids = st.get("publicaly_available_post_id") or st.get("publicly_available_post_id") or []
                if ids:
                    out["post_id"] = str(ids[0])
                    out["url"] = f"https://www.tiktok.com/@{username}/video/{ids[0]}"
                break
        else:
            note = (note + "; " if note else "") + "TikTok ще обробляє відео"
        if want == "SELF_ONLY":
            note = (note + "; " if note else "") + "опубліковано приватно — відкрийте вручну в застосунку"
        if note:
            out["note"] = note
        return out

    @staticmethod
    def _chunks(video_path: str) -> tuple[int, int, int]:
        size = os.path.getsize(video_path)
        if size <= 64 * MB:
            return size, size, 1
        chunk = 10 * MB
        return size, chunk, size // chunk  # останній шматок забирає залишок (≤ 20 МБ)

    def _publish_inbox(self, video_path: str) -> dict:
        """Чернетка у вхідні TikTok (Upload to TikTok, video.upload): працює й без перевірки застосунку, акаунт
        публічний. Вам приходить сповіщення — відкриваєте, натискаєте «Опублікувати». Перевірки статусу — рідко."""
        size, chunk, count = self._chunks(video_path)
        init = self._post("/v2/post/publish/inbox/video/init/", {
            "source_info": {"source": "FILE_UPLOAD", "video_size": size,
                            "chunk_size": chunk, "total_chunk_count": count}})
        publish_id = init["publish_id"]
        self._upload(video_path, init["upload_url"], size, chunk, count)
        out = {"id": publish_id, "url": "", "inbox": True,
               "note": "у вхідних TikTok — відкрийте сповіщення в застосунку й натисніть «Опублікувати»"}
        for wait in (15, 30, 60, 120, 240):
            time.sleep(wait)
            try:
                st = self._post("/v2/post/publish/status/fetch/", {"publish_id": publish_id})
            except PublishError as e:
                log.warning("TikTok status: %s", e)
                continue
            status = st.get("status")
            if status == "FAILED":
                raise PublishError(f"TikTok: {st.get('fail_reason')}")
            if status in ("SEND_TO_USER_INBOX", "PUBLISH_COMPLETE"):
                return out
        out["note"] = "TikTok ще обробляє — чернетка з'явиться у вхідних TikTok"
        return out

    def _upload(self, video_path: str, upload_url: str, size: int, chunk: int, count: int) -> None:
        with open(video_path, "rb") as f:
            for i in range(count):
                start = i * chunk
                end = size - 1 if i == count - 1 else start + chunk - 1
                f.seek(start)
                data = f.read(end - start + 1)
                try:
                    r = requests.put(upload_url, data=data, timeout=900, headers={
                        "Content-Type": "video/mp4", "Content-Length": str(len(data)),
                        "Content-Range": f"bytes {start}-{end}/{size}"})
                except requests.RequestException as e:
                    raise PublishError(f"TikTok upload: {e}") from e
                if r.status_code not in (200, 201, 206):
                    raise PublishError(f"TikTok upload HTTP {r.status_code}: {r.text[:200]}")

    def get_views(self, result: dict) -> int | None:
        pid = result.get("post_id")
        if not pid:
            return None  # приватні пости не мають публічного id
        data = self._post("/v2/video/query/", {"filters": {"video_ids": [pid]}},
                          params={"fields": "id,view_count"})
        vids = data.get("videos") or []
        return int(vids[0].get("view_count", 0)) if vids else None

    def get_stats(self, result: dict) -> dict:
        pid = result.get("post_id")
        if not pid:
            return {}  # приватні пости не мають публічного id
        data = self._post("/v2/video/query/", {"filters": {"video_ids": [pid]}},
                          params={"fields": "id,view_count,like_count,comment_count,share_count"})
        vids = data.get("videos") or []
        if not vids:
            return {}
        v = vids[0]
        return {"views": v.get("view_count"), "likes": v.get("like_count"), "comments": v.get("comment_count")}

    def account_stats(self) -> dict:
        try:
            r = requests.get(f"{API}/v2/user/info/", params={"fields": "follower_count,likes_count,video_count"},
                             headers={"Authorization": f"Bearer {self._token()}"}, timeout=60)
            j = r.json()
        except (requests.RequestException, ValueError) as e:
            raise PublishError(f"TikTok user/info: {e}") from e
        err = (j.get("error") or {}).get("code")
        if err and err != "ok":
            raise PublishError(f"TikTok {err}: {(j.get('error') or {}).get('message')} "
                               "(для підписників потрібен дозвіл user.info.stats — авторизуйте TikTok заново)")
        u = (j.get("data") or {}).get("user") or {}
        return {"followers": u.get("follower_count"), "likes": u.get("likes_count"), "videos": u.get("video_count")}

    def check(self) -> str:
        c = self._creator()
        return (f"@{c.get('creator_username')}, доступні рівні приватності: "
                f"{', '.join(c.get('privacy_level_options') or [])}")
