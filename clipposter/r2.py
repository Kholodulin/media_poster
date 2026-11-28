"""Cloudflare R2 (S3 API, подпись SigV4 без boto3): Instagram забирает видео по публичной ссылке.

data/secrets/r2.json: endpoint, bucket, access_key_id, secret_access_key, public_url (r2.dev).
Файл кладётся перед публикацией и удаляется после.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import urllib.parse
from pathlib import Path

import requests

from . import PosterError, secrets

REGION = "auto"


def _conf(cfg) -> dict:
    c = secrets.read(cfg, "r2")
    if not all(c.get(k) for k in ("endpoint", "bucket", "access_key_id", "secret_access_key", "public_url")):
        raise PosterError(f"нет ключей R2 в {secrets.path(cfg, 'r2')}")
    return c


def _hmac(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode(), hashlib.sha256).digest()


def sign(c: dict, method: str, key: str, payload_hash: str, now: dt.datetime, extra: dict | None = None) -> dict:
    """Заголовки SigV4 для запроса к объекту key."""
    host = urllib.parse.urlparse(c["endpoint"]).netloc
    path = "/" + c["bucket"] + "/" + urllib.parse.quote(key)
    amz, day = now.strftime("%Y%m%dT%H%M%SZ"), now.strftime("%Y%m%d")
    headers = {"host": host, "x-amz-content-sha256": payload_hash, "x-amz-date": amz} | (extra or {})
    names = sorted(headers)
    canon = "\n".join([method, path, "", "".join(f"{n}:{headers[n]}\n" for n in names), ";".join(names),
                       payload_hash])
    scope = f"{day}/{REGION}/s3/aws4_request"
    to_sign = "\n".join(["AWS4-HMAC-SHA256", amz, scope, hashlib.sha256(canon.encode()).hexdigest()])
    k = _hmac(_hmac(_hmac(_hmac(("AWS4" + c["secret_access_key"]).encode(), day), REGION), "s3"), "aws4_request")
    sig = hmac.new(k, to_sign.encode(), hashlib.sha256).hexdigest()
    headers["Authorization"] = (f"AWS4-HMAC-SHA256 Credential={c['access_key_id']}/{scope}, "
                                f"SignedHeaders={';'.join(names)}, Signature={sig}")
    headers.pop("host")
    return headers


def _url(c: dict, key: str) -> str:
    return f"{c['endpoint']}/{c['bucket']}/{urllib.parse.quote(key)}"


def put(cfg, path: Path, key: str) -> str:
    """Загрузить файл, вернуть публичную ссылку."""
    c = _conf(cfg)
    data = path.read_bytes()
    h = sign(c, "PUT", key, hashlib.sha256(data).hexdigest(), dt.datetime.now(dt.timezone.utc),
             {"content-type": "video/mp4"})
    r = requests.put(_url(c, key), data=data, headers=h, timeout=600)
    if r.status_code != 200:
        raise PosterError(f"R2 put {r.status_code}: {r.text[:300]}")
    return f"{c['public_url'].rstrip('/')}/{urllib.parse.quote(key)}"


def delete(cfg, key: str) -> None:
    c = _conf(cfg)
    h = sign(c, "DELETE", key, hashlib.sha256(b"").hexdigest(), dt.datetime.now(dt.timezone.utc))
    r = requests.delete(_url(c, key), headers=h, timeout=60)
    if r.status_code not in (200, 204):
        raise PosterError(f"R2 delete {r.status_code}: {r.text[:300]}")
