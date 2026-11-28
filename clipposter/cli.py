"""clip-poster — команды. `clip-poster -h`, `clip-poster <команда> -h`."""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import subprocess
import sys
import time
from pathlib import Path

from . import Cfg, PosterError, add, load, now_tz, remove, retry, settings, tick

TICK_MIN = 5


def _log_to(cfg):
    f = cfg.poster_dir / "tick.log"
    cfg.poster_dir.mkdir(parents=True, exist_ok=True)

    def log(msg):
        print(msg, flush=True)
        with open(f, "a", encoding="utf-8") as fh:
            fh.write(f"{msg}\n")
    return log


# ---------------- планировщик ----------------
def _label(cfg) -> str:
    return "clipposter." + hashlib.sha1(str(cfg.root).encode()).hexdigest()[:8]


def _python() -> str:
    exe = Path(sys.executable)
    if sys.platform == "win32" and (w := exe.with_name("pythonw.exe")).exists():
        return str(w)                     # без мигающего окна консоли
    return str(exe)


def schedule_install(cfg) -> str:
    args = [_python(), "-m", "clipposter", "tick", "--quiet"]
    if sys.platform == "darwin":
        dst = Path.home() / "Library/LaunchAgents" / f"{_label(cfg)}.plist"
        prog = "".join(f"<string>{a}</string>" for a in ["/usr/bin/caffeinate", "-i", *args])
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text(
            '<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
            '"http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n<plist version="1.0"><dict>'
            f"<key>Label</key><string>{_label(cfg)}</string><key>ProgramArguments</key><array>{prog}</array>"
            f"<key>StartInterval</key><integer>{TICK_MIN * 60}</integer>"
            f"<key>WorkingDirectory</key><string>{cfg.root}</string>"
            f"<key>EnvironmentVariables</key><dict><key>CLIP_POSTER_HOME</key><string>{cfg.root}</string></dict>"
            "</dict></plist>\n", encoding="utf-8")
        subprocess.call(["launchctl", "unload", str(dst)], stderr=subprocess.DEVNULL)
        subprocess.check_call(["launchctl", "load", str(dst)])
        return f"готово: каждые {TICK_MIN} мин (launchd {dst.name}); Mac должен быть включён и не спать"
    if sys.platform == "win32":
        tr = " ".join(f'"{a}"' if " " in a or "\\" in a else a for a in args)
        subprocess.check_call(["schtasks", "/Create", "/F", "/SC", "MINUTE", "/MO", str(TICK_MIN),
                               "/TN", _label(cfg), "/TR", tr])
        return f"готово: каждые {TICK_MIN} мин (Планировщик заданий, задача {_label(cfg)}); компьютер должен быть включён"
    raise PosterError("автозапуск умеет только Mac и Windows — используйте `clip-poster run`")


def schedule_remove(cfg) -> str:
    if sys.platform == "darwin":
        dst = Path.home() / "Library/LaunchAgents" / f"{_label(cfg)}.plist"
        if dst.exists():
            subprocess.call(["launchctl", "unload", str(dst)], stderr=subprocess.DEVNULL)
            dst.unlink()
        return "автозапуск снят"
    if sys.platform == "win32":
        subprocess.call(["schtasks", "/Delete", "/F", "/TN", _label(cfg)])
        return "автозапуск снят"
    return "автозапуска нет"


