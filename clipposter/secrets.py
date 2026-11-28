"""Ключи площадок: data/secrets/<имя>.json (никому не пересылать)."""
from __future__ import annotations

import json
import os
from pathlib import Path


def path(cfg, name: str) -> Path:
    return cfg.poster_dir / "secrets" / f"{name}.json"


def read(cfg, name: str) -> dict:
    f = path(cfg, name)
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}


def write(cfg, name: str, data: dict) -> None:
    f = path(cfg, name)
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    try:
        os.chmod(f, 0o600)
    except OSError:
        pass
