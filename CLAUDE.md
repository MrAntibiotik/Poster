# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

# Poster — автопублікація шортсів (YouTube, Instagram, Facebook, TikTok) з Telegram-ботом і веб-панеллю

## Команди

- Перевірка перед пушем: `python -m pyflakes app tests` і `python -m unittest discover -s tests -q` (усі ~330 тестів, ~1,5 хв).
- Один тест: `python -m unittest tests.test_tiktok_backfill.BackfillTest.test_rate_limit_pauses` (модуль / клас / метод).
- Запуск: `python poster.py [--config channels/main/config.json] run` (також `check`, `queue`, `auth youtube|tiktok|meta`,
  `test-slot N`, `mode test|live`, `tg-test`, `panel`); панель — `python panel.py`. На Windows користувача — `menu.bat` / `.bat`-файли.
- Реліз: див. «Інше» нижче (`VERSION` у кореневому `config.py`, `CHANGELOG.md`, `python tools/make_releases.py`).
  Інші сесії теж пушать у `main` — перед пушем `git pull --rebase`; конфлікт у `VERSION`/`CHANGELOG`/`releases.json` —
  взяти їхні, дати своїй версії наступний номер і перегенерувати `releases.json`.

## Архітектура (загальна картина)

- `poster.py` → `app/cli.py` → `app.engine.runtime.App`: один процес на канал. `App` має `cfg`, `db`
  (`app/core/db.py`, SQLite `data/poster.sqlite3`: `items` з `results` JSON по платформах, `slots`, `events`, `history`, kv
  через `db.get/set`), `platforms` (`app/platforms/*`, спільна база `base.py`: `Platform`, `PublishError`, `RateLimited`,
  `TokenExpired`, `StillProcessing`, `ContainerFailed`), `publisher`, `scheduler`, `bot`.
- `app/engine/scheduler/` — міксини одного `Scheduler`; `base.tick(now)` раз на хвилину: скан папки `ready/` (`scan.py`),
  слоти й черга (`slots.py`, `projection()` дає час кожному відео; шортси і хайлайти — окремі «лінії» `lane`),
  сповіщення/підтвердження/публікація за слотом (`publishing.py`), періодичне (звіти, перевірка доступів — `periodic.py`),
  сон ПК і стрім (`power.py`), автооновлення (`updates.py`). Звідти ж — фонове `publisher.finish_instagram` і `tiktok_backfill`.
- `app/engine/publisher.py` — строго один шортс за раз (`start` → черга `waiting` → `run`): по кожній платформі з
  `targets(item)`, пропускаючи вже `DONE`; результат кожної — `results[platform]` зі `status`
  (`ok`/`error`/`manual`/`skipped`/`processing`/`ig_wait`/`ig_next`/`redo`). Кожна спроба → `history.record`.
- Метадані: `app/core/meta.py` (`load_meta` з `*.json` поруч із mp4, `apply_always_hashtags`, підписи для кожної платформи),
  відео/копії — `app/core/media.py` (ffmpeg/ffprobe), назви від ШІ — `app/core/ai.py`.
- Telegram: `app/telegram/bot/` — клас `Bot` збирається з міксинів (`__init__.py`); кнопки нижньої клавіатури — `BTN` у
  `common.py` (зміна клавіатури → підняти `KBD_VERSION`), рядки клавіатури — `base.reply_keyboard`, команди —
  `commands.py`, inline-кнопки — `callbacks.py` (`action:id`). Нова кнопка = BTN + COMMANDS + рядок у `reply_keyboard`
  + гілка в `commands.py`/`callbacks.py` (лише admin).
- Веб-панель: `app/web/panel/` (`server.py` маршрути `/api/...`, `common.FIELDS` — які ключі конфігу редагуються і їх тип,
  `state.py` — що віддається сторінці) + `app/web/static/index.html`/`panel.js`. Новий ключ конфігу — типове значення в
  `DEFAULTS` (`app/core/config.py`) + `FIELDS` + поле в `index.html`.
- Канали: `channels/main`, `channels/en` (`app/core/layout.py`, `app/channels/`) — свої конфіг, токени, база; код спільний.
- Оновлення в користувача: `app/system/updater.py` тягне `main` з GitHub; відкат — за `releases.json`.
- Тести: `tests/test_flow.FlowBase` — справжні `App` + `Bot` з фейковим Telegram (`FakeTG`), `publisher.sync = True`,
  час через `config.FAKE_NOW`, `make_short()`; платформи підміняються фейками (`app.platforms = {...}`).
  HTTP-моки платформ — `tests/test_platforms.py`.

