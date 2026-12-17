"""The operator's seat: what a steering session needs to hand over to the next one.

The operator (a person, or an AI session steering for the Pope from a laptop) runs out of context, gets
restarted, or moves between models. Everything it needs lives here, in the project, not in a chat:

.conclave/operator.json
  notes       fixed sections: Hard limits, Decided by the human, Entries of record, Notes
              (questions for the human are `conclave ask`s, so "Waiting on the human" is the ask queue)
  schedules   name -> a recurring prompt (cron), a one-shot reminder (at), or a watcher (a command to keep running)
  handoffs    every handover and resume, with the model and the outgoing session's judgement
.conclave/approvals.json
  name -> what the human approved, by whom, its scope, budget (and what was used), expiry, and every change
.conclave/OPERATOR.md   the readable state file, rewritten after every change (`conclave operator` prints it)
.conclave/HANDOFF.md    written by `conclave handoff` from live state, so it cannot go stale
"""

from __future__ import annotations

import re
import time

from conclave import gates, messages, notify, registry, spend, waits
from conclave.config import NAME_RE, Config, ConfigError
from conclave.workspace import board_entries, board_post, git, utcnow

SECTIONS = ["Hard limits", "Decided by the human", "Entries of record", "Notes"]
SECTION_ALIASES = {"limits": "Hard limits", "limit": "Hard limits", "hard": "Hard limits",
                   "decided": "Decided by the human", "decisions": "Decided by the human",
                   "entries": "Entries of record", "entry": "Entries of record", "claims": "Entries of record",
                   "notes": "Notes", "note": "Notes"}
CRON_FIELD = re.compile(r"^[\d*/,\-]+$")


def section_of(s: str) -> str:
    k = s.strip().lower()
    for sec in SECTIONS:
        if k == sec.lower():
            return sec
    if k in SECTION_ALIASES:
        return SECTION_ALIASES[k]
    raise ConfigError(f"no operator section {s!r}. Sections: limits, decided, entries, notes. A question for the "
                      "human is `conclave ask \"...\" --recommend \"...\" --as operator` (it is their queue).")


def data(cfg: Config) -> dict:
    return registry.read(cfg, "operator")


# ---------------------------------------------------------------- notes

def note(cfg: Config, section: str, text: str, by: str) -> dict:
    sec = section_of(section)
    text = " ".join(text.split())
    if not text:
        raise ConfigError("the note is empty")

    def fn(d: dict) -> dict:
        notes = d.setdefault("notes", [])
        n = {"id": max([x["id"] for x in notes], default=0) + 1, "section": sec, "text": text, "by": by,
             "at": utcnow(), "closed_at": None, "closed_by": None, "outcome": ""}
        notes.append(n)
        return n
    n = registry.change(cfg, "operator", fn)
    write_state(cfg)
    return n


def close(cfg: Config, id_: int, by: str, outcome: str = "") -> dict:
    def fn(d: dict) -> dict:
        for n in d.get("notes", []):
            if n["id"] == id_:
                if n["closed_at"]:
                    raise ConfigError(f"note {id_} was closed {n['closed_at']} by {n['closed_by']}")
                n.update(closed_at=utcnow(), closed_by=by, outcome=" ".join(outcome.split()))
                return dict(n)
        raise ConfigError(f"no operator note {id_} (see `conclave operator`)")
    n = registry.change(cfg, "operator", fn)
    write_state(cfg)
    return n


# ---------------------------------------------------------------- schedules, reminders, watchers

def _cron_ok(expr: str) -> bool:
    f = expr.split()
    return len(f) == 5 and all(CRON_FIELD.match(x) for x in f)


