"""`conclave wait`: a lane says what it is waiting for, and its loop sleeps until that holds.

Without this a lane that waits on a long job wakes every back-off period, finds nothing and exits.
The wait is written to .conclave/run/<name>.wait.json by the agent's last command of the session;
the loop reads it once the session ends. The first condition that holds wakes the lane. A message
for the lane, a new Pope's decision, `conclave start <name>` and the maximum always wake it too.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from conclave import jobs, messages, registry
from conclave.config import Config, ConfigError
from conclave.workspace import board_entries, board_section, utcnow

DUR_RE = re.compile(r"^(?:(\d+)d)?(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?$")


def parse_duration(s: str) -> int:
    """'45m', '2h', '1h30m', '90s', '2d'; a bare number is minutes."""
    s = s.strip().lower()
    if s.isdigit():
        return int(s) * 60
    m = DUR_RE.match(s)
    if not m or not any(m.groups()):
        raise ConfigError(f"not a duration: {s!r} (use e.g. 45m, 2h, 1h30m)")
    d, h, mi, sec = (int(g or 0) for g in m.groups())
    return d * 86400 + h * 3600 + mi * 60 + sec


def parse_time(s: str, past: bool = False) -> float:
    """A duration from now (back from now if `past`), 'HH:MM' (UTC) or an ISO time. Returns epoch seconds."""
    s = s.strip()
    now = datetime.now(timezone.utc)
    if re.match(r"^\d\d?:\d\d$", s):
        h, m = map(int, s.split(":"))
        t = now.replace(hour=h, minute=m, second=0, microsecond=0)
        if past and t > now:
            t -= timedelta(days=1)
        elif not past and t <= now:
            t += timedelta(days=1)
        return t.timestamp()
    if re.match(r"^\d{4}-\d\d-\d\d", s):
        try:
            t = datetime.fromisoformat(s.replace("Z", "+00:00"))
        except ValueError as e:
            raise ConfigError(f"not a time: {s!r}") from e
        return (t if t.tzinfo else t.replace(tzinfo=timezone.utc)).timestamp()
    d = parse_duration(s)
    return time.time() - d if past else time.time() + d


def stamp(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%MZ")


def lock_file(cfg: Config, lock: str) -> Path:
    return Path(os.environ.get("CONCLAVE_LOCK_DIR") or cfg.workdir / "run") / f"{lock}.lock"


def lock_is_free(cfg: Config, lock: str) -> bool:
    p = lock_file(cfg, lock)
    if not p.exists():
        return True
    with open(p, "a") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return False
        fcntl.flock(f, fcntl.LOCK_UN)
    return True


def path(cfg: Config, name: str) -> Path:
    return cfg.workdir / "run" / f"{name}.wait.json"


def register(cfg: Config, name: str, *, files: list[str] = (), board: str | None = None,
             lock_free: str | None = None, until: float | None = None, answer: int | None = None,
             max_s: int | None = None, job: int | None = None, gate: str | None = None) -> dict:
    if board:
        try:
            re.compile(board)
        except re.error as e:
            raise ConfigError(f"--board-line {board!r} is not a regular expression: {e}") from e
    if job:
        jobs.get(cfg, job)
    if gate and gate not in registry.read(cfg, "gates").get("gates", {}):
        raise ConfigError(f"no gate {gate!r}")
    if not (files or board or lock_free or until or answer or job or gate):
        raise ConfigError("wait for what? Give --file, --board-line, --lock-free, --until, --answer, --job or --gate.")
    cap = cfg.loop.max_wait_min * 60
    now = time.time()
    w = {"registered": now, "since": utcnow(), "files": [str(Path(f).expanduser().resolve()) for f in files],
         "board": board, "lock_free": lock_free, "until": until, "answer": answer, "job": job, "gate": gate,
         "gate_results": _gate_results(cfg, gate) if gate else 0,
         "deadline": now + min(max_s or cap, cap), "decisions": decisions_count(cfg),
         "known": [e["id"] for e in board_entries(cfg)] if board else []}  # only lines posted from now on count
    path(cfg, name).parent.mkdir(parents=True, exist_ok=True)
    path(cfg, name).write_text(json.dumps(w))
    return w


def read(cfg: Config, name: str) -> dict | None:
    try:
        return json.loads(path(cfg, name).read_text())
    except (OSError, ValueError):
        return None


def clear(cfg: Config, name: str) -> None:
    path(cfg, name).unlink(missing_ok=True)


def describe(w: dict) -> str:
    parts = [f"file {f}" for f in w.get("files", [])]
    if w.get("board"):
        parts.append(f"a board line matching /{w['board']}/")
    if w.get("lock_free"):
        parts.append(f"lock {w['lock_free']} to be free")
    if w.get("answer"):
        parts.append(f"an answer to question #{w['answer']}")
    if w.get("job"):
        parts.append(f"job #{w['job']} to finish")
    if w.get("gate"):
        parts.append(f"a new result for gate {w['gate']}")
    if w.get("until"):
        parts.append(f"{stamp(w['until'])}")
    return " or ".join(parts) or "nothing"


def _gate_results(cfg: Config, gate: str) -> int:
    return len(registry.read(cfg, "gates").get("gates", {}).get(gate, {}).get("results", []))


def decisions_count(cfg: Config) -> int:
    """Lines that steer everyone: the Pope's decisions and the operator's channel. A new one ends any sleep."""
    return len(board_section(cfg, "Pope's decisions")) + len(board_section(cfg, "Operator"))


def nudge(cfg: Config, name: str, decisions: int) -> str | None:
    """Things that end any sleep early: something new the lane has to read."""
    if any(m["delivered"] is None for m in messages.inbox(messages.all_(cfg), name)):
        return "a message arrived"
    if decisions_count(cfg) > decisions:
        return "a new decision from the Pope or the operator"
    return None


def check(cfg: Config, name: str, w: dict) -> str | None:
    """Why the lane should wake now, or None to keep sleeping."""
    now = time.time()
    if now >= w["deadline"]:
        return "the maximum wait passed"
    if w.get("until") and now >= w["until"]:
        return "the time came"
    for f in w.get("files", []):
        if os.path.exists(f):
            return f"{f} exists"
    if w.get("lock_free") and lock_is_free(cfg, w["lock_free"]):
        return f"lock {w['lock_free']} is free"
    if w.get("answer"):
        if any(m["id"] == w["answer"] and m["answer"] is not None for m in messages.all_(cfg)):
            return f"question #{w['answer']} was answered"
    if w.get("job"):
        state = next((j["state"] for j in jobs.all_(cfg) if j["id"] == w["job"]), "gone")
        if state not in jobs.OPEN:
            return f"job #{w['job']} is {state}"
    if w.get("gate") and _gate_results(cfg, w["gate"]) > w.get("gate_results", 0):
        return f"gate {w['gate']} has a new result"
    if w.get("board"):
        rx, known = re.compile(w["board"]), set(w.get("known", []))
        for e in board_entries(cfg):
            if e["from"] != name and e["id"] not in known and rx.search(e["raw"]):
                return f"board line matched /{w['board']}/"
    return nudge(cfg, name, w.get("decisions", 0))
