"""YouTube Data API v3 без google-клиента (requests): OAuth для десктоп-приложения, resumable upload, статус.

data/secrets/youtube_client.json — файл OAuth-клиента «Desktop app» из Google Cloud Console;
data/secrets/youtube_token.json — refresh_token после `clip-poster auth-youtube`.
"""
from __future__ import annotations

import datetime as dt
import http.server
import json
import secrets as pysecrets
import threading
import time
import urllib.parse
import webbrowser
from pathlib import Path

import requests

from . import PosterError, secrets

SCOPES = ("https://www.googleapis.com/auth/youtube.upload https://www.googleapis.com/auth/youtube.readonly "
          "https://www.googleapis.com/auth/youtube.force-ssl")      # force-ssl — комментарий от канала
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
API = "https://www.googleapis.com/youtube/v3"
UPLOAD = "https://www.googleapis.com/upload/youtube/v3/videos"
CATEGORY = "24"          # Entertainment


def _client(cfg) -> dict:
    c = secrets.read(cfg, "youtube_client")
    c = c.get("installed") or c.get("web") or c
    if not c.get("client_id"):
        raise PosterError(f"нет {secrets.path(cfg, 'youtube_client')} — скачайте OAuth-клиент (Desktop app)")
    return c


def auth(cfg, log=print) -> None:
    """Браузер → согласие Google → код на 127.0.0.1 → refresh_token."""
    c = _client(cfg)
    got: dict = {}

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            got.update(urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query))
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write("Готово, окно можно закрыть.".encode())

        def log_message(self, *a):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    redirect = f"http://127.0.0.1:{srv.server_port}"
    state = pysecrets.token_urlsafe(16)
    url = AUTH_URL + "?" + urllib.parse.urlencode({
        "client_id": c["client_id"], "redirect_uri": redirect, "response_type": "code", "scope": SCOPES,
        "access_type": "offline", "prompt": "consent", "state": state})
    log(f"Открываю браузер. Если не открылся:\n{url}")
    webbrowser.open(url)
    t = threading.Thread(target=srv.handle_request)
    t.start()
    t.join(timeout=300)
    srv.server_close()
    if got.get("state", [None])[0] != state or "code" not in got:
        raise PosterError(f"авторизация не завершена: {got.get('error', ['таймаут'])[0]}")
    r = requests.post(TOKEN_URL, data={"code": got["code"][0], "client_id": c["client_id"],
                                       "client_secret": c.get("client_secret", ""), "redirect_uri": redirect,
                                       "grant_type": "authorization_code"}, timeout=30, proxies=cfg.proxies()).json()
    if "refresh_token" not in r:
        raise PosterError(f"Google не выдал refresh_token: {r}")
    secrets.write(cfg, "youtube_token", {"refresh_token": r["refresh_token"]})
    ch = requests.get(f"{API}/channels", params={"part": "snippet", "mine": "true"},
                      headers={"Authorization": f"Bearer {r['access_token']}"}, timeout=30, proxies=cfg.proxies()).json()
    log("канал: " + ", ".join(i["snippet"]["title"] for i in ch.get("items", [])))


def _token(cfg) -> str:
    c, t = _client(cfg), secrets.read(cfg, "youtube_token")
    if not t.get("refresh_token"):
        raise PosterError("YouTube не авторизован: clip-poster auth-youtube")
    r = requests.post(TOKEN_URL, data={"refresh_token": t["refresh_token"], "client_id": c["client_id"],
                                       "client_secret": c.get("client_secret", ""), "grant_type": "refresh_token"},
                      timeout=30, proxies=cfg.proxies()).json()
    if "access_token" not in r:
        raise PosterError(f"YouTube: токен не обновился: {r.get('error_description') or r}")
    return r["access_token"]