def schedule(cfg: Config, name: str, by: str, *, cron: str | None = None, at: float | None = None,
             cmd: str | None = None, prompt: str = "", prompt_file: str | None = None, note: str = "") -> dict:
    """One entry: kind cron (a recurring prompt for the operator session), once (a reminder at a time; Conclave
    itself announces it when due) or watch (a command the operator session keeps running, e.g. a board follower)."""
    if not NAME_RE.match(name):
        raise ConfigError(f"schedule name {name!r}: lowercase letters, digits and dashes")
    kinds = [k for k, v in (("cron", cron), ("once", at), ("watch", cmd)) if v]
    if len(kinds) != 1:
        raise ConfigError("give exactly one of --cron \"17 * * * *\", --at <when> or --cmd \"<command>\"")
    kind = kinds[0]
    if cron and not _cron_ok(cron):
        raise ConfigError(f"--cron {cron!r}: five fields, minute hour day month weekday (e.g. \"17 * * * *\")")
    if kind != "watch" and not prompt.strip():
        raise ConfigError("a schedule needs the prompt it runs: --prompt \"...\" or --prompt-file <path> (the full "
                          "text is stored, so the file need not survive)")

    def fn(d: dict) -> dict:
        s = {"name": name, "kind": kind, "cron": cron, "at_ts": at, "at": waits.stamp(at) if at else None,
             "cmd": cmd, "prompt": prompt.strip(), "prompt_file": prompt_file, "note": note, "by": by,
             "set": utcnow(), "fired_at": None}
        old = d.setdefault("schedules", {}).get(name)
        if old:
            s["replaced"] = old["set"]
        d["schedules"][name] = s
        return s
    s = registry.change(cfg, "operator", fn)
    write_state(cfg)
    return s


def drop(cfg: Config, name: str) -> dict:
    def fn(d: dict) -> dict:
        s = d.get("schedules", {}).pop(name, None)
        if not s:
            raise ConfigError(f"no schedule {name!r} (see `conclave handoff --emit-setup`)")
        return s
    s = registry.change(cfg, "operator", fn)
    write_state(cfg)
    return s


def fire_reminders(cfg: Config) -> list[dict]:
    """Announces each one-shot reminder whose time has come, once: on the board (Requests) and to the Pope.
    Called by every loop and by `watch`, so a reminder outlives the session that set it."""
    now = time.time()
    if not any(s["kind"] == "once" and not s["fired_at"] and s["at_ts"] <= now
               for s in data(cfg).get("schedules", {}).values()):
        return []

    def claim(d: dict) -> list[dict]:
        due = [s for s in d.get("schedules", {}).values()
               if s["kind"] == "once" and not s["fired_at"] and s["at_ts"] <= time.time()]
        for s in due:
            s["fired_at"] = utcnow()
        return [dict(s) for s in due]
    fired = registry.change(cfg, "operator", claim)
    for s in fired:
        text = f"reminder {s['name']} (set {s['set']} by {s['by']}, due {s['at']}): {s['prompt']}"
        board_post(cfg, "Requests", "conclave", text)  # for the operator: it wakes no lane
        notify.ping(cfg, text, "conclave", log=False)
    if fired:
        write_state(cfg)
    return fired


def setup_text(cfg: Config, level: str = "##") -> str:
    """What a new operator session recreates: every schedule with its full prompt, every watcher command."""
    sch = data(cfg).get("schedules", {})
    if not sch:
        return ("No schedules or watchers are stored. Add them so the next session can recreate them:\n"
                "  conclave operator schedule <name> --cron \"17 * * * *\" --prompt-file <file>\n"
                "  conclave operator remind <name> --at <when> --prompt \"...\"\n"
                "  conclave operator watcher <name> --cmd \"conclave board --follow --from dean\"\n")
    out = ["Recreate these in the new session (Conclave keeps them; only the session-side timers are lost):", ""]
    order = {"cron": 0, "once": 1, "watch": 2}
    for s in sorted(sch.values(), key=lambda s: (order[s["kind"]], s["name"])):
        if s["kind"] == "cron":
            out.append(f"{level} {s['name']}: recurring, cron \"{s['cron']}\" (UTC)")
        elif s["kind"] == "once":
            state = (f"already fired {s['fired_at']}: nothing to recreate" if s["fired_at"] else
                     f"one-shot at {s['at']}" + (" (overdue: run it now)" if s["at_ts"] <= time.time() else "")
                     + "; Conclave also announces it on the board when due")
            out.append(f"{level} {s['name']}: {state}")
        else:
            out.append(f"{level} {s['name']}: watcher, keep this running (e.g. under your Monitor tool)")
            out += ["", "```sh", s["cmd"], "```"]
        if s.get("note"):
            out.append(f"Note: {s['note']}")
        if s["prompt"] and not (s["kind"] == "once" and s["fired_at"]):
            out += ["", "Prompt" + (f" (from {s['prompt_file']})" if s.get("prompt_file") else "") + ":", "",
                    "```text", s["prompt"], "```"]
        out += ["", f"Set {s['set']} by {s['by']}.", ""]
    return "\n".join(out)


