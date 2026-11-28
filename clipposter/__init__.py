"""Выкладчик роликов по расписанию: TikTok, YouTube Shorts, Instagram Reels со своих аккаунтов.

data/videos/<id>/ — ролик (video.mp4) и тексты (publish.json), их кладёт `clip-poster add`.
data/queue.json — очередь: каждой площадке свой слот из settings.toml.
`clip-poster tick` выкладывает то, чему пришло время (его запускает планировщик или `clip-poster run`).
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import shutil
import sys
import tomllib
from contextlib import contextmanager
from pathlib import Path
from zoneinfo import ZoneInfo

PLATFORMS = ("tiktok", "shorts", "reels")
DEFAULT_SLOTS = {p: ["10:00", "15:00", "20:00"] for p in PLATFORMS}
MAX_ATTEMPTS = 3
QUOTA_TZ = ZoneInfo("America/Los_Angeles")
LIVE = ("pending", "scheduled", "private", "failed")


class PosterError(RuntimeError):
    pass


# ---------------- настройки ----------------
class Cfg:
    """Папка программы: settings.toml рядом, данные в data/."""

    def __init__(self, root: Path | None = None):
        self.root = Path(root or os.environ.get("CLIP_POSTER_HOME") or Path(__file__).resolve().parent.parent)
        f = self.root / "settings.toml"
        if not f.exists():
            ex = self.root / "settings.example.toml"
            if not ex.exists():
                raise PosterError(f"нет {f}")
            shutil.copy(ex, f)
        with open(f, "rb") as fh:
            self.data = tomllib.load(fh)
        self.poster_dir = self.root / "data"
        if self.proxy:                       # requests (YouTube, Instagram, R2) берёт прокси из окружения
            os.environ.setdefault("HTTPS_PROXY", self.proxy)
            os.environ.setdefault("HTTP_PROXY", self.proxy)

    @property
    def proxy(self) -> str | None:
        return (self.data.get("proxy") or "").strip() or None

    def proxies(self) -> dict | None:
        """Для requests (YouTube, Instagram, R2)."""
        return {"http": self.proxy, "https": self.proxy} if self.proxy else None


def settings(cfg: Cfg) -> dict:
    p = cfg.data
    slots = DEFAULT_SLOTS | (p.get("slots") or {})
    enabled = p.get("enabled", ["tiktok", "shorts"])
    bad = [x for x in enabled if x not in PLATFORMS]
    if bad:
        raise PosterError(f"settings.toml: неизвестные площадки {bad}, можно {list(PLATFORMS)}")
    return {"tz": p.get("tz", "Europe/Moscow"), "enabled": enabled, "slots": slots,
            "per_day": {k: len(v) for k, v in slots.items()},
            "ahead_days": p.get("ahead_days", 3),
            "comment": p.get("comment") or {}}


# ---------------- слоты ----------------
def _hm(times: list[str]) -> list[tuple[int, int]]:
    return sorted(tuple(map(int, t.split(":"))) for t in times)


def next_slot(times: list[str], taken: set[dt.datetime], now: dt.datetime) -> dt.datetime:
    """Первый слот позже now (now — aware), не занятый в taken."""
    if not times:
        raise PosterError("у площадки нет слотов в settings.toml")
    day = now.date()
    while True:
        for h, m in _hm(times):
            t = dt.datetime(day.year, day.month, day.day, h, m, tzinfo=now.tzinfo)
            if t > now and t not in taken:
                return t
        day += dt.timedelta(days=1)


def assign_slots(queue: dict, platforms: list[str], slots: dict, now: dt.datetime) -> dict[str, str]:
    taken = {plat: {dt.datetime.fromisoformat(it["posts"][plat]["at"]) for it in queue["items"]
                    if plat in it["posts"] and it["posts"][plat]["status"] != "removed"} for plat in platforms}
    return {plat: next_slot(slots[plat], taken[plat], now).isoformat() for plat in platforms}


# ---------------- очередь ----------------
def _qfile(cfg) -> Path:
    return cfg.poster_dir / "queue.json"


@contextmanager
def _flock(fh):
    if sys.platform == "win32":
        import msvcrt
        import time
        while True:
            try:
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError:
                time.sleep(0.5)
        try:
            yield
        finally:
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


@contextmanager
def locked(cfg):
    """Очередь меняют tick и команды — под одной блокировкой."""
    cfg.poster_dir.mkdir(parents=True, exist_ok=True)
    with open(cfg.poster_dir / ".lock", "a+") as lf, _flock(lf):
        q = load(cfg)
        yield q
        tmp = _qfile(cfg).with_suffix(".tmp")
        tmp.write_text(json.dumps(q, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(_qfile(cfg))


def load(cfg) -> dict:
    f = _qfile(cfg)
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else {"items": []}


def now_tz(cfg) -> dt.datetime:
    return dt.datetime.now(ZoneInfo(settings(cfg)["tz"])).replace(microsecond=0)


# ---------------- тексты ----------------
def parse_text(text: str) -> dict:
    """Файл подписи: первая строка — заголовок, строки из одних #тегов — теги, остальное — описание."""
    lines = [x.rstrip() for x in text.strip().splitlines()]
    if not lines or not lines[0].strip():
        raise PosterError("в файле подписи первая строка — заголовок, а она пустая")
    title, tags, desc = lines[0].strip(), [], []
    for ln in lines[1:]:
        words = ln.split()
        if words and all(w.startswith("#") for w in words):
            tags += words
        else:
            desc.append(ln)
    return {"title": title, "description": "\n".join(desc).strip(), "hashtags": tags}