# ---------------- команды ----------------
def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="clip-poster", description="Выкладка роликов по расписанию: TikTok, YouTube Shorts, Instagram Reels.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    a = sub.add_parser("add", help="поставить ролик в очередь")
    a.add_argument("video", help="mp4 (вертикальный, до 60 с для Shorts)")
    a.add_argument("--title", help="заголовок (иначе — первая строка файла подписи)")
    a.add_argument("--text", help="файл подписи (по умолчанию <видео>.txt рядом)")
    a.add_argument("--comment", help="комментарий под роликом после выхода")
    a.add_argument("--only", help="только эти площадки через запятую: tiktok,shorts,reels")
    a.add_argument("--at", help="своё время выхода, напр. \"2026-12-01 18:00\" (минуты кратны 5)")
    a.add_argument("--now", action="store_true", help="выложить при ближайшем проходе")
    a.add_argument("--ai", action="store_true", help="пометить как реалистичный ИИ-контент (YouTube)")

    ls = sub.add_parser("list", help="очередь")
    ls.add_argument("--all", action="store_true", help="и вышедшие")
    r = sub.add_parser("remove", help="снять ролик с очереди (что ещё не загружено)")
    r.add_argument("id")
    rt = sub.add_parser("retry", help="снова попробовать площадки со статусом failed")
    rt.add_argument("id")
    t = sub.add_parser("tick", help="один проход очереди")
    t.add_argument("--dry", action="store_true", help="только показать, что сделал бы")
    t.add_argument("--quiet", action="store_true", help=argparse.SUPPRESS)
    sub.add_parser("run", help=f"работать в этом окне: проход каждые {TICK_MIN} мин (закрыли окно — стоп)")
    s = sub.add_parser("schedule", help="автозапуск прохода каждые 5 мин (Mac — launchd, Windows — Планировщик)")
    s.add_argument("--remove", action="store_true", help="снять автозапуск")
    sub.add_parser("auth-youtube", help="вход в свой YouTube-канал")
    sub.add_parser("auth-instagram", help="вход в Instagram через Facebook")
    sub.add_parser("auth-tiktok", help="окно Chrome для входа в TikTok (один раз)")
    td = sub.add_parser("tiktok-dry", help="заполнить форму TikTok по ролику из очереди и не нажимать кнопку")
    td.add_argument("id")
    sub.add_parser("check", help="проверить настройки и входы")

    ns = ap.parse_args(argv)
    try:
        cfg = Cfg()
        if ns.cmd == "add":
            it = add(cfg, Path(ns.video), ns.title, Path(ns.text) if ns.text else None, ns.comment,
                     ns.only.split(",") if ns.only else None, ns.at, ns.now, ns.ai)
            print(f"в очереди: {it['id']}  «{it['title']}»")
            for p, v in it["posts"].items():
                print(f"  {p:7} {dt.datetime.fromisoformat(v['at']):%d.%m %H:%M}")
        elif ns.cmd == "list":
            rows = sorted((p["at"][:16].replace("T", " "), plat, p["status"], it["id"],
                           p.get("url") or p.get("error") or "")
                          for it in load(cfg)["items"] for plat, p in it["posts"].items()
                          if ns.all or p["status"] in ("pending", "scheduled", "private", "failed"))
            for row in rows:
                print("  ".join(row))
            if not rows:
                print("очередь пуста")
        elif ns.cmd == "remove":
            print(f"снято площадок: {remove(cfg, ns.id)}")
        elif ns.cmd == "retry":
            print(f"снова в очереди площадок: {retry(cfg, ns.id)}")
        elif ns.cmd == "tick":
            log = _log_to(cfg)
            tick(cfg, log=log, dry=ns.dry)
        elif ns.cmd == "run":
            log = _log_to(cfg)
            print(f"работаю, проход каждые {TICK_MIN} мин. Остановить — Ctrl+C")
            while True:
                try:
                    tick(cfg, log=log)
                except Exception as e:  # noqa: BLE001
                    log(f"ошибка прохода: {e}")
                time.sleep(TICK_MIN * 60)
        elif ns.cmd == "schedule":
            print(schedule_remove(cfg) if ns.remove else schedule_install(cfg))
        elif ns.cmd == "auth-youtube":
            from . import youtube
            youtube.auth(cfg)
        elif ns.cmd == "auth-instagram":
            from . import instagram
            instagram.auth(cfg)
        elif ns.cmd == "auth-tiktok":
            from . import tiktok
            tiktok.ensure_chrome(cfg, "https://www.tiktok.com/login")
            print("Войдите в TikTok в открытом окне Chrome и переключите язык TikTok на русский. Окно можно закрыть.")
        elif ns.cmd == "tiktok-dry":
            from . import tiktok
            it = next((x for x in load(cfg)["items"] if x["id"] == ns.id), None)
            if not it or "tiktok" not in it["posts"]:
                raise PosterError(f"{ns.id}: нет в очереди на TikTok")
            vdir = cfg.poster_dir / "videos" / ns.id
            print(tiktok.publish(cfg, vdir / "video.mp4", json.loads((vdir / "publish.json").read_text(encoding="utf-8")),
                                 dt.datetime.fromisoformat(it["posts"]["tiktok"]["at"]), now_tz(cfg), dry=True))
        elif ns.cmd == "check":
            check(cfg)
    except PosterError as e:
        print(f"ошибка: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    return 0


def check(cfg) -> None:
    from . import secrets
    st = settings(cfg)
    print(f"папка: {cfg.root}\nпояс: {st['tz']}, сейчас {now_tz(cfg):%d.%m %H:%M}\nплощадки: {', '.join(st['enabled'])}")
    print(f"прокси: {cfg.proxy or 'нет'}")
    for p in st["enabled"]:
        print(f"  {p}: слоты {', '.join(st['slots'][p])}")
    if "shorts" in st["enabled"]:
        ok = bool(secrets.read(cfg, "youtube_token").get("refresh_token"))
        print(f"YouTube: {'вход есть' if ok else 'нет входа — clip-poster auth-youtube'}")
    if "reels" in st["enabled"]:
        ok = bool(secrets.read(cfg, "instagram_token").get("page_token"))
        r2 = bool(secrets.read(cfg, "r2").get("bucket"))
        print(f"Instagram: {'вход есть' if ok else 'нет входа — clip-poster auth-instagram'}; R2: {'есть' if r2 else 'нет data/secrets/r2.json'}")
    if "tiktok" in st["enabled"]:
        from . import tiktok
        try:
            print(f"TikTok: Chrome {tiktok._chrome(cfg)}, профиль {tiktok._profile(cfg)}")
        except PosterError as e:
            print(e)


if __name__ == "__main__":
    sys.exit(main())