# ---------------------------------------------------------------- approvals

AMOUNT_RE = re.compile(r"^\s*(\$)?\s*(-?\d+(?:\.\d+)?)\s*([A-Za-z$][\w$/.\- ]*)?\s*$")


def parse_amount(s: str) -> tuple[float, str]:
    """'6h' -> (6, 'h'); '30m' -> (0.5, 'h'); '$200' or '200 usd' -> (200, 'usd'); '3 runs' -> (3, 'runs');
    '6 H200-h' -> (6, 'H200-h'). The unit is whatever the human counts in; uses must be in the same one."""
    m = AMOUNT_RE.match(s)
    if not m:
        raise ConfigError(f"not an amount: {s!r} (e.g. 6h, 30m, $200, 3 runs)")
    dollar, v, unit = m.group(1), float(m.group(2)), (m.group(3) or "").strip()
    if dollar or unit.lower() in ("usd", "$", "dollars"):
        return v, "usd"
    if unit.lower() in ("m", "min", "mins", "minutes"):
        return v / 60, "h"
    if unit.lower() in ("h", "hr", "hrs", "hour", "hours"):
        return v, "h"
    return v, unit


def amount_text(v: float, unit: str) -> str:
    n = f"{v:.2f}".rstrip("0").rstrip(".")
    return f"${n}" if unit == "usd" else f"{n}{unit}" if unit == "h" else f"{n} {unit}".strip()


def _state(a: dict, now: float | None = None) -> str:
    now = now or time.time()
    if a.get("revoked_at"):
        return "revoked"
    if a.get("until_ts") and now > a["until_ts"]:
        return "expired"
    if a.get("budget") is not None and used(a) >= a["budget"]:
        return "spent"
    return "live"


def used(a: dict) -> float:
    return sum(u["amount"] for u in a.get("uses", []))


def view(a: dict) -> dict:
    """An approval with what is computed from it: state, used, left."""
    out = {**a, "state": _state(a), "used": used(a)}
    out["left"] = a["budget"] - out["used"] if a.get("budget") is not None else None
    return out


def approvals(cfg: Config, live_only: bool = False) -> list[dict]:
    items = [view(a) for a in registry.read(cfg, "approvals").get("approvals", {}).values()]
    return [a for a in items if a["state"] == "live"] if live_only else items