def body(meta: dict, publish_at: dt.datetime | None) -> dict:
    """snippet/status ролика из publish.json. publish_at=None — сразу открыто."""
    sh = (meta.get("texts") or {}).get("shorts") or {}
    title = (sh.get("title") or meta["title"])[:95]
    tags = sh.get("hashtags") or meta.get("hashtags") or []
    desc = "\n\n".join(x for x in (sh.get("description") or meta.get("description", ""), " ".join(tags)) if x)
    status = {"selfDeclaredMadeForKids": False, "containsSyntheticMedia": bool(meta.get("ai"))}
    if publish_at:
        status |= {"privacyStatus": "private",
                   "publishAt": publish_at.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
    else:
        status["privacyStatus"] = "public"
    return {"snippet": {"title": title, "description": desc[:4900], "categoryId": CATEGORY,
                        "tags": sh.get("tags") or [h.lstrip("#") for h in tags]}, "status": status}


def upload(cfg, mp4: Path, meta: dict, publish_at: dt.datetime | None) -> dict:
    h = {"Authorization": f"Bearer {_token(cfg)}"}
    size = mp4.stat().st_size
    r = requests.post(UPLOAD, params={"uploadType": "resumable", "part": "snippet,status"},
                      headers=h | {"Content-Type": "application/json; charset=UTF-8",
                                   "X-Upload-Content-Type": "video/mp4", "X-Upload-Content-Length": str(size)},
                      data=json.dumps(body(meta, publish_at)), timeout=60, proxies=cfg.proxies())
    if r.status_code != 200:
        raise PosterError(f"YouTube upload init {r.status_code}: {r.text[:300]}")
    r2 = _send(cfg, r.headers["Location"], h, mp4, size)
    vid = r2.json()["id"]
    return {"video_id": vid, "url": f"https://youtube.com/shorts/{vid}"}


def _next_byte(resp, size: int) -> int | None:
    """Ответ сессии докачки → с какого байта слать дальше; None — файл принят целиком."""
    if resp.status_code in (200, 201):
        return None
    if resp.status_code == 308:
        rng = resp.headers.get("Range", "")  # "bytes=0-12345"
        return int(rng.rsplit("-", 1)[1]) + 1 if rng else 0
    raise PosterError(f"YouTube upload {resp.status_code}: {resp.text[:300]}")


def _send(cfg, session: str, h: dict, mp4: Path, size: int, tries: int = 5):
    """Файл в сессию resumable upload; обрыв связи — спросить, сколько дошло, и докачать в ту же
    запись (иначе в Студии остаётся пустое видео «Processing will begin shortly»)."""
    start, err = 0, None
    for i in range(tries):
        try:
            if i:
                time.sleep(min(60, 5 * 2 ** (i - 1)))
                q = requests.put(session, headers=h | {"Content-Length": "0", "Content-Range": f"bytes */{size}"},
                                 timeout=60, proxies=cfg.proxies())
                start = _next_byte(q, size)
                if start is None:
                    return q
            with open(mp4, "rb") as f:
                f.seek(start)
                hdr = h | {"Content-Type": "video/mp4"}
                if start:
                    hdr["Content-Range"] = f"bytes {start}-{size - 1}/{size}"
                r = requests.put(session, headers=hdr, data=f, timeout=900, proxies=cfg.proxies())
            if _next_byte(r, size) is None:
                return r
            err = PosterError(f"YouTube upload: принято не всё ({r.headers.get('Range')})")
        except requests.RequestException as e:
            err = e
    raise PosterError(f"YouTube upload: обрыв после {tries} попыток докачки: {err}")


def update_snippet(cfg, video_id: str, meta: dict) -> dict:
    """Заголовок/описание/теги уже загруженного видео (статус и publishAt не трогаются)."""
    r = requests.put(f"{API}/videos", params={"part": "snippet"},
                     headers={"Authorization": f"Bearer {_token(cfg)}", "Content-Type": "application/json"},
                     data=json.dumps({"id": video_id, "snippet": body(meta, None)["snippet"]}), timeout=30, proxies=cfg.proxies())
    if r.status_code != 200:
        raise PosterError(f"YouTube videos.update {r.status_code}: {r.text[:300]}")
    return r.json()["snippet"]


def delete(cfg, video_id: str) -> None:
    """Удалить загруженное видео (перезаливка после перемонтажа). Необратимо."""
    r = requests.delete(f"{API}/videos", params={"id": video_id}, headers={"Authorization": f"Bearer {_token(cfg)}"}, timeout=30, proxies=cfg.proxies())
    if r.status_code not in (204, 404):
        raise PosterError(f"YouTube videos.delete {r.status_code}: {r.text[:300]}")


def privacy(cfg, video_id: str) -> str:
    r = requests.get(f"{API}/videos", params={"part": "status", "id": video_id},
                     headers={"Authorization": f"Bearer {_token(cfg)}"}, timeout=30, proxies=cfg.proxies()).json()
    items = r.get("items") or []
    if not items:
        raise PosterError(f"YouTube: видео {video_id} не найдено")
    return items[0]["status"]["privacyStatus"]


def comment(cfg, video_id: str, text: str) -> str:
    """Комментарий от канала под роликом (видео должно быть открыто). Закрепить через API нельзя."""
    r = requests.post(f"{API}/commentThreads", params={"part": "snippet"},
                      headers={"Authorization": f"Bearer {_token(cfg)}"},
                      json={"snippet": {"videoId": video_id,
                                        "topLevelComment": {"snippet": {"textOriginal": text[:9900]}}}}, timeout=30, proxies=cfg.proxies())
    if r.status_code != 200:
        raise PosterError(f"YouTube comment {r.status_code}: {r.text[:300]}")
    return r.json()["id"]

