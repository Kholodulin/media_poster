# clip-poster — выкладка роликов по расписанию

Кладёте готовый ролик в очередь — программа сама выкладывает его в TikTok, YouTube Shorts и Instagram Reels
со **своих** аккаунтов в заданное время. Монтаж, тексты и ИИ — не здесь: ролик и подпись вы делаете сами.

Проверено только на Mac; на Windows должно работать, но **не тестировалось**.
Доступ к площадкам из РФ (VPN, прокси) — решаете сами: в settings.toml есть поле `proxy`.
Есть Claude Code / Cursor? Откройте эту папку и попросите помочь — для них лежит CLAUDE.md.

Работает на вашем компьютере. Аккаунты, ключи и прокси — ваши, никуда не отправляются.

## 1. Установка (один раз)

Нужны **Google Chrome** (для TikTok) и интернет.

Скачать: на https://github.com/Kholodulin/media_poster зелёная кнопка **Code → Download ZIP**, распаковать
(или `git clone https://github.com/Kholodulin/media_poster.git`).

- **Mac** — двойной щелчок по `install-mac.command` (если macOS ругается: правый щелчок → Открыть).
- **Windows** — двойной щелчок по `install-windows.bat`.

Установщик ставит `uv` (менеджер Python) и всё нужное в папку `.venv` рядом. Дальше все команды —
в Терминале (Mac) или PowerShell (Windows) **из этой папки**:

```
uv run clip-poster check
```

## 2. Настройки

После первого запуска появится `settings.toml` — откройте в любом текстовом редакторе:
часовой пояс, площадки (`enabled`), время выхода (`[slots]`), прокси, комментарий под роликами.

## 3. Вход в аккаунты

### TikTok
```
uv run clip-poster auth-tiktok
```
Откроется отдельное окно Chrome (свой профиль, не ваш обычный браузер). Войдите в TikTok и
**переключите язык TikTok на русский** — программа ищет кнопки по русским надписям.
Вход держится, пока TikTok его не сбросит; сбросит — повторите команду.

### YouTube Shorts
1. https://console.cloud.google.com → создать проект → «APIs & Services» → включить **YouTube Data API v3**.
2. «OAuth consent screen»: тип External, добавьте свою почту в Test users.
3. «Credentials» → Create credentials → OAuth client ID → тип **Desktop app** → скачать JSON.
4. Положить его как `data/secrets/youtube_client.json`, затем:
```
uv run clip-poster auth-youtube
```
⚠️ Google: проект без проверки (аудита) может оставлять загруженные видео приватными.
Если ролик застрял в «private» — откройте YouTube Studio и опубликуйте вручную, либо пройдите аудит API в Google.
Лимит API — около 6 загрузок в сутки на проект.

### Instagram Reels (по желанию, настройка длинная)
Нужны: профессиональный аккаунт Instagram, связанный со страницей Facebook; приложение Meta
(developers.facebook.com) с продуктом Facebook Login; бакет Cloudflare R2 с публичным доступом
(Instagram забирает видео по ссылке, файл удаляется сразу после публикации).
- `data/secrets/instagram_app.json`: `{"app_id": "...", "app_secret": "..."}`; в Facebook Login → Valid OAuth Redirect URIs добавить `http://localhost:8765/`
- `data/secrets/r2.json`: `{"endpoint": "https://<id>.r2.cloudflarestorage.com", "bucket": "...", "access_key_id": "...", "secret_access_key": "...", "public_url": "https://pub-....r2.dev"}`
```
uv run clip-poster auth-instagram
```
и добавьте `"reels"` в `enabled`.

## 4. Ролик в очередь

Рядом с видео положите текстовый файл с тем же именем (`ролик.mp4` → `ролик.txt`):
```
Заголовок — первая строка
Описание — любые строки ниже
#теги #отдельной #строкой
```
```
uv run clip-poster add "путь/к/ролик.mp4"
```
Ролик займёт ближайший свободный слот на каждой площадке. Варианты:
- `--title "Заголовок"` — без файла подписи
- `--only tiktok,shorts` — только эти площадки
- `--at "2026-12-01 18:00"` — своё время (минуты кратны 5)
- `--now` — выложить при ближайшем проходе
- `--comment "текст"` — комментарий под роликом после выхода (закрепить — вручную)

Видео копируется в `data/videos/` — исходник можно удалять. После выхода копия удаляется сама.

## 5. Чтобы выкладка шла сама

Проход очереди нужно запускать каждые 5 минут. Два способа:

- **Автозапуск** (рекомендуется):
  ```
  uv run clip-poster schedule
  ```
  Mac — через launchd, Windows — через Планировщик заданий. Снять: `uv run clip-poster schedule --remove`.
- **Вручную в окне**: `uv run clip-poster run` — работает, пока окно открыто.

Компьютер должен быть включён и не спать в момент выхода TikTok/Reels. YouTube заливается заранее и выйдет сам.
TikTok тоже ставится в расписание Studio заранее (до 3 суток, `ahead_days`), но загрузка идёт с вашего компьютера.

## 6. Что происходит

```
uv run clip-poster list          # что в очереди, статусы, ссылки и ошибки
uv run clip-poster list --all    # и вышедшие
uv run clip-poster remove <id>   # снять ролик (что ещё не загружено)
uv run clip-poster retry <id>    # снова попробовать failed после починки
uv run clip-poster tick --dry    # что бы сделал проход сейчас
uv run clip-poster tiktok-dry <id>   # заполнить форму TikTok и не нажимать кнопку — проверка
```
Журнал — `data/tick.log`.

Статусы: `pending` — ждёт, `scheduled` — загружен и ждёт выхода, `done` — вышел, `private` — YouTube
оставил приватным, `failed` — 3 неудачи подряд (смотрите ошибку в `list`, потом `retry`).

**TikTok: капча, «не робот», разлогин** — выкладка в TikTok останавливается до вас:
`uv run clip-poster auth-tiktok`, пройдите проверку в окне, дальше пойдёт само.

## Безопасность

Папка `data/secrets/` и `data/tiktok_profile/` — ваши входы. Никому не пересылайте папку `data/`.