def approve(cfg: Config, name: str, recorded_by: str, *, what: str | None = None, by: str | None = None,
            scope: str | None = None, budget: str | None = None, until: float | None = None,
            gate: str | None = None) -> tuple[dict, list[str]]:
    """Records an approval, or a change to one (every change is kept, with who recorded it and when).
    Returns (the approval, what changed)."""
    if not NAME_RE.match(name):
        raise ConfigError(f"approval name {name!r}: lowercase letters, digits and dashes, e.g. daytona-h200")
    if gate and gate not in registry.read(cfg, "gates").get("gates", {}):
        raise ConfigError(f"no gate {gate!r}")
    b = parse_amount(budget) if budget else None

    def fn(d: dict) -> tuple[dict, list[str]]:
        items = d.setdefault("approvals", {})
        a = items.get(name)
        if a is None:
            if not what or not by:
                raise ConfigError(f"a new approval needs what was approved and who approved it: conclave approve {name} "
                                  "\"<what>\" --by <the human> [--scope ...] [--budget 6h|$200] [--until <when>]")
            a = items[name] = {"name": name, "what": " ".join(what.split()), "by": by, "recorded_by": recorded_by,
                               "at": utcnow(), "scope": scope or "", "budget": b[0] if b else None,
                               "unit": b[1] if b else "", "until_ts": until, "until": waits.stamp(until) if until else None,
                               "gate": gate, "uses": [], "history": [], "revoked_at": None, "revoked_by": None}
            return dict(a), ["new"]
        if a.get("revoked_at"):
            raise ConfigError(f"approval {name} was revoked {a['revoked_at']}; give a new one a new name")
        changed, before = [], {k: a.get(k) for k in ("what", "by", "scope", "budget", "unit", "until")}
        if what and " ".join(what.split()) != a["what"]:
            a["what"] = " ".join(what.split())
            changed.append(f"what: {a['what']}")
        if scope is not None and scope != a["scope"]:
            a["scope"] = scope
            changed.append(f"scope: {scope}")
        if b:
            if a["unit"] and b[1] != a["unit"] and a["uses"]:
                raise ConfigError(f"approval {name} is counted in {a['unit']}; give the new budget in the same unit")
            a["budget"], a["unit"] = b
            changed.append(f"budget {amount_text(*b)}")
        if until:
            a["until_ts"], a["until"] = until, waits.stamp(until)
            changed.append(f"until {a['until']}")
        if gate:
            a["gate"] = gate
            changed.append(f"gate {gate}")
        if not changed:
            raise ConfigError(f"approval {name} exists and nothing changed. Change it with --budget, --until, --scope; "
                              f"record use with --use; end it with --revoke")
        if by:
            a["by"] = by
        a["history"].append({"at": utcnow(), "recorded_by": recorded_by, "by": by or a["by"], "before": before,
                             "change": "; ".join(changed)})
        return dict(a), changed
    a, changed = registry.change(cfg, "approvals", fn)
    write_state(cfg)
    return view(a), changed


def use(cfg: Config, name: str, amount: str, who: str, note: str = "") -> dict:
    v, unit = parse_amount(amount)

    def fn(d: dict) -> dict:
        a = d.get("approvals", {}).get(name)
        if not a:
            raise ConfigError(f"no approval {name!r} (see `conclave approve`)")
        st = _state(a)
        if st in ("revoked", "expired"):
            raise ConfigError(f"approval {name} is {st}: ask for a new one (`conclave ask`) before using more")
        if a["budget"] is None:
            raise ConfigError(f"approval {name} has no budget to draw on")
        if unit != a["unit"]:
            raise ConfigError(f"approval {name} is counted in {a['unit'] or 'plain numbers'}, not {unit or 'plain numbers'}")
        a["uses"].append({"at": utcnow(), "by": who, "amount": v, "note": " ".join(note.split())})
        return dict(a)
    a = view(registry.change(cfg, "approvals", fn))
    if a["left"] is not None and a["left"] < 0:
        notify.ping(cfg, f"approval {name} is over its budget: {amount_text(a['used'], a['unit'])} used of "
                         f"{amount_text(a['budget'], a['unit'])} (last use by {who})", "conclave", log=False)
    write_state(cfg)
    return a


def revoke(cfg: Config, name: str, by: str, why: str = "") -> dict:
    def fn(d: dict) -> dict:
        a = d.get("approvals", {}).get(name)
        if not a:
            raise ConfigError(f"no approval {name!r}")
        a.update(revoked_at=utcnow(), revoked_by=by)
        a["history"].append({"at": utcnow(), "recorded_by": by, "by": by, "before": {}, "change": f"revoked {why}".strip()})
        return dict(a)
    a = view(registry.change(cfg, "approvals", fn))
    write_state(cfg)
    return a


