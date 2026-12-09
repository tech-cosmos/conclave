"""What each Cardinal's sessions cost, and the budgets that pause a lane.

.conclave/spend.jsonl      one line per finished session, appended by that lane's loop:
                           {at, lane, session, runner, model, usd, tokens, detail, log}
.conclave/run/budget.json  the warnings and pauses already announced, so each reaches the Pope once

`usd` and `tokens` are what the runner itself printed (`runners.usage`). A runner that prints neither leaves
both null: that session's cost is unknown, and it is shown as unknown, never as zero. Totals are always summed
from the file, so they survive loop restarts and count lanes that were retired or renamed since.

A budget that is reached pauses with the ordinary stop flags (`STOP-<name>` for a lane, `STOP` for the team),
so the running session finishes and no new one starts. The flag holds the reason for `conclave status`.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from conclave import notify, runners
from conclave.config import Config, Member
from conclave.workspace import board_lock, utcnow

FLAG_PREFIX = "budget: "


def ledger_path(cfg: Config) -> Path:
    return cfg.workdir / "spend.jsonl"


def _seen_path(cfg: Config) -> Path:
    return cfg.workdir / "run" / "budget.json"


def record(cfg: Config, m: Member, session: int, log: Path) -> dict:
    """Reads what session `session` of `m` cost from its log and appends it to the ledger. Returns the entry."""
    use = runners.usage(m, log)
    row = {"at": utcnow(), "lane": m.name, "session": session, "runner": m.runner, "model": m.model,
           "usd": use["usd"], "tokens": use["tokens"], "detail": use["detail"], "log": log.name}
    with board_lock(cfg):
        with open(ledger_path(cfg), "a") as f:
            f.write(json.dumps(row) + "\n")
    return row


def entries(cfg: Config) -> list[dict]:
    try:
        with board_lock(cfg):
            lines = ledger_path(cfg).read_text().splitlines()
    except OSError:
        return []
    out = []
    for ln in lines:
        try:
            row = json.loads(ln)
        except ValueError:
            continue  # a torn line must not hide the rest
        if isinstance(row, dict) and row.get("lane"):
            out.append(row)
    return out


def total(rows: list[dict]) -> dict:
    """usd / tokens are sums over the sessions that reported them, or None if none did."""
    usd = [r["usd"] for r in rows if r.get("usd") is not None]
    tokens = [r["tokens"] for r in rows if r.get("tokens") is not None]
    return {
        "usd": round(sum(usd), 6) if usd else None, "tokens": sum(tokens) if tokens else None,
        "sessions": len(rows), "no_usd_sessions": len(rows) - len(usd),
        "unknown_sessions": sum(r.get("usd") is None and r.get("tokens") is None for r in rows),
    }


def summary(cfg: Config) -> dict:
    """{"team": total, "lanes": {name: total}} for every lane in the ledger or in conclave.toml."""
    rows = entries(cfg)
    names = dict.fromkeys([c.name for c in cfg.cardinals] + [r["lane"] for r in rows])
    return {"team": total(rows), "lanes": {n: total([r for r in rows if r["lane"] == n]) for n in names}}


def money(v: float) -> str:
    return f"${v:,.2f}"


def count(n: float) -> str:
    n = int(n)
    if n >= 10_000_000:
        return f"{n / 1e6:.0f}M"
    if n >= 1_000_000:
        return f"{n / 1e6:.1f}M"
    if n >= 10_000:
        return f"{n / 1e3:.0f}k"
    return f"{n:,}"


def _amount(unit: str, v: float) -> str:
    return money(v) if unit == "usd" else f"{count(v)} tokens"


def describe(t: dict, budget_usd: float = 0, budget_tokens: int = 0) -> str:
    """One phrase for a total: "$12.40 of $15.00 (83%)", "38k tokens, no USD reported", "unknown (...)"."""
    def of(unit: str, spent: float, limit: float) -> str:
        return _amount(unit, spent) + (f" of {_amount(unit, limit)} ({spent / limit:.0%})" if limit else "")

    if not t["sessions"]:
        limits = [_amount(u, v) for u, v in (("usd", budget_usd), ("tokens", budget_tokens)) if v]
        return "no sessions recorded yet" + (f" (budget {', '.join(limits)})" if limits else "")
    parts = []
    if t["usd"] is not None:
        parts.append(of("usd", t["usd"], budget_usd))
    if t["tokens"] is not None and (t["usd"] is None or budget_tokens):
        parts.append(of("tokens", t["tokens"], budget_tokens))
    if t["usd"] is None:
        if t["tokens"] is None:
            parts.append(f"unknown ({t['sessions']} session(s); the runner does not report what it spends)")
        else:
            parts.append("no USD reported")
        if budget_usd:
            parts.append(f"the {money(budget_usd)} budget cannot be checked")
    elif t["no_usd_sessions"]:
        parts.append(f"plus {t['no_usd_sessions']} session(s) with no USD figure")
    return ", ".join(parts)


def checks(cfg: Config, name: str | None, s: dict) -> list[tuple[str, str, float | None, float]]:
    """(scope, unit, spent, limit) for every budget that is set. scope is a lane's name or "team"."""
    out = []
    m = next((c for c in cfg.cardinals if c.name == name), None)
    if m:
        t = s["lanes"][name]
        out += [(name, "usd", t["usd"], m.budget_usd), (name, "tokens", t["tokens"], m.budget_tokens)]
    out += [("team", "usd", s["team"]["usd"], cfg.budget_usd), ("team", "tokens", s["team"]["tokens"], cfg.budget_tokens)]
    return [c for c in out if c[3]]


