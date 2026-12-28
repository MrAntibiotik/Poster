"""Читання метаданих шортса (json від generate_meta.py) і робота з файлами."""
from __future__ import annotations

import json
import os
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path

HASHTAG_RE = re.compile(r"#[\w\d_]+", re.UNICODE)


@dataclass
class PostMeta:
    yt_title: str
    yt_description: str = ""
    yt_tags: list[str] = field(default_factory=list)
    hashtags: list[str] = field(default_factory=list)
    tiktok_text: str = ""
    instagram_text: str = ""
    facebook_text: str = ""
    game: str = ""
    auto: bool = False  # тексти створено автоматично з імені файлу
    ai: bool = False    # тексти написало ШІ
    kind: str = "short"  # short — шортс; highlight — довге горизонтальне відео (YouTube, не Shorts)
    thumbnail: str = ""  # прев'ю (картинка) для YouTube — для хайлайтів
    tank: str = ""       # назва танка (з «….battle.json» від Різака) — для хештега #Victorious


def read_json(path: str | Path) -> dict:
    with open(path, encoding="utf-8-sig") as f:
        data = json.load(f)
    return data if isinstance(data, dict) else {}


def write_json(path: str | Path, data: dict) -> None:
    tmp = Path(str(path) + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def _pick(d, *keys) -> str:
    if isinstance(d, str):
        return d.strip()
    if not isinstance(d, dict):
        return ""
    for k in keys:
        v = d.get(k)
        if isinstance(v, str) and v.strip():
            return v.strip()
        if isinstance(v, list) and v and all(isinstance(x, str) for x in v):
            return " ".join(v).strip()
    return ""


def _as_list(v) -> list[str]:
    if isinstance(v, str):
        v = re.split(r"[,\n]", v) if "," in v or "\n" in v else v.split()
    if not isinstance(v, list):
        return []
    return [str(x).strip() for x in v if str(x).strip()]


def _hashtags(v) -> list[str]:
    out = []
    for t in _as_list(v):
        t = t.strip()
        if not t:
            continue
        t = "#" + t.lstrip("#").replace(" ", "")
        if t not in out:
            out.append(t)
    return out


def _with_hashtags(text: str, tags: list[str]) -> str:
    """Додає хештеги в кінець тексту, якщо в тексті їх ще немає."""
    if not tags or HASHTAG_RE.search(text or ""):
        return text
    return (text + "\n\n" + " ".join(tags)).strip()


def json_status(data: dict) -> str:
    st = data.get("status")
    if isinstance(st, dict):
        st = st.get("state") or st.get("status")
    return str(st or "")


def load_meta(json_path: str | Path, title_override: str | None = None) -> PostMeta:
    """Гнучко читає формат generate_meta.py.

    Очікувано: {"youtube": {"title", "description", "tags", "hashtags"},
                "tiktok": {"caption"} | "текст", "instagram": {"caption"} | "текст",
                "facebook": (необов'язково, інакше береться instagram)}
    """
    data = read_json(json_path)
    yt = data.get("youtube") or data.get("yt") or {}
    tt = data.get("tiktok") or data.get("tt") or {}
    ig = data.get("instagram") or data.get("ig") or data.get("reels") or {}
    fb = data.get("facebook") or data.get("fb") or {}

    title = _pick(yt, "title", "name") or _pick(data, "title") or Path(json_path).stem
    desc = _pick(yt, "description", "desc", "text")
    tags = _as_list(yt.get("tags") if isinstance(yt, dict) else None) or _as_list(data.get("tags"))
    hashtags = _hashtags((yt.get("hashtags") if isinstance(yt, dict) else None) or data.get("hashtags"))
    if not hashtags:
        hashtags = _hashtags(HASHTAG_RE.findall(f"{title} {desc}"))

    tt_text = _pick(tt, "caption", "text", "description", "title")
    tt_tags = _hashtags(tt.get("hashtags")) if isinstance(tt, dict) else []
    ig_text = _pick(ig, "caption", "text", "description")
    ig_tags = _hashtags(ig.get("hashtags")) if isinstance(ig, dict) else []
    fb_text = _pick(fb, "caption", "text", "description")
    fb_tags = _hashtags(fb.get("hashtags")) if isinstance(fb, dict) else []

    tt_text = _with_hashtags(tt_text or title, tt_tags or hashtags)
    ig_text = _with_hashtags(ig_text or title, ig_tags or hashtags)
    fb_text = _with_hashtags(fb_text, fb_tags or ig_tags or hashtags) if fb_text else ig_text

    if title_override and title_override.strip() != title:
        # назва, змінена вручну, — у підписах усіх платформ, а не лише на YouTube
        new = title_override.strip()

        def retitle(text: str) -> str:
            if title and title in text:
                return text.replace(title, new, 1)
            tags = " ".join(HASHTAG_RE.findall(text or ""))
            return f"{new}\n\n{tags}".strip()
        tt_text, ig_text, fb_text = retitle(tt_text), retitle(ig_text), retitle(fb_text)

    return subscriber_credit(json_path, data, tank_hashtags(PostMeta(
        yt_title=(title_override or title).strip(),
        yt_description=desc,
        yt_tags=tags,
        hashtags=hashtags,
        tiktok_text=tt_text,
        instagram_text=ig_text,
        facebook_text=fb_text,
        game=str(data.get("game") or Path(json_path).parent.name),
        auto=bool(data.get("auto_generated")) and not data.get("ai_generated"),
        ai=bool(data.get("ai_generated")),
        kind="highlight" if str(data.get("kind") or "") == "highlight" else "short",
        tank=battle_tank(json_path) or _json_tank(data) or title_tank(title_override or title),
    )))


def _json_tank(data: dict) -> str:
    """Танк із json: «battle.tank» (Різак, шортс зі стріму) або «replay.vehicle» (шортс з реплею)."""
    for key, field_ in (("battle", "tank"), ("replay", "vehicle")):
        d = data.get(key)
        if isinstance(d, dict) and str(d.get(field_) or "").strip():
            return re.sub(r"\s+", " ", str(d[field_])).strip()[:40]
    return ""


# Рішення користувача (23.12): #shorts не ставити ніколи — ні в назві, ні в описі, ні в підписах.
BANNED_TAGS = {"#shorts", "#short"}
TANK_TITLE_RE = re.compile(r"^\s*(.+?)\s+[—–-]\s+[\d\s\u00a0\u202f.,]+\s*(?:шкоди|засвіту)\b", re.IGNORECASE)


def title_tank(title: str) -> str:
    """Запасний варіант: танк з назви «Executor — 9 257 шкоди» → «Executor»; інша назва → ''."""
    m = TANK_TITLE_RE.match(title or "")
    return m.group(1).strip()[:40] if m and not m.group(1).strip().isdigit() else ""


def subscriber_credit(json_path, data: dict, meta: PostMeta) -> PostMeta:
    """Рішення користувача (28.12): шортс з реплею підписника (сайт; Різак кладе «replay_sub_….json») — в описі
    «Бій від підписника: <нік>» (YouTube — перший рядок опису; Instagram / Facebook — після назви)."""
    if not Path(str(json_path)).name.lower().startswith("replay_sub_"):
        return meta
    rp = data.get("replay") if isinstance(data.get("replay"), dict) else {}
    nick = re.sub(r"\s+", " ", str(rp.get("player") or "")).strip()[:40]
    line = f"🎮 Бій від підписника: {nick}" if nick else "🎮 Бій від підписника"
    if "бій від підписника" in (meta.yt_description or "").lower():
        return meta
    meta.yt_description = f"{line}\n{meta.yt_description}".strip()

    def cap(text: str) -> str:
        if not text or "бій від підписника" in text.lower():
            return text
        head, sep, rest = text.partition("\n")
        return f"{head}\n{line}{sep}{rest}" if sep else f"{head}\n{line}"
    meta.instagram_text, meta.facebook_text = cap(meta.instagram_text), cap(meta.facebook_text)
    return meta


def tank_hashtags(meta: PostMeta) -> PostMeta:
    """Прибрати #shorts звідусіль (хештег танка додає apply_always_hashtags за meta.tank)."""
    def drop(text: str) -> str:
        if not text:
            return text
        out = re.sub(r"(?i)(?<![\w#])#shorts?\b", "", text)
        return re.sub(r"[ \t]{2,}", " ", out).replace(" \n", "\n").strip()
    meta.hashtags = [t for t in meta.hashtags if t.lower() not in BANNED_TAGS]
    meta.yt_tags = [t for t in meta.yt_tags if t.lower().lstrip("#") not in ("shorts", "short")]
    meta.yt_title = drop(meta.yt_title)
    meta.yt_description = drop(meta.yt_description)
    meta.tiktok_text, meta.instagram_text, meta.facebook_text = (
        drop(meta.tiktok_text), drop(meta.instagram_text), drop(meta.facebook_text))
    return meta


def tank_hashtag(tank: str) -> str:
    """«E 50 M» → «#E50M», «ІС-4» → «#ІС4», «Pz.Kpfw. VII» → «#PzKpfwVII» (лише літери, цифри, _)."""
    t = re.sub(r"[^\w]", "", str(tank or ""), flags=re.UNICODE)
    return f"#{t}" if t and not t.isdigit() else ""


GENERIC_NAME = re.compile(r"(?i)^(vid|video|clip|short|shorts|replay|obs|img|mov|record|recording|запис|відео)?[\s\d]*$")


# імена від автонарізки шортсів: «rec_battle_01_dmg_3837», «battle_02_assist_2650_dmg_900»
AUTOCUT_NAME = re.compile(r"(?i)^(?:.*\s)?battle \d+(?: (?:dmg|assist) \d+)*$")


def title_from_filename(stem: str, game: str = "", default_title: str = "") -> str:
    """«бій_на_прохорівці» -> «Бій на прохорівці»; безлике «2026-11-10 21-33-05» -> «WoT — епічний момент 🔥».
    default_title — своя назва для безликих файлів ({game} — назва гри), напр. «{game} — insane moment 🔥»."""
    name = re.sub(r"[_\-.]+", " ", stem)
    name = re.sub(r"\s+", " ", name).strip()
    letters = sum(ch.isalpha() for ch in name)
    if letters < 3 or GENERIC_NAME.match(name) or AUTOCUT_NAME.match(name):
        if default_title.strip():
            return default_title.replace("{game}", game or "").strip(" —-")
        return f"{game} — епічний момент 🔥" if game else "Епічний ігровий момент 🔥"
    return (name[:1].upper() + name[1:])[:100]


# шкода й засвіт з імені файлу від програми нарізки: «rec_battle_01_dmg_3837_assist_1200»
STAT_RE = re.compile(r"(?i)(?:^|[_\s])(dmg|assist)[_\s](\d{2,6})(?=$|[_\s.])")


def battle_stat(stem: str) -> tuple[str, int] | None:
    """Більша з величин «шкода» / «засвіт» з імені файлу: ('dmg', 3837) або None."""
    found = [(m.group(1).lower(), int(m.group(2))) for m in STAT_RE.finditer(stem or "")]
    found = [f for f in found if f[1] > 0]
    return max(found, key=lambda f: f[1]) if found else None


def stat_text(stat: tuple[str, int], lang: str = "uk") -> str:
    """('dmg', 3837) → «3 837 шкоди» / «3,837 damage»."""
    kind, value = stat
    if lang == "en":
        return f"{value:,} " + ("damage" if kind == "dmg" else "spotting damage")
    return f"{value:,}".replace(",", " ") + (" шкоди" if kind == "dmg" else " засвіту")


def title_lang(cfg: dict) -> str:
    return "en" if str((cfg.get("ai") or {}).get("language") or "uk").lower().startswith("en") else "uk"


def ensure_stat(title: str, stat: tuple[str, int] | None, lang: str = "uk") -> str:
    """Назва обов'язково з кількістю шкоди/засвіту: якщо числа в назві немає — «3 837 шкоди — назва»."""
    if not stat:
        return title
    plain = re.sub(r"[\s,.\u00a0\u202f']", "", title or "")
    if str(stat[1]) in plain:
        return title
    head = stat_text(stat, lang)
    return f"{head} — {title}"[:100] if (title or "").strip() else head


def battle_tank(mp4) -> str:
    """Назва танка з «<відео>.battle.json», який Різак кладе поруч із шортсом ({"tank": "Victorious", ...}); інакше ""."""
    try:
        data = read_json(Path(mp4).with_suffix(".battle.json"))
    except (OSError, ValueError):
        return ""
    tank = re.sub(r"\s+", " ", str((data or {}).get("tank") or "")).strip()
    return tank[:40]


def battle_head(stat: tuple[str, int], tank: str, lang: str = "uk") -> str:
    """«Victorious — 6 133 шкоди»: танк і що зроблено (без танка — лише число)."""
    return f"{tank} — {stat_text(stat, lang)}" if tank else stat_text(stat, lang)


def ensure_battle(title: str, stat: tuple[str, int] | None, tank: str, lang: str = "uk") -> str:
    """Назва обов'язково з числом і (якщо відомо) танком: «Victorious — 6 133 шкоди — …»."""
    title = ensure_stat(title, stat, lang)
    if tank and stat and tank.casefold() not in (title or "").casefold():
        title = f"{tank} — {title}"
    return title[:100]


def game_hashtags(cfg: dict, game: str) -> list[str]:
    table = (cfg.get("auto_meta") or {}).get("hashtags") or {}
    for key, tags in table.items():
        if key != "*" and game and key.casefold() == game.casefold():
            return _hashtags(tags)
    return _hashtags(table.get("*") or [])


def auto_meta_json(mp4: Path, game: str, cfg: dict) -> dict:
    """json для відео, у якого його немає (замість generate_meta.py)."""
    title = title_from_filename(mp4.stem, game, str((cfg.get("auto_meta") or {}).get("default_title") or ""))
    stat, tank = battle_stat(mp4.stem), battle_tank(mp4)
    if stat and not cfg.get("channel"):   # основний канал (рішення 21.12): лише танк і що зроблено, без «епічний момент»
        title = battle_head(stat, tank, title_lang(cfg))                  # «Victorious — 6 133 шкоди» / «6 133 шкоди»
    else:
        title = ensure_battle(title, stat, tank, title_lang(cfg))         # інші канали — як раніше (+ танк)
    tags = game_hashtags(cfg, game)
    line = " ".join(tags)
    return {
        "status": cfg.get("ready_status", "ready_to_post"),
        "auto_generated": True,
        "game": game,
        "youtube": {"title": title, "description": title, "tags": [t.lstrip("#") for t in tags], "hashtags": tags},
        "tiktok": {"caption": f"{title} {line}".strip()},
        "instagram": {"caption": f"{title}\n\n{line}".strip()},
    }


def highlight_meta_json(mp4: Path, cfg: dict) -> dict:
    """json для хайлайту без json (зазвичай його кладе shorts-autocut). Без #shorts і без ШІ."""
    name = re.sub(r"\s*·\s*хайлайт$", "", mp4.stem)
    title = title_from_filename(name, "WoT", "World of Tanks — бій повністю 🔥")
    stat = battle_stat(name)
    if stat and not cfg.get("channel"):     # як у шортсів (рішення 21.12): «Victorious — 7 412 шкоди»
        title = battle_head(stat, battle_tank(mp4), title_lang(cfg))
    title = ensure_stat(title, stat, title_lang(cfg))
    tags = ["#wot", "#worldoftanks", "#танки"]
    return {
        "status": cfg.get("ready_status", "ready_to_post"),
        "kind": "highlight",
        "game": "WoT",
        "youtube": {"title": title, "description": title, "tags": [t.lstrip("#") for t in tags], "hashtags": tags},
    }


def _strip_tags(text: str, tags: list[str]) -> str:
    low = {t.lower() for t in tags}
    words = [w for w in re.split(r"(\s+)", text or "") if w.strip().lower() not in low]
    return re.sub(r"\s+", " ", "".join(words)).strip()


TRAILING_TAGS = re.compile(r"(#[\w\d_]+(?:\s+#[\w\d_]+)*)\s*$", re.UNICODE)


def _add_footer(text: str, footer: str) -> str:
    """Підпис каналу перед хештегами в кінці тексту (або просто в кінець). Без дублів."""
    text = (text or "").strip()
    if not footer or footer in text:
        return text
    m = TRAILING_TAGS.search(text)
    if m and m.start() > 0:
        return f"{text[:m.start()].rstrip()}\n\n{footer}\n\n{m.group(1)}".strip()
    if m:  # текст — самі хештеги
        return f"{footer}\n\n{m.group(1)}"
    return f"{text}\n\n{footer}".strip()


def apply_footer(meta: PostMeta, cfg: dict) -> PostMeta:
    """Постійний підпис каналу (config «footer»): в опис YouTube і в підписи TikTok / Instagram / Facebook."""
    conf = cfg.get("footer") or {}
    footer = str(conf.get("text") or "").strip()
    if not footer:
        return meta
    if conf.get("in_description", True):
        meta.yt_description = _add_footer(meta.yt_description, footer)
    if conf.get("in_captions", True):
        meta.tiktok_text = _add_footer(meta.tiktok_text, footer)
        meta.instagram_text = _add_footer(meta.instagram_text, footer)
        meta.facebook_text = _add_footer(meta.facebook_text, footer)
    return meta


def _uniq(tags: list[str]) -> list[str]:
    out, seen = [], set()
    for t in tags:
        if t and t.lower() not in seen:
            seen.add(t.lower())
            out.append(t)
    return out


def required_tags(meta: PostMeta, cfg: dict) -> list[str]:
    """Обов'язковий набір у назві шортса (рішення користувача 23.12): танк (#Victorious), #mr_antibiotik, #wotua, #wot."""
    conf = cfg.get("always_hashtags") or {}
    tank = tank_hashtag(meta.tank) if conf.get("tank", True) else ""
    first = _hashtags(conf.get("first") or [])
    if [t.lower() for t in first] == ["#mrantibiotik", "#mr_antibiotik"]:   # старе типове значення (версія 215)
        first = ["#mr_antibiotik", "#wotua", "#wot"]
    return _uniq([tank] + first)


def fit_title(base: str, required: list[str], optional: list[str], limit: int = 100,
              keep: int = 30) -> tuple[str, list[str]]:
    """Назва ≤ limit символів. Обов'язкові хештеги — завжди; решта — теж, якщо від тексту лишається хоча б
    keep символів (інакше вони йдуть в опис). Задовгий текст скорочується «…», хештеги — ні.
    Повертає (назва, хештеги, що не влізли)."""
    base = re.sub(r"\s+", " ", base or "").strip()
    tags = list(required)
    left = []
    for t in optional:
        room = limit - len(" ".join(tags + [t])) - 1
        if room >= min(len(base), keep):
            tags.append(t)
        else:
            left.append(t)
    room = limit - len(" ".join(tags)) - (1 if tags else 0)
    if len(base) > room:
        base = base[:max(0, room - 1)].rstrip(" —-·,") + "…"
    return f"{base} {' '.join(tags)}".strip()[:limit], left


def apply_always_hashtags(meta: PostMeta, cfg: dict) -> PostMeta:
    """Додає обов'язкові хештеги в кінець назви й підписів (без дублів; назва YouTube ≤ 100 символів).
    Спершу — постійний підпис каналу (footer), якщо він заданий. Рішення користувача 22.12: у назві шортса
    завжди є хештег танка без пробілів (#Victorious) і #mrantibiotik #mr_antibiotik; інші — скільки влізе,
    решта — в описі YouTube."""
    meta = apply_footer(meta, cfg)
    conf = cfg.get("always_hashtags") or {}
    req = required_tags(meta, cfg)
    tags = _uniq(req + _hashtags(conf.get("tags") or []))
    tank = tank_hashtag(meta.tank) if conf.get("tank", True) else ""
    tt_tags = _hashtags(((cfg.get("platforms") or {}).get("tiktok") or {}).get("hashtags") or [])
    if tt_tags:   # TikTok: назва + лише ваші хештеги для TikTok (+ танк)
        base = re.sub(r"\s+", " ", HASHTAG_RE.sub("", meta.tiktok_text or "")).strip()
        meta.tiktok_text = f"{base} {' '.join(_uniq([tank] + tt_tags))}".strip()
    if not tags:
        return meta
    if conf.get("in_title", True):
        base = _strip_tags(meta.yt_title, tags)
        optional = [t for t in tags if t not in req]
        meta.yt_title, left = fit_title(base, req, optional)
        in_title = {t.lower() for t in HASHTAG_RE.findall(meta.yt_title)}
        # окремі хештеги (опис YouTube) — без тих, що вже стоять у назві; ті, що не влізли в назву, — сюди
        meta.hashtags = _uniq([t for t in left + list(meta.hashtags) if t.lower() not in in_title])
    if conf.get("in_captions", True):
        def add(text: str) -> str:
            present = {t.lower() for t in HASHTAG_RE.findall(text or "")}
            missing = [t for t in tags if t.lower() not in present]
            return f"{text} {' '.join(missing)}".strip() if missing else text
        if not tt_tags:
            meta.tiktok_text = add(meta.tiktok_text)
        meta.instagram_text = add(meta.instagram_text)
        meta.facebook_text = add(meta.facebook_text)
    return meta


def highlight_description(meta: PostMeta, cfg: dict, raw_description: str) -> str:
    """Опис хайлайта: [рядок про бій] + опис каналу (highlights.description) + усі хештеги.
    Порожній highlights.description — як було (опис від shorts-autocut), але хештеги все одно всі."""
    hl = cfg.get("highlights") or {}
    channel = str(hl.get("description") or "").strip()
    tags = []
    for t in required_tags(meta, cfg) + list(_hashtags((cfg.get("always_hashtags") or {}).get("tags") or [])) \
            + list(meta.hashtags) \
            + HASHTAG_RE.findall(raw_description or ""):
        if t.lower() != "#shorts" and t.lower() not in {x.lower() for x in tags}:
            tags.append(t)
    tags = tags[:15]   # більше 15 хештегів YouTube ігнорує всі
    if channel:
        parts = []
        if hl.get("battle_line", True):
            first = re.sub(r"\s*#[\w\d_]+", "", (raw_description or "").strip().split("\n\n")[0]).strip()
            if first:
                parts.append(first)
        parts.append(re.sub(r"\s*#[\w\d_]+\s*$", "", channel).strip())
    else:
        parts = [re.sub(r"(?:\s*#[\w\d_]+)+\s*$", "", meta.yt_description or "").strip()]
    present = {x.lower() for x in HASHTAG_RE.findall("\n".join(parts))}
    line = " ".join(t for t in tags if t.lower() not in present)
    return "\n\n".join(p for p in parts + [line] if p).strip()[:5000]


def parse_hashtags(text: str) -> list[str]:
    """«wot, #танки shorts» -> ['#wot', '#танки', '#shorts']; «-» -> []."""
    text = (text or "").strip()
    if text in ("-", "—", "0", "без", "нема", "ні"):
        return []
    words = [w.strip().lstrip("#") for w in re.split(r"[\s,;]+", text)]
    return _hashtags([re.sub(r"[^\w]", "", w, flags=re.UNICODE) for w in words if w])


def apply_manual(json_path: str | Path, title: str, hashtags: list[str]) -> None:
    """Назва й хештеги, введені в Telegram, — для всіх платформ (записуються в json)."""
    data = read_json(json_path)
    meta = load_meta(json_path)
    line = " ".join(hashtags)

    def strip_tags(text: str) -> str:
        return re.sub(r"\s*#[\w\d_]+", "", text or "").strip()

    desc = strip_tags(meta.yt_description)
    yt = data.get("youtube") if isinstance(data.get("youtube"), dict) else {}
    yt.update({"title": title, "description": desc, "hashtags": hashtags,
               "tags": [t.lstrip("#") for t in hashtags]})
    data["youtube"] = yt
    data["tiktok"] = {"caption": f"{title} {line}".strip()}
    data["instagram"] = {"caption": f"{title}\n\n{line}".strip()}
    data.pop("facebook", None)
    data["manual_texts"] = True
    write_json(json_path, data)


def move_pair(mp4: str, json_path: str, dest_dir: Path) -> tuple[str, str]:
    """Переносить mp4 + json у dest_dir, уникаючи конфліктів імен."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    src_mp4, src_json = Path(mp4), Path(json_path)
    stem = src_mp4.stem
    n = 1
    while (dest_dir / f"{stem}.mp4").exists() or (dest_dir / f"{stem}.json").exists():
        n += 1
        stem = f"{src_mp4.stem}_{n}"
    new_mp4, new_json = dest_dir / f"{stem}.mp4", dest_dir / f"{stem}.json"
    if src_mp4.exists():
        shutil.move(str(src_mp4), str(new_mp4))
    if src_json.exists():
        shutil.move(str(src_json), str(new_json))
    return str(new_mp4), str(new_json)


def item_label(item: dict, limit: int = 40) -> str:
    """Зрозуміла назва відео для списків (черга): назва з json («PTZ 78 — 10 096 шкоди»), а не ім'я файлу.
    Немає назви або json не читається — ім'я файлу."""
    try:
        t = load_meta(item["json"], item.get("title_override")).yt_title
    except Exception:  # noqa: BLE001
        t = ""
    t = " ".join((t or "").replace("🔥", " ").split()) or Path(item["mp4"]).stem
    return t if len(t) <= limit else t[:limit - 1].rstrip() + "…"