def approval_text(a: dict) -> str:
    parts = [f"{a['name']}: {a['what']}", f"approved by {a['by']} ({a['at']})"]
    if a.get("scope"):
        parts.append(f"scope {a['scope']}")
    if a.get("budget") is not None:
        parts.append(f"{amount_text(a['left'], a['unit'])} left of {amount_text(a['budget'], a['unit'])}")
    if a.get("until"):
        parts.append(f"until {a['until']}")
    if a.get("gate"):
        parts.append(f"gate {a['gate']}")
    if a["state"] != "live":
        parts.append(a["state"].upper() + (f" {a['revoked_at']} by {a['revoked_by']}" if a["state"] == "revoked" else ""))
    if a.get("history"):
        parts.append(f"changed {len(a['history'])}x, last {a['history'][-1]['at']}")
    return " · ".join(parts)


def prompt_line(cfg: Config) -> str:
    live = approvals(cfg, live_only=True)
    if not live:
        return ""
    rows = "; ".join(f"{a['name']} ({a['what'][:80]}" + (f", scope {a['scope']}" if a["scope"] else "")
                     + (f", {amount_text(a['left'], a['unit'])} left" if a["budget"] is not None else "")
                     + (f", until {a['until']}" if a["until"] else "") + ")" for a in live)
    return (f"Approvals in force: {rows}. Stay inside an approval's scope and budget; after using some, record it "
            "with `conclave approve <name> --use <amount>`. Past one, ask the Pope (`conclave ask`).\n")


# ---------------------------------------------------------------- the operator's state file

def _rows(items: list[str]) -> list[str]:
    return items or ["- (none)"]


def state_sections(cfg: Config) -> list[tuple[str, list[str]]]:
    """The operator file's sections as (title, rows), each built from where the facts live."""
    d = data(cfg)
    notes = d.get("notes", [])
    msgs = messages.all_(cfg)

    def open_notes(sec: str) -> list[str]:
        return [f"- [n{n['id']}] {n['text']} ({n['by']}, {n['at']})" for n in notes if n["section"] == sec and not n["closed_at"]]

    limits = open_notes("Hard limits")
    if cfg.budget:
        limits.append(f"- Budget (the Pope's words): {cfg.budget}")
    if cfg.budget_usd or cfg.budget_tokens:
        limits.append("- Spend cap: " + ", ".join(filter(None, [f"${cfg.budget_usd:g}" if cfg.budget_usd else "",
                                                               f"{cfg.budget_tokens} tokens" if cfg.budget_tokens else ""])))
    limits += [f"- Provider cap {k}: ${v:g}" for k, v in cfg.caps.items()]
    if cfg.limits.max_command_min:
        limits.append(f"- The box cuts any command after {cfg.limits.max_command_min} min")
    if cfg.limits.idle_timeout_min:
        limits.append(f"- An idle sandbox is deleted after {cfg.limits.idle_timeout_min} min")
    if cfg.pope.approve:
        limits.append("- Ask the human first: " + "; ".join(cfg.pope.approve))
    if cfg.pope.ask_before_merging:
        limits.append("- Built freely, but the human's yes before it is merged: " + "; ".join(cfg.pope.ask_before_merging))
    limits += [f"- House rule (the Pope's own, not the judge's): {r.text()}" for r in cfg.house_rules]

    apps = approvals(cfg)
    standing = [f"- {approval_text(a)}" for a in apps if a["state"] == "live"]
    ended = [f"- {approval_text(a)}" for a in apps if a["state"] != "live"][-5:]

    waiting = []
    for m in messages.open_asks(msgs):
        waiting.append(f"- [#{m['id']}] {m['from']} ({m['at']}): {m['text']}"
                       + (f"\n  Recommendation: {m['recommend']}" if m.get("recommend") else "")
                       + f"\n  Answer: `conclave answer {m['id']} \"...\"`")

    decided = [f"- {n['at'][:10]} {n['text']} (recorded by {n['by']})" for n in notes
               if n["section"] == "Decided by the human" and not n["closed_at"]]
    decided += [f"- {m['answered_at']} {m['answered_by']} answered #{m['id']} ({m['from']}: \"{m['text'][:160]}\"): "
                f"{m['answer']}" for m in msgs if m["kind"] == "ask" and m["answer"] is not None][-15:]
    decided += [f"- {e['at']} {e['from']}: {e['text']}" for e in board_entries(cfg)
                if e["section"] == "Pope's decisions"][-15:]

    entries = open_notes("Entries of record")
    for name, s in gates.slots(cfg).items():
        tip = _tip(cfg, s.get("branch")) if s.get("branch") else ""
        entries.append(f"- slot {name}: " + " · ".join(filter(None, [
            f"owner {s['owner']}" if s.get("owner") else "free", f"branch {s['branch']}" if s.get("branch") else "",
            tip, s.get("status") or "", s.get("note") or ""])) + f" (set {s['at']} by {s['by']})")

    closed = [f"- [n{n['id']}] {n['section']}: {n['text']} → {n['outcome'] or 'closed'} ({n['closed_by']}, {n['closed_at']})"
              for n in notes if n["closed_at"]][-10:]
    out = [("Hard limits", limits), ("Standing approvals", standing), ("Waiting on the human", waiting),
           ("Decided by the human", decided), ("Entries of record", entries), ("Notes", open_notes("Notes"))]
    if ended:
        out.append(("Approvals no longer in force", ended))
    if closed:
        out.append(("Closed notes", closed))
    return out


