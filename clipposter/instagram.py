"""Instagram Reels через Instagram API с входом через Facebook (Graph API, requests).

data/secrets/instagram_app.json — {app_id, app_secret} приложения Meta;
data/secrets/instagram_token.json — после `clip-poster auth-instagram`: токен страницы (бессрочный) и ig_id.
Видео Instagram забирает по ссылке — reels.mp4 на время публикации лежит в R2 (r2.py).
"""
from __future__ import annotations

import http.server
import secrets as pysecrets
import threading
import time
import urllib.parse
import webbrowser
from pathlib import Path

import requests

from . import PosterError, r2, secrets

GRAPH = "https://graph.facebook.com/v24.0"
DIALOG = "https://www.facebook.com/v24.0/dialog/oauth"
REDIRECT = "http://localhost:8765/"          # добавить в Facebook Login → Valid OAuth Redirect URIs
SCOPES = "instagram_basic,instagram_content_publish,instagram_manage_comments,pages_show_list,pages_read_engagement,business_management"
CAPTION_MAX = 2200


def _api(method: str, path: str, **params) -> dict:
    r = requests.request(method, f"{GRAPH}/{path}", params=params, timeout=60)
    data = r.json()
    if "error" in data:
        e = data["error"]
        raise PosterError(f"Instagram {path}: {e.get('message')} ({e.get('code')}/{e.get('error_subcode')})")
    return data


def _app(cfg) -> dict:
    a = secrets.read(cfg, "instagram_app")
    if not a.get("app_id") or not a.get("app_secret"):
        raise PosterError(f"нет {secrets.path(cfg, 'instagram_app')}")
    return a


def auth(cfg, log=print) -> None:
    """Вход через Facebook → долгий токен пользователя → токен страницы со связанным Instagram."""
    a = _app(cfg)
    got: dict = {}

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            got.update(urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query))
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write("Готово, окно можно закрыть.".encode())

        def log_message(self, *args):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 8765), H)
    state = pysecrets.token_urlsafe(16)
    url = DIALOG + "?" + urllib.parse.urlencode({"client_id": a["app_id"], "redirect_uri": REDIRECT, "state": state,
                                                 "scope": SCOPES, "response_type": "code"})
    log(f"Открываю браузер. Если не открылся:\n{url}")
    webbrowser.open(url)
    t = threading.Thread(target=srv.handle_request)
    t.start()
    t.join(timeout=300)
    srv.server_close()
    if got.get("state", [None])[0] != state or "code" not in got:
        raise PosterError(f"вход не завершён: {got.get('error_description', got.get('error', ['таймаут']))[0]}")
    short = _api("GET", "oauth/access_token", client_id=a["app_id"], client_secret=a["app_secret"],
                 redirect_uri=REDIRECT, code=got["code"][0])["access_token"]
    long = _api("GET", "oauth/access_token", grant_type="fb_exchange_token", client_id=a["app_id"],
                client_secret=a["app_secret"], fb_exchange_token=short)["access_token"]
    pages = _api("GET", "me/accounts", access_token=long,
                 fields="name,access_token,instagram_business_account{id,username}")["data"]
    if not pages:
        # страница в бизнес-портфолио (Meta Business Suite) в me/accounts не видна
        fields = "name,access_token,instagram_business_account{id,username}"
        for b in _api("GET", "me/businesses", access_token=long, fields="name")["data"]:
            for edge in ("owned_pages", "client_pages"):
                pages += _api("GET", f"{b['id']}/{edge}", access_token=long, fields=fields).get("data", [])
    linked = [p for p in pages if p.get("instagram_business_account") and p.get("access_token")]
    if not linked:
        me = _api("GET", "me", access_token=long, fields="name")
        perms = _api("GET", "me/permissions", access_token=long)["data"]
        log(f"вход как {me.get('name')}; разрешения: "
            + ", ".join(f"{p['permission']}={p['status']}" for p in perms))
        dbg = _api("GET", "debug_token", input_token=long,
                   access_token=f"{a['app_id']}|{a['app_secret']}")["data"]
        log("доступ к объектам: " + "; ".join(f"{g['scope']}→{g.get('target_ids', 'все')}"
                                              for g in dbg.get("granular_scopes", [])))
        raise PosterError("ни у одной страницы нет связанного Instagram (или страница не выбрана при входе): "
                          + ", ".join(p["name"] for p in pages))
    for p in linked:
        log(f"страница «{p['name']}» → @{p['instagram_business_account'].get('username')}")
    p = linked[0]
    secrets.write(cfg, "instagram_token", {"page": p["name"], "page_token": p["access_token"],
                                           "ig_id": p["instagram_business_account"]["id"],
                                           "username": p["instagram_business_account"].get("username")})
    log(f"сохранено: @{p['instagram_business_account'].get('username')}")


def _tok(cfg) -> dict:
    t = secrets.read(cfg, "instagram_token")
    if not t.get("page_token"):
        raise PosterError("Instagram не авторизован: clip-poster auth-instagram")
    return t


def caption(meta: dict) -> str:
    if rl := (meta.get("texts") or {}).get("reels"):          # длинная подпись (factory/seo.py): читают — ролик крутится
        return "\n\n".join((rl["caption"], " ".join(rl["hashtags"])))[:CAPTION_MAX]
    return "\n\n".join(x for x in (meta["title"], meta.get("description", ""),
                                   " ".join(meta.get("hashtags") or [])) if x)[:CAPTION_MAX]


def publish(cfg, mp4: Path, meta: dict, key: str, log=print) -> dict:
    """reels.mp4 → R2 → контейнер REELS → ожидание обработки → публикация → permalink. Файл в R2 удаляется."""
    t = _tok(cfg)
    url = r2.put(cfg, mp4, key)
    try:
        c = _api("POST", f"{t['ig_id']}/media", access_token=t["page_token"], media_type="REELS", video_url=url,
                 caption=caption(meta), share_to_feed="true")["id"]
        for _ in range(60):                         # обработка обычно 20–90 с
            st = _api("GET", c, access_token=t["page_token"], fields="status_code,status")
            if st.get("status_code") == "FINISHED":
                break
            if st.get("status_code") in ("ERROR", "EXPIRED"):
                raise PosterError(f"Instagram не принял видео: {st.get('status')}")
            time.sleep(10)
        else:
            raise PosterError("Instagram: обработка видео дольше 10 минут")
        mid = _api("POST", f"{t['ig_id']}/media_publish", access_token=t["page_token"], creation_id=c)["id"]
        link = _api("GET", mid, access_token=t["page_token"], fields="permalink")["permalink"]
    finally:
        try:
            r2.delete(cfg, key)
        except PosterError as e:
            log(f"R2: файл не удалён: {e}")
    return {"media_id": mid, "url": link}


def comment(cfg, media_id: str, text: str) -> str:
    t = _tok(cfg)
    return _api("POST", f"{media_id}/comments", access_token=t["page_token"], message=text)["id"]