## Правила проєкту

## ❗ Головне: мінімум запитів до Instagram і Facebook (Meta Graph API)

Зайві запити до Meta шкодять публікаціям: після них Instagram/Facebook починають відмовляти
(ліміти, «ProcessingFailedError», зависання контейнерів). Тому **кожен запит до Meta має бути виправданий**.

- Перш ніж додати будь-який запит до Graph API / rupload — перевірити, чи не можна взяти дані з бази
  (`post_stats`, `account_stats`, kv) або зробити це рідше. Нові періодичні перевірки — лише з кешем і великим інтервалом.
- **Статистики з Instagram/Facebook немає взагалі** (видалено з коду: `_MetaBase.get_stats/get_views/account_stats`
  повертають порожнє без запитів). Аналітика — лише YouTube. Не повертати без прямого прохання користувача.
- **Публікація Instagram — одна логіка для всіх шляхів** (`Publisher._publish_instagram`, `Instagram.publish` /
  `upload_only` / `wait_inline` / `finish_container`, фон — `Publisher.finish_instagram` → `_ig_check`).
  Статуси (`container_state`): FINISHED → media_publish; ERROR / EXPIRED → наступний спосіб (`Instagram.methods_for`:
  оригінал, якщо сумісний → копія під вимоги Reels → легка 30 к/с; 720p не використовувати); PUBLISHED → знайти
  опублікований, не публікувати вдруге; помилка media_publish → повтор того самого контейнера (до 3 разів).
  **Рішення користувача: обробку контейнера чекаємо не довше 10 хв** (`max_wait_min`; перевірки 10/20/40/80 с).
  Не готово (IN_PROGRESS / PENDING / невідомий) → контейнер
  покидаємо (його ніхто не публікує → дубля немає), нове завантаження того самого відео через 30 хв, ще одне через
  60 хв (`RETRY_PAUSES`, `_ig_retry`), далі — повне відео в Telegram. Довгого фонового очікування годинами НЕМАЄ —
  користувач прямо відкинув його. Підстава — історія: завислі контейнери не оживали, а нове завантаження пізніше
  проходило (#54, #55, #63; 21.11 #82 — опубліковано з повторного завантаження). Призначене нове завантаження не
  запускати раніше часу (`not_before`), навіть «🔁». Відповідь rupload «400» і GET «offset 0» — НЕ ознака, що файл не
  дійшов (#82: «400, 0 байтів», а за 0,7 с FINISHED) — байти не питаємо, вирішує лише статус контейнера.
  Дані 19–21.11: Meta обриває ОДИН запит rupload приблизно на 40-й секунді («400» завжди на 40,6–41,9 с); що встигло
  за <40 с — HTTP 200 і FINISHED за 1–2 с (3 з 3). Перемикач `platforms.instagram.chunked_upload` (панель, типово вимкнено):
  частинами по 8 МБ (`Instagram.chunk_mb` / `upload_mode`) — ті самі байти, ті самі запити Graph API, лише короткі запити
  rupload. Користувач НЕ хоче менших копій (гірша якість) — копію не зменшувати.
  ID контейнера пишеться в базу одразу після створення (`on_container`) — перезапуск не завантажує відео вдруге.
  «Тихий» (`silent_wait`): одна перевірка через `wait_min` (20 хв), далі так само.
- Тривалість: офіційні межі Reels API 3 с – 15 хв (`media.ig_duration_problem`) — поза ними контейнер не створюється.
  **Рішення користувача: шортси до 60 с — копія для Instagram обрізається до 59,5 с** (`platforms.instagram.max_seconds`,
  `media.ig_max_seconds`; 0 — не обрізати). Оригінал не змінюється; довший за межу — лише копією. Межу «понад 55 с —
  лише вручну» прибрано. `IG_COPY_VERSION` змінювати, коли змінюється спосіб копіювання. `IG_TARGET_MB` (45) — внутрішнє
  налаштування Poster, не вимога Meta.
- Відмова без контейнера (тривалість, файл, створення контейнера) або після всіх способів — повне відео користувачу
  в Telegram (`_ig_to_phone`, `platforms.instagram.fallback_manual`), а не ❌.
- В Instagram — одне завантаження за раз (`ig_wait`, щонайбільше ~10 хв); поки відео чекає нового завантаження,
  НАСТУПНІ відео публікуються автоматично як завжди — НЕ вручну (користувач прямо відкинув ідею «поки висить одне —
  решта вручну»).
- «📸 Не в Instagram» (`/instagram`, `IgManualMixin.ig_pending_items` / `ig_retry`): статуси `manual` (не відмічено ✅) і
  `error` → `ig_wait`, далі `finish_instagram` по одному. `ig_next` блокує Instagram лише поки відео справді вантажиться
  (`is_active`) — інакше два `ig_next` чекали одне одного вічно (виправлено в 179).
- Після перезапуску/оновлення перевірка доступів не повторюється, якщо була < 12 год тому.
- Щоденний тест Instagram (`maybe_ig_watch`) — не частіше ніж раз на 48 год; `/igcheck …` — лише за запитом користувача
  (кожен тест створює контейнери — нагадувати про це).
- Обмеження Meta (коди 4/17/32/613/80001+) → `RateLimited`: не стукати до кінця вікна (`blocked_until`).

## TikTok

- Досилання вже опублікованих шортсів (`Publisher.tiktok_backfill` / `tiktok_backlog` / `tiktok_next_at`, тік планувальника):
  по одному, лише коли немає звичайних публікацій, пауза `backfill_gap_min` (30), усього TikTok ≤ `daily_max` (12) за 24 год
  (з таблиці `history`); `RateLimited` (rate_limit / spam_risk) → `tt_blocked_until`; без токена — `tt_fill_auth` до нової
  авторизації; 2 невдачі або немає файлу — пропуск (`ttfill:{id}`). Неаудитований застосунок — лише SELF_ONLY (приватно).
- Рішення користувача (27.11): застосунок не перевірений TikTok → публікація ЧЕРНЕТКОЮ у вхідні (`platforms.tiktok.inbox`,
  `TikTok._publish_inbox`, `/v2/post/publish/inbox/video/init/`), користувач сам натискає «Опублікувати»; акаунт публічний.
  Чернетки — ≤ 5 за добу. Direct Post (`inbox: false`) — лише після схвалення застосунку (інакше
  `unaudited_client_can_only_post_to_private_accounts` — постійна помилка, без повторів).

## Розклад

- Рішення користувача (29.11): підтверджене (`approved`) відео, чий час минув, — публікувати ЗАРАЗ, по одному
  (`process_due_slots`, `_publish_overdue_approved`), навіть якщо ПК був вимкнений; не повертати в чергу і не чекати.

## Історія публікацій (для аналізу)

- Кожна спроба кожного відео на кожній платформі пишеться в таблицю `history` (`app/insights/history.py`, `record`):
  результат, тривалість/розмір/к/с/бітрейт файлу, спосіб, HTTP і ПОВНА відповідь завантаження (debug_info),
  status_code/status контейнера, УСІ перевірки статусу з часом (`polls`), x-fb-trace-id / x-fb-debug, звук, етап, де
  зламалось, і категорія проблеми (`containers.category`: файл / завантаження / обробка Meta / media_publish), час, помилка. Вивантаження — `/history`
  у боті (підсумок + CSV) і панель → Журнал. Новий шлях публікації чи новий результат — обов'язково записувати сюди.

- Журнал контейнерів Instagram (`app/insights/containers.py`): на кожен контейнер — блок «Instagram container:» (ID, тривалість,
  розмір, кодек, роздільність, к/с, бітрейт надісланого файлу, Upload completed, Last status_code/status/error_message,
  Processing time, Result) у log.txt і data/ig_containers.jsonl; у боті — /containers. Пишеться в `_save_diag` і `Publisher._hist`.

## Інше

- Користувач спілкується українською; відповіді — українською, просто й по суті.
- Програма на ПК користувача сама оновлюється з `main` — усе, що потрапляє в `main`, за кілька хвилин працює в нього.
  Тому перед пушем: `python -m pyflakes app tests`, `python -m unittest discover -s tests -q`.
- Реліз: підняти `VERSION` у `config.py`, запис зверху в `CHANGELOG.md`, `python tools/make_releases.py`, коміт, пуш у `main`.
- Ніколи не комітити `.env`, `config.json`, `tokens/`, `client_secret.json`, токени. Токени користувач вводить лише в панелі.
- Токени не мають потрапляти в журнал: `setup_logging` ховає їх (`redact`, `SECRET_PATTERNS` у `app/core/config.py`),
  сторонні бібліотеки (oauthlib, requests) — лише WARNING. Новий тип ключа — додати шаблон.
- Дані каналів: `channels/main`, `channels/en` (див. `app/core/layout.py`).