def _render(sections: list[tuple[str, list[str]]], level: str) -> list[str]:
    lines = []
    for title, rows in sections:
        lines += [f"{level} {title}", "", *_rows(rows), ""]
    return lines


def state_text(cfg: Config) -> str:
    """OPERATOR.md: fixed sections, each built from where the facts live."""
    return "\n".join([f"# Operator state: Conclave {cfg.name}", "",
                      f"Rebuilt {utcnow()} from the project. Change it with `conclave operator note <section> \"...\"`, "
                      "`conclave approve`, `conclave ask` / `answer`, `conclave slot`; don't edit this file.", "",
                      *_render(state_sections(cfg), "##")])


def _tip(cfg: Config, br: str) -> str:
    """'tip <sha> <commit time, UTC> <subject>' for a branch here, or its origin/ copy."""
    for ref in (br, f"origin/{br}"):
        out = git(cfg.root, "log", "-1", "--format=%h%x00%ct%x00%s", ref, "--", check=False)
        if out:
            sha, ts, subject = out.split("\0", 2)
            return f"tip {sha} {waits.stamp(int(ts))} {subject[:80]}"
    return "tip unknown (branch not found here)"


def write_state(cfg: Config) -> str:
    text = state_text(cfg)
    (cfg.workdir / "OPERATOR.md").write_text(text)
    return text


# ---------------------------------------------------------------- the handoff

def record_handoff(cfg: Config, kind: str, by: str, model: str | None, judgement: str = "") -> dict:
    def fn(d: dict) -> dict:
        h = {"kind": kind, "at": utcnow(), "by": by, "model": model, "judgement": judgement}
        d.setdefault("handoffs", []).append(h)
        if judgement:
            d["judgement"] = {"at": h["at"], "by": by, "text": judgement, "to": model}
        return h
    return registry.change(cfg, "operator", fn)


