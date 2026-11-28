"""TikTok: выкладка через TikTok Studio в видимом Chrome (отдельный профиль, вход руками: `clip-poster auth-tiktok`).

Интерфейс TikTok в этом профиле — на русском: код ищет кнопки и надписи по русскому тексту.

Ролик с временем — через расписание Studio (выйдет, даже если компьютер спит); поля даты и времени — в поясе браузера.
Капча, блокировка, разлогин — TikTokStop: выкладка останавливается до ручной проверки, капчу код не проходит.
После нажатия «Запланировать»/«Опубликовать» без подтверждения — TikTokUnconfirmed: без повторов, иначе возможен дубль.
"""
from __future__ import annotations

import datetime as dt
import re
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

from . import PosterError

UPLOAD_URL = "https://www.tiktok.com/tiktokstudio/upload"
CONTENT_URL = "https://www.tiktok.com/tiktokstudio/content"
PUBLISHED = 102                      # status в item_list Studio; 140 — запланирован
CHROMES = ["/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
           os.path.expandvars(r"%ProgramFiles%\Google\Chrome\Application\chrome.exe"),
           os.path.expandvars(r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe"),
           os.path.expandvars(r"%LocalAppData%\Google\Chrome\Application\chrome.exe")]
PORT = 9226


def _chrome(cfg) -> str:
    own = (cfg.data.get("tiktok") or {}).get("chrome")
    for c in ([own] if own else []) + CHROMES:
        if c and Path(c).exists():
            return c
    found = shutil.which("google-chrome") or shutil.which("chromium") or shutil.which("chrome")
    if not found:
        raise PosterError("TikTok: не найден Google Chrome — установите или укажите путь в settings.toml ([tiktok] chrome)")
    return found


def _profile(cfg) -> Path:
    return cfg.poster_dir / "tiktok_profile"


def _port(cfg) -> int:
    return int((cfg.data.get("tiktok") or {}).get("port", PORT))
BLOCK_TEXTS = ("Подтвердите, что вы не робот", "Перетащите ползунок", "Verify to continue", "Слишком много попыток",
               "Too many attempts", "Ваш аккаунт заблокирован")
CHECK_OK = "Проблем не обнаружено"
CHECK_BAD = ("Обнаружены проблемы", "Найдены проблемы", "Обнаружена проблема", "Нарушение")
CHECK_WAIT_S = 900
LEAD = dt.timedelta(minutes=20)      # ближе к моменту — сразу, без расписания
GRID_DAYS = 25                       # в сетке календаря Studio видно около месяца


class TikTokStop(PosterError):
    """Нужен человек: капча, блокировка, разлогин."""


class TikTokUnconfirmed(PosterError):
    """Кнопка нажата, успех не виден: повтор мог бы дать дубль."""


def caption(meta: dict) -> str:
    t = (meta.get("texts") or {}).get("tiktok") or {}
    tags = t.get("hashtags") or meta.get("hashtags") or []
    return " ".join(x for x in (t.get("caption") or meta["title"], " ".join(tags)) if x)[:2200]


def in_reach(at: dt.datetime, now: dt.datetime) -> bool:
    return at - now <= dt.timedelta(days=GRID_DAYS)


def picker_values(at: dt.datetime, local_tz=None) -> tuple[str, str, str]:
    """(дата, час, минута) для полей Studio — по часам браузера; минуты в Studio кратны 5."""
    x = at.astimezone(local_tz)
    if x.minute % 5:
        raise PosterError(f"TikTok: минуты расписания кратны 5, а не {x.minute}")
    return x.strftime("%Y-%m-%d"), f"{x.hour:02d}", f"{x.minute:02d}"


def _cdp_ready(port: int = PORT) -> bool:
    """Chrome отдаёт CDP (не просто открытый порт: при старте/перезапуске порт бывает открыт без ответа)."""
    import urllib.request
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=2) as r:
            return r.status == 200
    except Exception:
        return False


