"""What each Cardinal's sessions cost, and the budgets that pause a lane.

.conclave/spend.jsonl      one line per finished session, appended by that lane's loop:
                           {at, lane, session, runner, model, usd, tokens, detail, log}
                           and one per Devil called in a round, with role = "devil"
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

from conclave import notify, registry, runners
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


def record_devil(cfg: Config, d: Member, round_file: str, use: dict) -> dict:
    """Appends what one Devil's answer cost. It counts toward the team's total and the team's cap."""
    row = {"at": utcnow(), "lane": d.name, "role": "devil", "session": round_file, "runner": d.runner, "model": d.model,
           "usd": use["usd"], "tokens": use["tokens"], "detail": use["detail"], "log": round_file}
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
    """{"team": total, "lanes": {name: total}, "devils": total}. `team` is everything: every Cardinal session and
    every Devil's answer. `lanes` has every lane in the ledger or in conclave.toml."""
    every = entries(cfg)
    devils = [r for r in every if r.get("role") == "devil"]
    rows = [r for r in every if r.get("role") != "devil"]
    names = dict.fromkeys([c.name for c in cfg.cardinals] + [r["lane"] for r in rows])
    return {"team": total(every), "lanes": {n: total([r for r in rows if r["lane"] == n]) for n in names},
            "devils": total(devils)}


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


def enforce(cfg: Config, name: str | None) -> str | None:
    """Checks lane `name`'s budget and the team's (only the team's when name is None: a Devils round). At a limit it sets the stop flag (the lane's, or the team's)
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


# ---------------------------------------------------------------- money spent outside Cardinal sessions

def ledger_add(cfg: Config, provider: str, amount: float, owner: str, job: str | None, note: str, by: str) -> dict:
    """Records money spent with a provider (GPU hours, another person's account). With a job id the entry
    replaces the earlier one for that job, so reporting a job twice corrects it and never counts it twice."""
    provider, owner = provider.lower(), owner.lower()

    def fn(d: dict) -> dict:
        rows = d.setdefault("entries", [])
        old = next((r for r in rows if job and r["job"] == job and r["provider"] == provider and r["owner"] == owner), None)
        row = {"provider": provider, "owner": owner, "usd": amount, "job": job, "note": " ".join(note.split()),
               "by": by, "at": utcnow(), "replaced": old["usd"] if old else None}
        if old:
            rows[rows.index(old)] = row
        else:
            rows.append(row)
        return row
    row = registry.change(cfg, "ledger", fn)
    _ledger_warn(cfg, provider, owner)
    return row


def _cap(cfg: Config, provider: str, owner: str) -> float:
    return cfg.caps.get(f"{provider}:{owner}") or (cfg.caps.get(provider, 0) if owner == "us" else 0)


def ledger(cfg: Config) -> list[dict]:
    """One row per provider and owner: {provider, owner, usd, cap, left, entries}. Caps are opt-in ([caps])."""
    rows = registry.read(cfg, "ledger").get("entries", [])
    keys = dict.fromkeys([(r["provider"], r["owner"]) for r in rows]
                         + [tuple(k.split(":", 1)) if ":" in k else (k, "us") for k in cfg.caps])
    out = []
    for provider, owner in keys:
        mine = [r for r in rows if (r["provider"], r["owner"]) == (provider, owner)]
        usd, cap = round(sum(r["usd"] for r in mine), 2), _cap(cfg, provider, owner)
        out.append({"provider": provider, "owner": owner, "usd": usd, "cap": cap or None,
                    "left": round(cap - usd, 2) if cap else None, "entries": len(mine)})
    return out


def ledger_text(row: dict) -> str:
    s = f"{row['provider']} ({row['owner']}): {money(row['usd'])}"
    if row["cap"]:
        s += f" of {money(row['cap'])}, " + (f"{money(row['left'])} left" if row["left"] >= 0 else
                                               f"{money(-row['left'])} OVER")
    return s


def _ledger_warn(cfg: Config, provider: str, owner: str) -> None:
    """Tells the Pope once when a provider's cap is nearly used, and once when it is passed. A cap on outside
    spend cannot stop anything by itself: it is there so nobody has to keep the sum in their head."""
    row = next((r for r in ledger(cfg) if (r["provider"], r["owner"]) == (provider, owner)), None)
    if not row or not row["cap"]:
        return
    level = "over" if row["usd"] >= row["cap"] else "near" if cfg.budget_warn_at and row["usd"] >= row["cap"] * cfg.budget_warn_at else None
    if not level:
        return
    key = f"{provider}:{owner}:{row['cap']}"

    def fn(d: dict) -> bool:
        had = d.setdefault("warned", {})
        if had.get(key) == level or (had.get(key) == "over" and level == "near"):
            return False
        had[key] = level
        return True
    if registry.change(cfg, "ledger", fn):
        notify.ping(cfg, ("cap passed: " if level == "over" else "cap nearly used: ") + ledger_text(row), "conclave")
