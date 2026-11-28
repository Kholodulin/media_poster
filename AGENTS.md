# clip-poster — заметки для код-помощника (Claude Code, Cursor, Codex …)

Пользователь — нарезчик роликов, не программист. Помогай установить, войти в аккаунты и чинить выкладку.
Полная инструкция для человека — README.md. Отвечай по-русски, команды давай целиком.

## Что это
Очередь роликов → выкладка по слотам в TikTok, YouTube Shorts, Instagram Reels со своих аккаунтов.
Без ИИ и серверов: всё на компьютере пользователя. Python ≥ 3.11, запуск через `uv run clip-poster …` из этой папки.

## Устройство
- `clipposter/__init__.py` — настройки (`Cfg`: `settings.toml` в корне, данные в `data/`; другая папка — env `CLIP_POSTER_HOME`),
  слоты (`next_slot`, `assign_slots`), очередь `data/queue.json` под блокировкой (fcntl / msvcrt на Windows),
  `add` (видео копируется в `data/videos/<id>/video.mp4` + `publish.json`), `tick` — один проход, `purge` — удаляет копию вышедшего.
- `cli.py` — argparse-команды; `schedule` — автозапуск tick каждые 5 мин (Mac launchd + caffeinate, Windows schtasks).
- `youtube.py` — YouTube Data API v3 на requests: OAuth Desktop app, resumable upload с `publishAt`, проверка public.
- `tiktok.py` — Playwright к **настоящему Chrome** по CDP (порт `[tiktok] port`, профиль `data/tiktok_profile`), форма TikTok Studio.
  Селекторы и тексты — под **русский интерфейс** TikTok («Загружено», «Запланировать», месяцы календаря, «Проблем не обнаружено»).
  Сломалось после обновления TikTok — чинить селекторы здесь; `clip-poster tiktok-dry <id>` заполняет форму без нажатия.
  `TikTokStop` (капча/разлогин) — выкладка TikTok стоит до человека; `TikTokUnconfirmed` — не повторять (дубль).
- `instagram.py` — Graph API (вход через Facebook, токен страницы), видео отдаётся Instagram по ссылке из `r2.py` (Cloudflare R2, SigV4).
- Секреты — `data/secrets/*.json`. Не выводить их содержимое в чат, не коммитить `data/`.

## Статусы поста
pending → (загружен) scheduled → done; private — YouTube оставил приватным; failed — 3 ошибки подряд (`retry <id>`); removed.

## Частые проблемы
- Доступ к площадкам из РФ (блокировки) — **проблема пользователя**: VPN или `proxy` в settings.toml
  (requests берёт его из HTTPS_PROXY, Chrome — `--proxy-server`). Код под конкретный VPN не писать.
- YouTube видео остаётся private — проект Google Cloud без аудита; публиковать вручную в Studio.
- Квота YouTube API ~6 загрузок/сутки на проект.
- Windows **не тестировался** автором: вероятные места поломок — путь к Chrome (`[tiktok] chrome`), `schedule` (schtasks),
  кодировка консоли (`chcp 65001`), `ControlOrMeta+A` в поле описания TikTok.
- Минуты слотов кратны 5 (ограничение TikTok Studio).

## Проверка
`uv run clip-poster check`, `uv run clip-poster tick --dry`, `uv run clip-poster list --all`, журнал `data/tick.log`.
