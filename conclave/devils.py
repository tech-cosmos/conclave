"""A Devils round: every Devil gets the same brief in parallel and argues back, independently.

Devils are deliberately *different* models from the Cardinals, so they don't share their blind spots.
"""

from __future__ import annotations

import json
import os
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from conclave import runners, spend
from conclave.config import Config, ConfigError, Member
from conclave.providers import chat_usage
from conclave.workspace import BRIEFS, board_post, template, unfilled, utcnow, worktree

DEFAULT_PERSONA = "a sharp, skeptical senior engineer who has seen this kind of problem before"


def context(cfg: Config, max_chars: int = 24000) -> str:
    """The goal, the rules split into the judge's and the house's, JUDGE.md and AUDIT.md once written, and every
    Cardinal's STATE file: the real numbers, not memory."""
    head = f"GOAL: {cfg.goal}\nDONE WHEN: {cfg.done_when}\nBUDGET: {cfg.budget}"
    head += "\nRULES OF THE JUDGE OR ORGANISERS:\n" + ("\n".join(f"- {r.text()}" for r in cfg.rules) or "- (none given)")
    head += ("\nHOUSE RULES (the team's own, not required by the judge):\n"
             + ("\n".join(f"- {r.text()}" for r in cfg.house_rules) or "- (none)"))
    parts = [head]
    for name in BRIEFS:
        f = cfg.workdir / name
        if name not in unfilled(cfg):
            parts.append(f"--- {name}\n" + f.read_text()[:5000])
    for c in cfg.cardinals:
        for base in (worktree(cfg, c), cfg.root):
            f = base / f"STATE-{c.name}.md"
            if f.exists():
                parts.append(f"--- STATE-{c.name}.md (Cardinal {c.name}: {c.lane.splitlines()[0] if c.lane else ''})\n"
                             + f.read_text()[:6000])
                break
    text = "\n\n".join(parts)
    return text[:max_chars]


NO_USE = {"usd": None, "tokens": None, "detail": {}}


def ask_one(cfg: Config, d: Member, brief: str, ctx: str) -> tuple[str, dict | None]:
    """(the Devil's answer, what it used). Usage is None when no call was made at all, so nothing is recorded;
    a call that ran but reported nothing is recorded as unknown."""
    system = template("devil-system.md").replace("{{persona}}", d.persona or DEFAULT_PERSONA)
    user = f"{ctx}\n\n=== THE BRIEF FROM THE DEAN ===\n{brief}"
    try:
        if d.runner == "api":
            return chat_usage(cfg.provider_for(d), d.model or "", system, user)
        argv, extra = runners.build(cfg, d, f"{system}\n\n{user}", mode="advise")
    except Exception as e:
        return f"(failed: {e})", None
    try:
        p = subprocess.run(argv, cwd=cfg.root, env={**os.environ, **extra}, capture_output=True, text=True,
                           stdin=subprocess.DEVNULL, timeout=1800)
    except FileNotFoundError as e:
        return f"(failed: {e})", None
    except Exception as e:  # e.g. timed out: it ran and spent something Conclave cannot read
        return f"(failed: {e})", dict(NO_USE)
    use = runners.usage_text(d, p.stdout + "\n" + p.stderr)
    out = p.stdout.strip()
    if d.runner == "claude":  # --output-format json: {"type": "result", "result": "<the answer>", ...}
        try:
            obj = json.loads(out)
            if isinstance(obj, dict) and isinstance(obj.get("result"), str):
                out = obj["result"].strip()
        except ValueError:
            pass  # not JSON (an older CLI, or an error message): keep what it printed
    elif d.runner == "agy":  # --output-format json: {"status": "SUCCESS", "response": "<the answer>", "usage": ...}
        res = runners.agy_result(out)
        if res and isinstance(res.get("response"), str):
            out = res["response"].strip()
    return (out if p.returncode == 0 and out else f"(failed, exit {p.returncode})\n{out}\n{p.stderr[-2000:]}"), use


def round_(cfg: Config, brief: str, only: list[str] | None = None) -> Path:
    devils = [d for d in cfg.devils if not only or d.name in only]
    if not devils:
        raise SystemExit("no Devils configured: add [[devils]] to conclave.toml")
    over = spend.enforce(cfg, None)  # a team cap that is used up stops the Devils too
    if over:
        raise ConfigError(f"no Devils round: {over}. Raising the cap is the Pope's decision.")
    ctx = context(cfg)
    with ThreadPoolExecutor(max_workers=len(devils)) as ex:
        answers = list(ex.map(lambda d: ask_one(cfg, d, brief, ctx), devils))
    stamp = utcnow().replace(":", "")
    out = cfg.workdir / "devils" / f"{stamp}.md"
    out.parent.mkdir(parents=True, exist_ok=True)  # a round may be the first thing a new Conclave does
    body = [f"# Devils round {utcnow()}", "", "## Brief", "", brief, ""]
    rows = []
    for d, (a, use) in zip(devils, answers):
        on = d.runner + (f" / {d.model}" if d.model else "") + (f" via {d.provider}" if d.provider else "")
        body += [f"## {d.name} ({on})", "", a, ""]
        if use is not None:
            rows.append(spend.record_devil(cfg, d, out.name, use))
    cost = spend.describe(spend.total(rows)) if rows else "nothing was called"
    body += ["## Cost of this round", "", cost, ""]
    out.write_text("\n".join(body))
    board_post(cfg, "Results", "devils", f"round of {len(devils)} on \"{brief[:80]}\" -> {out.name} (cost: {cost})")
    spend.enforce(cfg, None)  # this round may be what reaches the team's cap
    return out