def _key(scope: str, unit: str) -> str:
    return ("" if scope == "team" else "the lane's ") + ("budget_usd" if unit == "usd" else "budget_tokens")


def enforce(cfg: Config, name: str) -> str | None:
    """Checks lane `name`'s budget and the team's. At a limit it sets the stop flag (the lane's, or the team's)
    and returns the reason; at the warning mark it only tells the Pope. Each event is announced once per limit,
    on the board (Pings) and through `[pope] notify`."""
    s = summary(cfg)
    reason, announce = None, []
    with board_lock(cfg):
        try:
            seen = json.loads(_seen_path(cfg).read_text())
        except (OSError, ValueError):
            seen = {}
        for scope, unit, spent, limit in checks(cfg, name, s):
            if spent is None:
                continue
            team = scope == "team"
            who = "the Conclave" if team else scope
            had = seen.setdefault(f"{scope}:{unit}", {})
            if spent >= limit:
                text = f"{who} reached its budget: {_amount(unit, spent)} of {_amount(unit, limit)}"
                (cfg.workdir / ("STOP" if team else f"STOP-{scope}")).write_text(FLAG_PREFIX + text + "\n")
                reason = reason or text
                if had.get("paused") != limit:
                    had["paused"] = limit
                    announce.append(
                        f"budget reached, {'every lane' if team else scope} is paused: {text}. Running sessions "
                        f"finish; no new one starts. To go on, the Pope raises {_key(scope, unit)} in conclave.toml, "
                        f"then `conclave start{'' if team else ' ' + scope}`.")
            elif cfg.budget_warn_at and spent >= limit * cfg.budget_warn_at and had.get("warned") != limit:
                had["warned"] = limit
                announce.append(
                    f"budget warning: {who} has used {_amount(unit, spent)} of {_amount(unit, limit)} "
                    f"({spent / limit:.0%}). {'Every lane' if team else 'It'} is paused at the limit.")
        if announce:
            _seen_path(cfg).parent.mkdir(parents=True, exist_ok=True)
            tmp = _seen_path(cfg).with_suffix(".tmp")
            tmp.write_text(json.dumps(seen))
            os.replace(tmp, _seen_path(cfg))
    for msg in announce:  # outside the lock: a ping posts to the board, which takes it again
        notify.ping(cfg, msg, "conclave")
    return reason


def pause_reason(cfg: Config, name: str) -> str:
    """Why lane `name` is paused, if a budget did it (its own flag first, then the team's)."""
    for flag in (cfg.workdir / f"STOP-{name}", cfg.workdir / "STOP"):
        try:
            text = flag.read_text().strip()
        except OSError:
            continue
        if text.startswith(FLAG_PREFIX):
            return text
    return ""


def prompt_line(cfg: Config, name: str) -> str:
    """What a Cardinal is told about money at the start of a session (nothing if no budget applies to it)."""
    s = summary(cfg)
    parts = []
    for scope, unit, spent, limit in checks(cfg, name, s):
        if spent is None and not (s["team"] if scope == "team" else s["lanes"][scope])["sessions"]:
            spent = 0  # nothing has run yet: that is a real zero, not an unknown
        parts.append(f"{'the whole team' if scope == 'team' else 'your lane'} has used "
                     + (f"{_amount(unit, spent)} of {_amount(unit, limit)}" if spent is not None else
                        f"an unknown part of {_amount(unit, limit)} (its runner does not report it)"))
    if not parts:
        return ""
    return (f"Budget: {'; '.join(parts)}. When a budget is reached your loop starts no new session until the Pope "
            "raises it, so end every session with STATE and notes complete, and do not spend on work your lane "
            "does not need. Raising a budget is the Pope's decision alone (`conclave ask`).\n")