def build_meta(title: str, description: str = "", hashtags: list[str] | None = None,
               comment: str = "", ai: bool = False) -> dict:
    tags = [t if t.startswith("#") else f"#{t}" for t in (hashtags or [])]
    tt = "\n".join(x for x in (title, description) if x)
    return {"title": title, "description": description, "hashtags": tags, "pinned_comment": comment, "ai": ai,
            "texts": {"tiktok": {"caption": tt, "hashtags": tags}}}


def _slug(s: str) -> str:
    s = re.sub(r"[^\w\-]+", "-", s, flags=re.UNICODE).strip("-")
    return s[:40] or "video"


def add(cfg, video: Path, title: str | None = None, text_file: Path | None = None, comment: str | None = None,
        only: list[str] | None = None, at: str | None = None, now: bool = False, ai: bool = False,
        log=print) -> dict:
    """Ролик → data/videos/<id>/ + очередь. Подпись — из --title или файла (<видео>.txt рядом)."""
    video = Path(video).expanduser().resolve()
    if not video.exists():
        raise PosterError(f"нет файла {video}")
    st = settings(cfg)
    plats = only or st["enabled"]
    for p in plats:
        if p not in st["enabled"]:
            raise PosterError(f"{p} не включена в settings.toml (enabled)")
    text_file = text_file or next((f for f in (video.with_suffix(".txt"),) if f.exists()), None)
    if text_file:
        parts = parse_text(Path(text_file).read_text(encoding="utf-8"))
        if title:
            parts["title"] = title
    elif title:
        parts = {"title": title, "description": "", "hashtags": []}
    else:
        raise PosterError(f"нет подписи: положите {video.with_suffix('.txt').name} рядом с видео или дайте --title")
    if comment is None:
        comment = ""
    t0 = now_tz(cfg)
    fixed = None
    if at:
        fixed = dt.datetime.fromisoformat(at.replace(" ", "T"))
        fixed = fixed if fixed.tzinfo else fixed.replace(tzinfo=t0.tzinfo)
        if fixed.minute % 5:
            raise PosterError("время выхода — минуты кратны 5 (так требует TikTok)")
    base = f"{t0:%Y%m%d-%H%M%S}-{_slug(video.stem)}"
    vid, n = base, 1
    while (cfg.poster_dir / "videos" / vid).exists():
        n += 1
        vid = f"{base}-{n}"
    vdir = cfg.poster_dir / "videos" / vid
    vdir.mkdir(parents=True)
    shutil.copy2(video, vdir / "video.mp4")
    meta = build_meta(parts["title"], parts["description"], parts["hashtags"], comment, ai) | {"source": str(video)}
    (vdir / "publish.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    with locked(cfg) as q:
        if now:
            times = {p: t0.isoformat() for p in plats}
        elif fixed:
            times = {p: fixed.isoformat() for p in plats}
        else:
            times = assign_slots(q, plats, st["slots"], t0)
        item = {"id": vid, "title": parts["title"], "added_at": t0.isoformat(),
                "posts": {p: {"at": t, "status": "pending", "attempts": 0} for p, t in times.items()}}
        q["items"].append(item)
    return item


def remove(cfg, vid: str) -> int:
    """Снять с очереди ещё не выложенное. Уже загруженное на площадку не трогается."""
    n = 0
    with locked(cfg) as q:
        for it in q["items"]:
            if it["id"] != vid:
                continue
            for p in it["posts"].values():
                if p["status"] in ("pending", "failed"):
                    p["status"], n = "removed", n + 1
    return n


def retry(cfg, vid: str) -> int:
    """failed → pending (после того как починили вход/капчу)."""
    n = 0
    with locked(cfg) as q:
        for it in q["items"]:
            if it["id"] == vid:
                for p in it["posts"].values():
                    if p["status"] == "failed":
                        p.update(status="pending", attempts=0)
                        p.pop("error", None)
                        n += 1
    return n


def released(it: dict) -> bool:
    st = [p["status"] for p in it["posts"].values()]
    return "done" in st and not any(s in LIVE for s in st)


def purge(cfg, log=print) -> list[str]:
    """Вышедшие ролики: копия видео удаляется, строка очереди (ссылки) остаётся."""
    done = []
    with locked(cfg) as q:
        for it in q["items"]:
            vdir = cfg.poster_dir / "videos" / it["id"]
            if released(it) and vdir.exists():
                shutil.rmtree(vdir, ignore_errors=True)
                it["purged"] = dt.date.today().isoformat()
                done.append(it["id"])
                log(f"вышел, копия видео удалена: {it['id']}")
    return done


# ---------------- выкладка ----------------
def _quota_day(t: dt.datetime) -> dt.date:
    return t.astimezone(QUOTA_TZ).date()


def uploads_on_day(queue: dict, plat: str, now: dt.datetime) -> int:
    day = (lambda t: _quota_day(t)) if plat == "shorts" else (lambda t: t.astimezone(now.tzinfo).date())
    return sum(1 for it in queue["items"] if (it["posts"].get(plat) or {}).get("uploaded_at")
               and day(dt.datetime.fromisoformat(it["posts"][plat]["uploaded_at"])) == day(now))


def by_time(queue: dict) -> list[dict]:
    return sorted(queue["items"], key=lambda it: min(p["at"] for p in it["posts"].values()))


def _comment(cfg, plat: str, post: dict, log=print) -> None:
    """Комментарий под вышедшим роликом, один раз. Закрепить — вручную."""
    from . import instagram, tiktok, youtube

    text = post.get("comment") or (settings(cfg)["comment"].get(plat) or "")
    if post.get("comment_id") or post.get("comment_done") or not text:
        return
    try:
        if plat == "shorts":
            post["comment_id"] = youtube.comment(cfg, post["video_id"], text)
        elif plat == "reels":
            post["comment_id"] = instagram.comment(cfg, post["media_id"], text)
        elif plat == "tiktok":
            post["comment_id"] = tiktok.comment(cfg, post["url"], text, log=log)
        post.pop("comment_error", None)
    except tiktok.CommentUnconfirmed as e:
        post["comment_done"], post["comment_error"] = True, str(e)[:300]
        log(f"комментарий не подтверждён, повтора не будет: {e}")
    except Exception as e:  # noqa: BLE001
        post["comment_error"] = str(e)[:300]
        log(f"комментарий не оставлен: {e}")


def _done(cfg, plat, post, now, log):
    post["status"], post["done_at"] = "done", now.isoformat()
    log(f"ВЫШЕЛ {plat}: {post.get('url')}")
    _comment(cfg, plat, post, log)


def tick(cfg, log=print, dry: bool = False) -> list[dict]:
    """Один проход. YouTube — загрузка заранее с publishAt (выйдет сам), TikTok — расписание Studio,
    Reels — публикация в момент слота (через R2)."""
    from . import instagram, tiktok, youtube

    st = settings(cfg)
    now = now_tz(cfg)
    events = []
    log(f"tick {now.isoformat(timespec='seconds')}{' (dry)' if dry else ''}")
    with locked(cfg) as q:
        left = {p: st["per_day"].get(p, 3) - uploads_on_day(q, p, now) for p in ("shorts", "tiktok")}
        for it in by_time(q):
            vdir = cfg.poster_dir / "videos" / it["id"]
            for plat, post in it["posts"].items():
                if post["status"] == "done" and post.get("comment_error") and not post.get("comment_done") and not dry:
                    _comment(cfg, plat, post, log)
                if post["status"] not in ("pending", "scheduled", "private"):
                    continue
                at = dt.datetime.fromisoformat(post["at"])
                ev = {"id": it["id"], "platform": plat, "at": post["at"], "status": post["status"]}
                far = at - now > dt.timedelta(days=st["ahead_days"])
                try:
                    if post["status"] == "pending":
                        meta = json.loads((vdir / "publish.json").read_text(encoding="utf-8"))
                        post.setdefault("comment", meta.get("pinned_comment") or "")
                    if plat == "tiktok":
                        if post["status"] == "pending":
                            if far or left["tiktok"] <= 0 or not tiktok.in_reach(at, now):
                                continue
                            left["tiktok"] -= 1
                            ev["action"] = "upload"
                            if not dry:
                                post.update(tiktok.publish(cfg, vdir / "video.mp4", meta, at, now, log=log))
                                post["status"], post["uploaded_at"] = "scheduled", now.isoformat()
                                post["caption"] = tiktok.caption(meta)
                        elif post["status"] == "scheduled" and now >= at:
                            ev["action"] = "check"
                            if not dry and (url := tiktok.published_url(cfg, post["caption"])):
                                post["url"] = url
                                _done(cfg, plat, post, now, log)
                    elif plat == "shorts":
                        if post["status"] == "pending":
                            if far or left["shorts"] <= 0:
                                continue
                            left["shorts"] -= 1
                            ev["action"] = "upload"
                            if not dry:
                                post.update(youtube.upload(cfg, vdir / "video.mp4", meta,
                                                           publish_at=at if at > now + dt.timedelta(minutes=5) else None))
                                post["status"], post["uploaded_at"] = "scheduled", now.isoformat()
                                log(f"YouTube загружен: {post['url']} (выйдет {at:%d.%m %H:%M})")
                        elif post["status"] in ("scheduled", "private") and now >= at:
                            ev["action"] = "check"
                            if not dry:
                                privacy = youtube.privacy(cfg, post["video_id"])
                                if privacy == "public":
                                    _done(cfg, plat, post, now, log)
                                elif post["status"] == "scheduled" and now >= at + dt.timedelta(minutes=15):
                                    post["status"] = "private"
                                    log(f"YouTube оставил видео приватным — смотрите Studio: {post['url']}")
                    elif plat == "reels" and post["status"] == "pending" and now >= at:
                        ev["action"] = "post"
                        if not dry:
                            post.update(instagram.publish(cfg, vdir / "video.mp4", meta,
                                                          key=f"{it['id']}_reels.mp4", log=log))
                            _done(cfg, plat, post, now, log)
                except tiktok.TikTokStop as e:
                    left["tiktok"], post["error"], ev["error"] = 0, str(e)[:500], str(e)[:500]
                    ev.setdefault("action", "stop")
                    log(f"СТОП TikTok (нужен человек): {e}")
                except tiktok.TikTokUnconfirmed as e:
                    post["status"], post["error"], ev["error"] = "failed", str(e)[:500], str(e)[:500]
                except Exception as e:  # noqa: BLE001 — ошибка одной площадки не останавливает остальные
                    post["attempts"] = post.get("attempts", 0) + 1
                    post["error"] = ev["error"] = str(e)[:500]
                    if post["attempts"] >= MAX_ATTEMPTS:
                        post["status"] = "failed"
                if "action" in ev:
                    ev["new_status"] = post["status"]
                    events.append(ev)
                    log(json.dumps(ev, ensure_ascii=False))
    if not dry:
        try:
            purge(cfg, log=log)
        except Exception as e:  # noqa: BLE001
            log(f"чистка: {e}")
    return events
