"""Small JSON stores in .conclave/ for what belongs to the project, not to a chat session:
gates.json, slots.json, peers.json, jobs.json, ledger.json. Every change is made under the board lock."""

from __future__ import annotations

import json
import os

from conclave.config import Config
from conclave.workspace import board_lock


def _path(cfg: Config, name: str):
    return cfg.workdir / f"{name}.json"


def _read(cfg: Config, name: str) -> dict:
    try:
        d = json.loads(_path(cfg, name).read_text())
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def read(cfg: Config, name: str) -> dict:
    with board_lock(cfg):
        return _read(cfg, name)


def change(cfg: Config, name: str, fn):
    """Runs fn(data) under the lock, saves data, returns what fn returned. fn may raise to change nothing."""
    with board_lock(cfg):
        data = _read(cfg, name)
        out = fn(data)
        tmp = _path(cfg, name).with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=1))
        os.replace(tmp, _path(cfg, name))
        return out
