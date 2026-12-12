"""Direct messages between roles, and questions that wait for the Pope.

.conclave/messages.json holds a list of:
  {id, kind: "tell" | "ask", from, to, text, at, acked, delivered, answer, answered_by, answered_at[, recommend]}

A `tell` is put into the recipient's next session prompt and stays in `conclave status` until the
recipient runs `conclave ack <id>`. An `ask` is open until `conclave answer <id> "..."`; the answer is
then delivered to the asker the same way.
"""

from __future__ import annotations

import json
import os

from conclave.config import Config, ConfigError
from conclave.workspace import board_lock, utcnow


def _path(cfg: Config):
    return cfg.workdir / "messages.json"


def _read(cfg: Config) -> list[dict]:
    try:
        return json.loads(_path(cfg).read_text())
    except (OSError, ValueError):
        return []


def _write(cfg: Config, items: list[dict]) -> None:
    tmp = _path(cfg).with_suffix(".tmp")
    tmp.write_text(json.dumps(items, indent=1))
    os.replace(tmp, _path(cfg))


def all_(cfg: Config) -> list[dict]:
    with board_lock(cfg):
        return _read(cfg)


def add(cfg: Config, kind: str, sender: str, to: str, text: str, recommend: str = "") -> dict:
    with board_lock(cfg):
        items = _read(cfg)
        m = {"id": max([i["id"] for i in items], default=0) + 1, "kind": kind, "from": sender, "to": to,
             "text": " ".join(text.split()), "at": utcnow(), "acked": False, "delivered": None,
             "answer": None, "answered_by": None, "answered_at": None}
        if recommend:  # an ask may carry what the asker would do, so the human can answer "yes"
            m["recommend"] = " ".join(recommend.split())
        items.append(m)
        _write(cfg, items)
        return m


def _change(cfg: Config, id_: int, fn) -> dict:
    with board_lock(cfg):
        items = _read(cfg)
        for m in items:
            if m["id"] == id_:
                fn(m)
                _write(cfg, items)
                return m
    raise ConfigError(f"no message #{id_} (see `conclave asks --all`)")


def answer(cfg: Config, id_: int, text: str, by: str) -> dict:
    def fn(m: dict) -> None:
        if m["kind"] != "ask":
            raise ConfigError(f"#{id_} is a message, not a question: nothing to answer")
        m.update(answer=" ".join(text.split()), answered_by=by, answered_at=utcnow(), delivered=None, acked=False)
    return _change(cfg, id_, fn)


def ack(cfg: Config, id_: int) -> dict:
    return _change(cfg, id_, lambda m: m.update(acked=True))


def mark_delivered(cfg: Config, ids: list[int], session: int) -> None:
    if not ids:
        return
    with board_lock(cfg):
        items = _read(cfg)
        for m in items:
            if m["id"] in ids:
                m["delivered"] = session
        _write(cfg, items)


def inbox(items: list[dict], name: str) -> list[dict]:
    """What `name` still has to read: tells sent to it, and answers to its own questions."""
    return [m for m in items if not m["acked"] and (
        (m["kind"] == "tell" and m["to"] in (name, "all") and m["from"] != name)
        or (m["kind"] == "ask" and m["from"] == name and m["answer"] is not None))]


def open_asks(items: list[dict]) -> list[dict]:
    return [m for m in items if m["kind"] == "ask" and m["answer"] is None]


def render(m: dict) -> str:
    if m["kind"] == "ask":
        return f"#{m['id']} answer from {m['answered_by']} to your question \"{m['text']}\": {m['answer']}"
    return f"#{m['id']} from {m['from']}: {m['text']}"
