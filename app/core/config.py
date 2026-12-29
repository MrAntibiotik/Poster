"""Завантаження налаштувань: config.json (параметри) + .env (секрети)."""
from __future__ import annotations

import copy
import json
import logging
import os
import re
import sys
import time
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from zoneinfo import ZoneInfo

from app import ROOT as BASE_DIR  # noqa: E402
from app import VERSION  # noqa: E402,F401 — єдине джерело: config.py у корені програми
__all__ = ["VERSION"]  # реекспорт

PLATFORMS = ["youtube", "tiktok", "instagram", "facebook"]
SHORT = {"youtube": "YT", "tiktok": "TT", "instagram": "IG", "facebook": "FB"}
NAMES = {"youtube": "YouTube", "tiktok": "TikTok", "instagram": "Instagram", "facebook": "Facebook"}

DEFAULTS: dict = {
    "timezone": "Europe/Kyiv",
    "slots": ["10:00", "13:00", "16:00", "19:00", "21:00"],
    "notify_before_minutes": 60,
    "min_notify_lead_minutes": 5,
    "publish_on_approve": False,
    # Після «🚀 Опублікувати» бот питає назву й хештеги; публікація — лише після відповіді
    "ask_texts_before_publish": False,
    "catchup_minutes": 120,
    # Якщо шортс не підтвердили до слоту: wait — чекати й опублікувати одразу після «🚀» (ПК не засне),
    # skip — у кінець черги, auto — опублікувати самому з поточною назвою й хештегами
    "on_missed_approval": "wait",
    # Автооновлення з GitHub: перевірка кожні N хв, встановлення, коли бот нічим не зайнятий
    "updates": {"auto": True, "repo": "MrAntibiotik/poster", "branch": "main", "check_minutes": 60},
    # Сон між слотами (Windows): прокидатися за N хв до публікації, засинати, коли роботи немає
    "power": {"sleep_between_slots": False, "wake_before_minutes": 5,
              "quiet_minutes": 5,           # не засинати, поки минуло менше N хв від вашої дії в боті / публікації
              "hold_during_stream": False,  # під час стріму публікацію відкласти до його завершення
              # Рішення користувача 29.12: поки йде гра — Poster нічого не завантажує й не публікує (ні ffmpeg, ні
              # інтернету); завантаження на паузі, після гри продовжується з того ж місця
              "pause_while_gaming": True,
              "game_apps": ["WorldOfTanks.exe"],
              # Поки запущена будь-яка з цих програм — ПК не засне (стрім, гра)
              "no_sleep_apps": ["obs64.exe", "obs32.exe", "obs.exe", "Streamlabs OBS.exe", "Streamlabs Desktop.exe",
                                "XSplit.Core.exe", "Twitch Studio.exe", "PRISMLiveStudio.exe", "vMix64.exe",
                                "WorldOfTanks.exe", "wgc.exe", "lgc.exe"]},
    "max_skips": 3,
    # Шортси боїв, слабших за N (шкода або засвіт з імені файлу від Різака), не стають у чергу й не йдуть на
    # погодження (status hidden). Лише основний канал; 0 — без межі. Рішення користувача 21.12: 5000
    "min_battle_value": 5500,
    # Хайлайти (довгі горизонтальні відео від shorts-autocut): окрема черга і свій час публікації,
    # лише YouTube як звичайне відео (не Shorts). folder "" — Робочий стіл\Хайлайти
    "highlights": {
        "enabled": True,
        "folder": "",
        "slots": ["18:00"],        # 1–3 рази на день; окремо від слотів шортсів
        "privacy": "",             # "" — як для шортсів (platforms.youtube.privacy); або public / unlisted / private
        "category_id": "20",
        # Опис хайлайта на YouTube — опис вашого каналу (порожньо — опис від shorts-autocut + підпис footer).
        # Зверху — рядок про бій (шкода/засвіт), знизу — усі хештеги (обов'язкові + гри)
        "description": "",
        "battle_line": True,
    },
    "ready_status": "ready_to_post",
    # Хештеги, що ЗАВЖДИ додаються в кінець назви (YouTube) і підписів (TikTok / Instagram / Facebook)
    "always_hashtags": {
        "tags": ["#wot", "#wotua", "#mrantibiotik", "#танки"],
        # рішення користувача 22.12: у назві шортса завжди — хештег танка без пробілів (#Victorious) і ці хештеги
        "tank": True,
        "first": ["#mr_antibiotik", "#wotua", "#wot"],
        "in_title": True,
        "in_captions": True,
    },
    # Постійний підпис каналу: в опис YouTube і підписи TikTok / Instagram / Facebook (порожньо — без підпису)
    "footer": {"text": "", "in_description": True, "in_captions": True},
    # Відео без json: програма сама створить json (назва — з імені файлу, хештеги — за папкою гри)
    "auto_meta": {
        "enabled": True,
        "default_title": "",  # назва для безликих файлів; {game} — гра. Порожньо — «WoT — епічний момент 🔥»
        "hashtags": {
            "*": ["#gaming", "#ігри"],
            "WoT": ["#wot", "#worldoftanks", "#танки"],
        },
    },
    "scan_interval_seconds": 60,
    "regenerate_command": [],
    "regenerate_cwd": "",
    # Безкоштовне ШІ (Google Gemini) для назв, хештегів і текстів; ключ — GEMINI_API_KEY у .env
    "ai": {
        "enabled": True,
        "model": "gemini-3.5-flash",
        "hashtags_count": 5,
        "frames": 4,
        "temperature": 0.9,
        "channel_description": "український ігровий YouTube-канал",
        "extra_prompt": "",
        "language": "uk",  # мова текстів ШІ: uk або en
    },
    "ffmpeg": "ffmpeg",
    "ffprobe": "ffprobe",
    "dry_run": False,
    "lock_port": 47613,
    "graph_api_version": "v25.0",
    "paths": {
        "ready": "ready",
        "posted": "posted",
        "skipped": "skipped",
        "cancelled": "cancelled",  # шортси, які ви скасували вручну
        "data": "data",
        "tokens": "tokens",
        "log": "log.txt",
    },
    "telegram": {"bot_token": "", "chat_id": "", "queue_cards": True,
                 "preview_height": 720},  # якість відео в Telegram (0 — оригінал); на платформи завжди оригінал
    "retry": {"attempts": 3, "pause_seconds": 120},
    "reports": {"daily_time": "22:30", "stats_after_hours": 24, "health_check_time": "09:00",
                "weekly_day": 6},  # лідери тижня: 0 — понеділок … 6 — неділя (разом із щоденним звітом)
    "platforms": {
        "youtube": {
            "enabled": True,
            "client_secrets_file": "client_secret.json",
            "privacy": "public",
            "category_id": "20",
            "language": "uk",
            "add_shorts_hashtag": False,   # не використовується: #Shorts не ставимо ніколи (рішення 23.12)
            "notify_subscribers": True,
        },
        "instagram": {"enabled": True, "share_to_feed": True,
                      # діагностичний режим (тимчасово): одна спроба, без повторних завантажень і перебору копій
                      "single_attempt": True,
                      # вручну (напівавтомат): відео й підпис — вам у Telegram, публікуєте з телефона
                      "manual": False,
                      # (auto_max_seconds — колишня внутрішня межа 55 с; більше не використовується, у старих
                      # config.json ігнорується. Тривалість перевіряється за офіційними межами Reels API: 3 с – 15 хв)
                      # контейнер, що обробляється довше, перестає тримати Instagram для інших шортсів (сам чекає далі)
                      "block_max_min": 60,
                      # завантаження файлу частинами по 8 МБ (кожна — короткий запит; Meta обриває один запит після ~40 с)
                      "chunked_upload": False,
                      # рішення користувача: обробку одного контейнера чекаємо не довше (хв); далі — нове
                      # завантаження через 30 хв, ще одне через 60 хв, потім — вам у Telegram
                      "max_wait_min": 10,
                      # копія для Instagram — не довша (с); оригінал не змінюється; 0 — не обрізати
                      "max_seconds": 59.5,
                      "max_upload_mb": 100},  # важчі файли Instagram часто не приймає — шлемо копію 60 к/с ≤10 Мбіт/с
        "facebook": {"enabled": True},
        "tiktok": {
            "enabled": True,
            "public": False,
            "redirect_uri": "http://localhost:8765/callback/",
            "disable_comment": False,
            "disable_duet": False,
            "disable_stitch": False,
            "hashtags": ["#wot", "#wotua", "#вот", "#танки"],   # підпис TikTok: назва + саме ці хештеги
            "inbox": True,             # чернеткою у вхідні TikTok (ви натискаєте «Опублікувати») — для неперевіреного застосунку
            "backfill": True,          # досилати в TikTok уже опубліковані (YouTube/Instagram) шортси
            "backfill_gap_min": 30,    # пауза між досиланнями
            "daily_max": 12,           # усіх публікацій TikTok за 24 год (ліміт TikTok ~15 на автора за добу)
        },
    },
}