def handoff_text(cfg: Config, status: dict, to: str | None) -> str:
    """HANDOFF.md, built from live state. `status` is `conclave status --json`'s data."""
    d = data(cfg)
    j = d.get("judgement")
    now = utcnow()
    lines = [f"# Handoff: operator seat of Conclave {cfg.name}", "",
             f"Generated {now} by `conclave handoff`" + (f" for {to}" if to else "") + ". Everything below is read "
             "from the project at that time; run `conclave handoff` again for a fresh copy.", "",
             f"- Goal: {cfg.goal}", f"- Done when: {cfg.done_when}", f"- Repo: {cfg.root} (base `{cfg.base_branch}`)", "",
             "## Judgement of the outgoing session", ""]
    if j:
        lines += [f"{j['text']}", "", f"({j['by']}, {j['at']})"]
    else:
        lines += ["(none given: `conclave handoff --judgement \"what I would do next, and why\"`)"]
    lines += ["", "## Resume", "",
              "1. `conclave handoff --resume --model <your model>`: posts that you took over, prints the schedules and "
              "watchers to recreate (also under \"Schedules and watchers\" below).",
              "2. `conclave status --health`, then `conclave board --since last --as operator`.",
              "3. Lanes never waited on you: they read the board and this project's files.", ""]
    lines += ["## Operator state", "", *_render(state_sections(cfg), "###")]

    lines += ["", "## Lanes", ""]
    for c in status["cardinals"]:
        lines.append(f"- **{c['name']}** ({c['runner']}{' / ' + c['model'] if c['model'] else ''}): {c['state']}"
                     + (f", {c['detail']}" if c["detail"] else "")
                     + (f". Assignment: {c['assignment'][:160]}" if c["assignment"] else "")
                     + (f". Branch tip: {c['last_commit'][:120]}" if c["last_commit"] else ""))
    lines += ["", "## Branch tips", ""]
    tips = [f"- `conclave/{c['name']}`: {_tip(cfg, 'conclave/' + c['name'])[4:]}" for c in status["cardinals"]]
    tips += [f"- `{s['branch']}` (slot {n}): {_tip(cfg, s['branch'])[4:]}" for n, s in status["slots"].items() if s.get("branch")]
    tips.append(f"- `{cfg.base_branch}`: {_tip(cfg, cfg.base_branch)[4:]}")
    lines += tips
    lines += ["", "## Headline numbers (gates)", ""]
    lines += _rows([f"- {g['name']}: {g['state']}" + (f", {gates.numbers(g['last'])} ({g['last']['by']}, {g['last']['at']})"
                                                       if g["last"] else "")
                    + f". Rule: {g['rule'][:200]}" + (f" (amended {g['amended']}x)" if g["amended"] else "")
                    for g in status["gates"]])
    lines += ["", "## Shared resources", ""]
    lines += _rows([f"- lock {n}: " + "; ".join(f"{e['who']} {e['state']} since {e['since']} ({e['cmd'][:60]})" for e in rows)
                    for n, rows in status["locks"].items()])
    lines += ["", "## Spend", "", f"- Cardinal sessions: {status['spend']['text']}"]
    lines += [f"- {spend.ledger_text(r)}" for r in status["providers"]]
    open_req = [e for e in board_entries(cfg) if e["section"] == "Requests"][-10:]
    lines += ["", "## Open on the board", "", "Requests (newest 10):", ""]
    lines += _rows([f"- {e['at']} {e['from']}: {e['text'][:300]}" for e in open_req])
    for title, rows in (("Owed results", [f"- #{o['id']} {o['who']} owes \"{o['what']}\" by {o['by']}"
                                          + (" (OVERDUE)" if o["overdue_s"] else "") for o in status["owes"]]),
                        ("Outbox (waiting for a person's approval)", [f"- #{o['id']} {o['from']} -> {o['to']}: {o['text'][:200]}"
                                                                     for o in status["outbox"]]),
                        ("Open jobs", [f"- #{j_['id']} on {j_['on']} for {j_['by']}: {j_['state']}" for j_ in status["jobs"]]),
                        ("Peers", [f"- {n}: {p['presence']}" for n, p in status["peers"].items()]),
                        ("Unacknowledged messages", [f"- #{m['id']} {m['from']} -> {m['to']}: {m['text'][:200]}"
                                                     for m in status["messages"]])):
        if rows:
            lines += ["", f"{title}:", "", *rows]
    ops = [e for e in board_entries(cfg) if e["section"] == "Operator" or (e["section"] == "Handoffs" and
                                                                         e["text"].startswith("operator "))][-10:]
    lines += ["", "## Recent operator posts", ""]
    lines += _rows([f"- {e['at']} {e['from']}: {e['text'][:300]}" for e in ops])
    lines += ["", "## Schedules and watchers", "", setup_text(cfg, "###")]
    hist = d.get("handoffs", [])[-6:]
    if hist:
        lines += ["## Handover history", ""]
        lines += [f"- {h['at']} {h['kind']}" + (f" ({h['model']})" if h["model"] else "") + f" by {h['by']}" for h in hist]
        lines.append("")
    return "\n".join(lines)