def ensure_chrome(cfg, url: str = UPLOAD_URL) -> None:
    port, profile = _port(cfg), _profile(cfg)
    if _cdp_ready(port):
        return
    profile.mkdir(parents=True, exist_ok=True)
    if sys.platform != "win32":
        for lock in ("SingletonLock", "SingletonSocket", "SingletonCookie"):   # хвосты упавшего Chrome
            f = profile / lock
            if f.is_symlink() and not subprocess.run(["pgrep", "-f", f"user-data-dir={profile}"],
                                                     capture_output=True).stdout:
                f.unlink(missing_ok=True)
    args = [_chrome(cfg), f"--user-data-dir={profile}", f"--remote-debugging-port={port}",
            "--no-first-run", "--no-default-browser-check"]
    if cfg.proxy:
        args.append(f"--proxy-server={cfg.proxy}")
    kw = ({"creationflags": subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP}
          if sys.platform == "win32" else {"start_new_session": True})
    subprocess.Popen(args + [url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **kw)
    for _ in range(90):
        time.sleep(0.5)
        if _cdp_ready(port):
            time.sleep(1)
            return
    raise PosterError("TikTok: Chrome не открыл порт")


def connect(cfg, pw, tries: int = 3):
    """CDP к Chrome профиля; отказ — поднять Chrome заново и повторить."""
    for i in range(tries):
        ensure_chrome(cfg)
        try:
            return pw.chromium.connect_over_cdp(f"http://127.0.0.1:{_port(cfg)}", timeout=30000)
        except Exception:
            if i == tries - 1:
                raise
            time.sleep(3)


def _guard(page) -> None:
    if "/login" in page.url:
        raise TikTokStop("TikTok: разлогин — clip-poster auth-tiktok, войдите заново")
    body = page.inner_text("body")
    hit = next((t for t in BLOCK_TEXTS if t in body), None)
    if hit or page.locator("#captcha-verify-container, .captcha_verify_container").count():
        raise TikTokStop(f"TikTok: нужна ручная проверка ({hit or 'капча'})")


def _wait_checks(page, timeout_s: int = CHECK_WAIT_S) -> None:
    """Дождаться проверок Studio (авторские права, контент): публикацию до их конца не подтверждаем."""
    for _ in range(timeout_s // 5):
        _guard(page)
        body = page.inner_text("body")
        if any(t in body for t in CHECK_BAD):
            raise TikTokStop("TikTok: проверка Studio нашла проблему — посмотрите ролик вручную")
        if body.count(CHECK_OK) >= 2:
            return
        page.wait_for_timeout(5000)
    raise PosterError("TikTok: проверки Studio не закончились вовремя")


MONTHS = ("Январь", "Февраль", "Март", "Апрель", "Май", "Июнь", "Июль", "Август", "Сентябрь", "Октябрь",
          "Ноябрь", "Декабрь")
PICK_TRIES = 4


def month_span(days: list[str]) -> tuple[int, int]:
    """Индексы [от, до) дней своего месяца в сетке календаря: от первой «1» до следующей «1» (хвосты соседних
    месяцев по краям сетки — те же числа)."""
    a = days.index("1")
    b = next((i for i in range(a + 1, len(days)) if days[i] == "1"), len(days))
    return a, b


def _pick_date(page, date_in, date: str) -> None:
    d = dt.date.fromisoformat(date)
    want = f"{MONTHS[d.month - 1]} {d.year}"
    date_in.click()
    page.wait_for_timeout(600)
    for _ in range(3):                         # сетка показывает один месяц; вперёд — правая стрелка
        shown = f"{page.locator('.month-title').first.inner_text().strip()} {page.locator('.year-title').first.inner_text().strip()}"
        if shown == want:
            break
        page.locator(".month-header-wrapper .arrow").last.click()
        page.wait_for_timeout(500)
    else:
        raise PosterError(f"TikTok: в календаре не открылся {want}")
    days = page.locator(".calendar-wrapper .day")
    a, b = month_span([t.strip() for t in days.all_inner_texts()])
    i = a + d.day - 1
    if i >= b or "valid" not in (days.nth(i).get_attribute("class") or ""):
        raise PosterError(f"TikTok: день {date} в календаре недоступен")
    days.nth(i).click()
    page.wait_for_timeout(600)


def _pick_option(page, lst, text: str) -> None:
    """Пункт колонки часов/минут: точный текст, сначала в видимую часть (колонка листается анимацией —
    клик по движущемуся списку попадает в соседний пункт)."""
    opt = lst.locator(".tiktok-timepicker-option-text").filter(has_text=re.compile(rf"^{text}$")).first
    opt.scroll_into_view_if_needed()
    page.wait_for_timeout(500)
    opt.click()
    page.wait_for_timeout(700)


def _schedule(page, at: dt.datetime) -> None:
    """Дата и время в форме Studio; каждое поле сверяется и выставляется заново до PICK_TRIES раз."""
    date, hour, minute = picker_values(at)
    page.locator("input[name=postSchedule][value=schedule]").click(force=True)
    page.wait_for_timeout(1500)
    fields = page.locator("input.TUXTextInputCore-input[readonly]")
    time_in, date_in = fields.nth(0), fields.nth(1)
    want = (date, f"{hour}:{minute}")
    got = ("", "")
    for _ in range(PICK_TRIES):
        if date_in.input_value() != date:
            _pick_date(page, date_in, date)
        if time_in.input_value() != want[1]:
            time_in.click()
            page.wait_for_timeout(600)
            lists = page.locator(".tiktok-timepicker-option-list")
            _pick_option(page, lists.nth(0), hour)
            _pick_option(page, lists.nth(1), minute)
        page.keyboard.press("Escape")
        page.wait_for_timeout(500)
        got = (date_in.input_value(), time_in.input_value())
        if got == want:
            return
    raise PosterError(f"TikTok: расписание не выставилось: {got}, нужно {date} {hour}:{minute}")


def match_item(items: list[dict], text: str) -> dict | None:
    """Ролик из списка Studio по началу описания; свежие идут первыми."""
    key = " ".join(text.split())[:60]
    return next((i for i in items if " ".join((i.get("desc") or "").split()).startswith(key)), None)


def published_url(cfg, text: str) -> str | None:
    """Ссылка на вышедший ролик по описанию; ещё не вышел (не найден, статус не 102) — None."""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        browser = connect(cfg, pw)
        ctx = browser.contexts[0]
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.on("dialog", _accept)
        got: list[dict] = []
        page.on("response", lambda r: got.append(r) if "manage/item_list" in r.url else None)
        try:
            page.goto(CONTENT_URL, wait_until="domcontentloaded")
            page.wait_for_timeout(8000)
            _guard(page)
            items = [i for r in got for i in (r.json().get("item_list") or [])]
            item = match_item(items, text)
            if not item or item.get("status") != PUBLISHED or item.get("visibility") != 1 or item.get("in_review"):
                return None
            info = page.evaluate("fetch('/passport/web/account/info/?aid=1988').then(r => r.json())")
            handle = ((info or {}).get("data") or {}).get("username")
            if not handle:
                raise PosterError("TikTok: не получен ник аккаунта для ссылки")
            return f"https://www.tiktok.com/@{handle}/video/{item['item_id']}"
        finally:
            _quit(browser)


class CommentUnconfirmed(PosterError):
    """Кнопка «Отправить» нажата, подтверждения нет — повтор дал бы дубль."""


def comment(cfg, url: str, text: str, log=print) -> str:
    """Комментарий под вышедшим роликом (страница видео, тот же Chrome-профиль). Возвращает 'ok'.
    Закрепить комментарий нельзя из страницы видео — только вручную. Нет подтверждения — PosterError (без повтора:
    комментарий мог уйти)."""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        browser = connect(cfg, pw)
        ctx = browser.contexts[0]
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.bring_to_front()
        page.on("dialog", _accept)
        try:
            page.goto(url, wait_until="domcontentloaded")
            box = page.locator("[data-e2e=comment-input] .public-DraftEditor-content")
            try:
                box.wait_for(timeout=15000)
            except Exception:  # noqa: BLE001 — панель комментариев может быть свёрнута
                page.locator("[data-e2e=comment-icon]").first.click()
                box.wait_for(timeout=30000)
            _guard(page)
            key = " ".join(text.split())[-30:]                # хвост: первая буква иногда теряется
            has = "k => [...document.querySelectorAll('[data-e2e=comment-level-1]')].some(e => e.innerText.replace(/\\s+/g,' ').includes(k))"
            page.wait_for_timeout(2000)                       # список комментариев догружается
            if page.evaluate(has, key):
                log("TikTok: комментарий уже есть — не дублирую")
                return "exists"
            page.locator("[data-e2e=comment-input] .public-DraftEditorPlaceholder-inner").click()   # перехватывает клик
            page.wait_for_timeout(500)                        # фокус Draft.js, иначе съедается первая буква
            page.keyboard.type(text, delay=30)               # Draft.js: insert_text кнопку не включает
            page.wait_for_timeout(800)
            post = page.locator("[data-e2e=comment-post]").first
            post.click()
            try:
                page.wait_for_function(has, arg=key, timeout=20000)
            except Exception as e:  # noqa: BLE001 — кнопка нажата: комментарий мог уйти, повторять нельзя
                raise CommentUnconfirmed(f"TikTok: комментарий отправлен, но не подтверждён: {str(e)[:200]}") from e
            return "ok"
        except (TikTokStop, CommentUnconfirmed):
            raise
        except Exception as e:  # noqa: BLE001
            raise PosterError(f"TikTok: комментарий не подтверждён ({type(e).__name__}): {str(e)[:200]}") from e
        finally:
            _quit(browser)


def _quit(browser, keep: bool = False) -> None:
    """Конец работы или ошибка: закрыть окно Chrome (CDP Browser.close), чтобы не висело без дела.
    keep — только отключиться (dry: форма остаётся открытой)."""
    if not keep:
        try:
            browser.new_browser_cdp_session().send("Browser.close")
        except Exception:  # noqa: BLE001 — уже закрыт
            pass
    try:
        browser.close()
    except Exception:  # noqa: BLE001
        pass


def _accept(dialog) -> None:
    """«Покинуть страницу?» при уходе с незаконченной формы; окно могло уже закрыться."""
    try:
        dialog.accept()
    except Exception:  # noqa: BLE001
        pass


UPLOAD_TRIES = 3
UPLOAD_WAIT_MS = 180000


def _upload(page, mp4: Path, log=print) -> None:
    """Файл в форму Studio до «Загружено». Studio иногда не отдаёт поле файла или зависает на загрузке —
    страница открывается заново; до нажатия кнопки повтор дубля не даёт."""
    for i in range(UPLOAD_TRIES):
        try:
            page.goto(UPLOAD_URL, wait_until="domcontentloaded")
            page.wait_for_selector("input[type=file]", state="attached", timeout=45000)
            _guard(page)
            page.set_input_files("input[type=file]", str(mp4))
            page.get_by_text("Загружено").first.wait_for(timeout=UPLOAD_WAIT_MS)
            return
        except TikTokStop:
            raise
        except Exception as e:  # noqa: BLE001
            _guard(page)
            if i == UPLOAD_TRIES - 1:
                raise
            log(f"TikTok: загрузка не прошла ({type(e).__name__}), заново {i + 2}/{UPLOAD_TRIES}")
            page.wait_for_timeout(5000)


def publish(cfg, mp4: Path, meta: dict, at: dt.datetime, now: dt.datetime, log=print, dry: bool = False) -> dict:
    """Форма Studio → кнопка. dry — заполнить всё и не нажимать (форма остаётся открытой)."""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        browser = connect(cfg, pw)
        ctx = browser.contexts[0]
        page = ctx.pages[0] if ctx.pages else ctx.new_page()   # одна вкладка: в фоновой форма Studio не работает
        page.bring_to_front()
        page.on("dialog", _accept)
        try:
            _upload(page, mp4, log)
            gotit = page.get_by_role("button", name="Понятно")
            if gotit.count():
                gotit.first.click()
            text = caption(meta)
            editor = page.locator("[contenteditable=true]").first
            shown = ""
            for _ in range(3):                    # редактор дорисовывается после загрузки и может потерять ввод
                page.wait_for_timeout(2000)
                editor.click()
                page.keyboard.press("ControlOrMeta+A")
                page.keyboard.press("Backspace")
                page.keyboard.insert_text(text)
                page.wait_for_timeout(800)
                shown = editor.inner_text()
                if text[:40] in shown:
                    break
            else:
                raise PosterError(f"TikTok: описание не вставилось: {shown[:80]!r}")
            page.keyboard.press("Escape")
            scheduled = at - now > LEAD
            if scheduled:
                _schedule(page, at)
            _guard(page)
            btn = page.locator("button[data-e2e=post_video_button]")
            log(f"TikTok: форма готова, {mp4.parent.name}, " + (at.isoformat() if scheduled else "сразу"))
            if dry:
                return {"dry": True, "button": btn.inner_text()}
            _wait_checks(page)
            btn.click()
            try:
                page.wait_for_url("**/tiktokstudio/content**", timeout=60000)
            except Exception as e:
                raise TikTokUnconfirmed(f"TikTok: нет подтверждения после нажатия, проверьте Studio: {page.url}") from e
            return {"scheduled_in_studio": scheduled}
        finally:
            _quit(browser, keep=dry)