# Секрети: ім'я змінної в .env -> шлях у config.json (запасний варіант)
SECRETS = {
    "TELEGRAM_BOT_TOKEN": ("telegram", "bot_token"),
    "GITHUB_TOKEN": ("updates", "token"),
    "TELEGRAM_CHAT_ID": ("telegram", "chat_id"),
    "META_APP_ID": ("meta", "app_id"),
    "META_APP_SECRET": ("meta", "app_secret"),
    "META_PAGE_TOKEN": ("meta", "page_token"),
    "META_IG_TOKEN": ("meta", "ig_token"),
    "META_USER_TOKEN": ("meta", "user_token"),
    "IG_LOGIN_TOKEN": ("meta", "ig_login_token"),   # токен «Instagram Login» (graph.instagram.com)
    "FB_PAGE_ID": ("meta", "page_id"),
    "IG_USER_ID": ("meta", "ig_user_id"),
    "TIKTOK_CLIENT_KEY": ("tiktok", "client_key"),
    "TIKTOK_CLIENT_SECRET": ("tiktok", "client_secret"),
    "GEMINI_API_KEY": ("ai", "api_key"),
}


class ConfigError(Exception):
    pass


def _merge(base: dict, extra: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (extra or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def _dig(d: dict, path: tuple):
    for p in path:
        if not isinstance(d, dict):
            return None
        d = d.get(p)
    return d


def load_config(path: str | os.PathLike | None = None) -> dict:
    from app.core.layout import resolve_config
    path = resolve_config(path, BASE_DIR)   # основний канал — channels/main (старий config.json у корені переноситься)
    root = path.parent
    try:
        from dotenv import load_dotenv

        load_dotenv(root / ".env", override=True)  # зміни з панелі підхоплюються одразу
    except ImportError:  # pragma: no cover
        pass
    if not path.exists():
        raise ConfigError(
            f"Не знайдено {path}. Скопіюйте config.example.json у config.json і заповніть."
        )
    with open(path, encoding="utf-8") as f:
        try:
            user = json.load(f)
        except json.JSONDecodeError as e:
            raise ConfigError(f"Помилка в {path.name}: {e}") from e
    cfg = _merge(DEFAULTS, user)
    if user.get("channel") and "highlights" not in user:
        cfg["highlights"]["enabled"] = False  # хайлайти — лише основний канал (додаткові канали їх не беруть)
    if user.get("channel") and "min_battle_value" not in user:
        cfg["min_battle_value"] = 0  # межа «бій від 5500» — лише основний канал
    elif not user.get("channel") and user.get("min_battle_value") == 5000:
        cfg["min_battle_value"] = 5500  # рішення користувача 29.12: поріг 5000 → 5500 (старе збережене значення)
    cfg["config_path"] = str(path)
    cfg["root"] = str(root)
    cfg["env_path"] = str(root / ".env")

    for key, val in cfg["paths"].items():
        p = Path(os.path.expandvars(str(val)))
        cfg["paths"][key] = (p if p.is_absolute() else root / p).resolve()
    yt = cfg["platforms"]["youtube"]
    p = Path(yt["client_secrets_file"])
    yt["client_secrets_file"] = str(p if p.is_absolute() else root / p)

    cfg["secrets"] = {
        name: (os.environ.get(name) or str(_dig(user, path_) or "")).strip()
        for name, path_ in SECRETS.items()
    }

    slots = cfg["slots"]
    if not isinstance(slots, list) or not 1 <= len(slots) <= 6:
        raise ConfigError("slots: потрібно від 1 до 6 значень на кшталт \"13:00\"")
    for s in slots:
        if not re.fullmatch(r"([01]?\d|2[0-3]):[0-5]\d", str(s)):
            raise ConfigError(f"slots: неправильний час «{s}»")
    cfg["slots"] = sorted({_hm(s) for s in slots})
    try:
        cfg["reports"]["daily_time"] = _hm(cfg["reports"]["daily_time"])
        cfg["reports"]["health_check_time"] = _hm(cfg["reports"]["health_check_time"])
    except ValueError as e:
        raise ConfigError("reports.daily_time / health_check_time: очікується час «HH:MM»") from e
    cfg["tz"] = ZoneInfo(cfg["timezone"])
    hl = cfg["highlights"]
    try:
        hl["slots"] = sorted({_hm(x) for x in (hl.get("slots") or [])})[:3]
    except ValueError as e:
        raise ConfigError("highlights.slots: очікується час «HH:MM»") from e
    folder = str(hl.get("folder") or "").strip()
    if folder:
        fp = Path(os.path.expandvars(folder))
        hl["folder_path"] = (fp if fp.is_absolute() else root / fp).resolve()
    else:   # папку хайлайтів повідомляє Різак (…\Контент\Мій канал\Хайлайти); інакше — Робочий стіл\Хайлайти
        try:
            from app.channels.cutter_link import highlights_folder
            hl["folder_path"] = highlights_folder() or desktop_dir() / "Хайлайти"
        except Exception:  # noqa: BLE001
            hl["folder_path"] = desktop_dir() / "Хайлайти"
    return cfg


def desktop_dir() -> Path:
    """Справжній Робочий стіл (у т.ч. перенесений в OneDrive)."""
    if os.name == "nt":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders") as k:
                d = Path(os.path.expandvars(winreg.QueryValueEx(k, "Desktop")[0]))
                if d.is_dir():
                    return d
        except OSError:
            pass
        for d in (Path.home() / "OneDrive" / "Desktop", Path.home() / "OneDrive" / "Робочий стіл"):
            if d.is_dir():
                return d
    return Path.home() / "Desktop"


def highlights_on(cfg: dict) -> bool:
    hl = cfg.get("highlights") or {}
    return bool(hl.get("enabled")) and bool(hl.get("slots"))


def _hm(value) -> str:
    h, m = map(int, str(value).strip().split(":"))
    if not (0 <= h <= 23 and 0 <= m <= 59):
        raise ValueError(value)
    return f"{h:02d}:{m:02d}"


PATH_NAMES = {"ready": "Готові шортси", "posted": "Опубліковані", "skipped": "Пропущені", "cancelled": "Скасовані",
              "data": "data", "tokens": "tokens"}


def ensure_dirs(cfg: dict) -> None:
    """Створює робочі папки; якщо неможливо (немає диска тощо) — зрозуміла ConfigError."""
    for key in ("ready", "posted", "skipped", "cancelled", "data", "tokens"):
        path = Path(cfg["paths"][key])
        try:
            path.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            drive = path.anchor
            why = f"диска {drive} немає на цьому ПК" if drive and not Path(drive).exists() else str(e)
            raise ConfigError(
                f"Папку «{PATH_NAMES[key]}» ({path}) неможливо створити: {why}. "
                "Змініть її в панелі керування → «Розклад і папки» (кнопка 📂) і збережіть.") from e


def enabled_platforms(cfg: dict) -> list[str]:
    return [p for p in PLATFORMS if cfg["platforms"].get(p, {}).get("enabled")]


# Токени й ключі ніколи не потрапляють у журнал (log.txt, «📄 Журнал» у Telegram, панель)
SECRET_PATTERNS = [
    (re.compile(r"ya29\.[\w\-.]+"), "ya29.***"),                                  # Google access token
    (re.compile(r"1//[\w\-]{10,}"), "1//***"),                                     # Google refresh token
    (re.compile(r"\b(EAA|IGAA|IGQV)[A-Za-z0-9]{20,}"), r"\1***"),                  # Meta / Instagram
    (re.compile(r"\b\d{8,10}:[\w\-]{30,}"), "***:***"),                              # Telegram bot token
    (re.compile(r"(?i)\b(Basic|Bearer|OAuth)\s+[A-Za-z0-9+/=._\-]{12,}"), r"\1 ***"),
    (re.compile(r"(?i)\b(access_token|refresh_token|id_token|client_secret|code_verifier|"
                r"app_secret|password)(['\"]?\s*[:=]\s*['\"]?)[^'\"&\s,}]+"), r"\1\2***"),
    (re.compile(r"([?&]code=)[^&\s]+"), r"\1***"),                                     # одноразовий код OAuth
    (re.compile(r"GOCSPX-[\w\-]+"), "GOCSPX-***"),                                   # Google client secret
]


def redact(text: str) -> str:
    for rx, rep in SECRET_PATTERNS:
        text = rx.sub(rep, text)
    return text


class _RedactingFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return redact(super().format(record))


def _scrub_old_logs(log_path: Path) -> None:
    """Один раз: прибрати токени з уже записаних журналів (до версії, що їх ховає)."""
    mark = log_path.with_name(log_path.name + ".clean1")
    if mark.exists():
        return
    for f in [log_path, *log_path.parent.glob(log_path.name + ".*")]:
        if f == mark or not f.is_file():
            continue
        try:
            text = f.read_text(encoding="utf-8", errors="replace")
            clean = redact(text)
            if clean != text:
                f.write_text(clean, encoding="utf-8")
        except OSError:
            pass
    try:
        mark.write_text("журнали очищено від токенів\n", encoding="utf-8")
    except OSError:
        pass


def setup_logging(cfg: dict, verbose: bool = False) -> None:
    log_path = Path(cfg["paths"]["log"])
    log_path.parent.mkdir(parents=True, exist_ok=True)
    _scrub_old_logs(log_path)
    root = logging.getLogger()
    root.setLevel(logging.DEBUG)
    for h in list(root.handlers):
        root.removeHandler(h)
    fmt = _RedactingFormatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    fh = RotatingFileHandler(log_path, maxBytes=5_000_000, backupCount=5, encoding="utf-8")
    fh.setFormatter(fmt)
    fh.setLevel(logging.DEBUG if verbose else logging.INFO)   # службові дрібниці (запити панелі тощо) — лише з -v
    root.addHandler(fh)
    if sys.stderr is not None:  # під pythonw консолі немає
        sh = logging.StreamHandler()
        sh.setFormatter(fmt)
        sh.setLevel(logging.DEBUG if verbose else logging.INFO)
        root.addHandler(sh)
    # сторонні бібліотеки на DEBUG друкують заголовки й тіла запитів (з токенами) — лише попередження
    for noisy in ("urllib3", "googleapiclient", "google_auth_httplib2", "google.auth", "google_auth_oauthlib",
                  "requests_oauthlib", "oauthlib", "requests", "httplib2"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


# ---------- час ----------

FAKE_NOW: int | None = None  # лише для тестів


def now_ts() -> int:
    return FAKE_NOW if FAKE_NOW is not None else int(time.time())


def local_dt(cfg: dict, ts: int) -> datetime:
    return datetime.fromtimestamp(ts, cfg["tz"])


WEEKDAYS = ["пн", "вт", "ср", "чт", "пт", "сб", "нд"]


def fmt_when(cfg: dict, ts: int, now: int | None = None) -> str:
    """«сьогодні 13:00 (12.11)» / «завтра 10:00 (13.11)» / «пт 13.11 16:00»."""
    dt = local_dt(cfg, ts)
    today = local_dt(cfg, now or now_ts()).date()
    days = (dt.date() - today).days
    if days == 0:  # дата в дужках — щоб після півночі «сьогодні» не плутало
        return f"сьогодні {dt:%H:%M} ({dt:%d.%m})"
    if days == 1:
        return f"завтра {dt:%H:%M} ({dt:%d.%m})"
    return f"{WEEKDAYS[dt.weekday()]} {dt:%d.%m %H:%M}"


def parse_when(text: str, cfg: dict, now: int | None = None) -> int:
    """«18:30» / «завтра 18:30» / «13.11 18:30» / «13.11.2026 9:05» -> timestamp. ValueError з поясненням."""
    from datetime import date as _date, timedelta as _td
    now = now or now_ts()
    t = (text or "").lower().strip()
    tm = re.search(r"\b(\d{1,2}):(\d{2})\b", t)
    if not tm:
        raise ValueError("Вкажіть час у форматі ГГ:ХХ, напр. «18:30», «завтра 18:30» або «13.11 18:30»")
    hh, mm = int(tm.group(1)), int(tm.group(2))
    if hh > 23 or mm > 59:
        raise ValueError("Такого часу не буває")
    rest = (t[:tm.start()] + " " + t[tm.end():]).strip()
    today = local_dt(cfg, now).date()
    explicit = True
    if "післязавтра" in rest:
        day = today + _td(days=2)
    elif "завтра" in rest:
        day = today + _td(days=1)
    elif "сьогодні" in rest:
        day = today
    else:
        dm = re.search(r"\b(\d{1,2})[./](\d{1,2})(?:[./](\d{2,4}))?\b", rest)
        if dm:
            d, m = int(dm.group(1)), int(dm.group(2))
            y = int(dm.group(3)) if dm.group(3) else today.year
            y = y + 2000 if y < 100 else y
            try:
                day = _date(y, m, d)
            except ValueError as e:
                raise ValueError("Такої дати не існує") from e
            if not dm.group(3) and day < today:
                day = _date(y + 1, m, d)  # «05.01» у грудні — наступного року
        else:
            day, explicit = today, False
    ts = int(datetime(day.year, day.month, day.day, hh, mm, tzinfo=cfg["tz"]).timestamp())
    if ts <= now + 60 and not explicit:
        day = day + _td(days=1)  # «09:00», а вже 10:00 — значить завтра
        ts = int(datetime(day.year, day.month, day.day, hh, mm, tzinfo=cfg["tz"]).timestamp())
    if ts <= now + 60:
        raise ValueError("Цей час уже минув — вкажіть пізніший")
    return ts


def fmt_slot(cfg: dict, ts: int, now: int | None = None) -> str:
    dt = local_dt(cfg, ts)
    today = local_dt(cfg, now or now_ts()).date()
    return dt.strftime("%H:%M") if dt.date() == today else dt.strftime("%d.%m %H:%M")
