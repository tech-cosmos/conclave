"""Turns a role (Cardinal, Devil, Dean) into a command line for the agent CLI it runs on.

mode = "work"    full autonomy inside its own worktree (Cardinals)
mode = "advise"  read-only, answer on stdout (Devils that run on an agent CLI)
"""

from __future__ import annotations

import json
import os
import re
import shutil
from pathlib import Path

from conclave.config import Config, ConfigError, Member
from conclave.providers import provider_env

AGENT_RUNNERS = {
    "claude": "Claude Code (Anthropic, or any Anthropic-compatible provider)",
    "codex": "OpenAI Codex CLI (OpenAI, or any OpenAI-compatible provider)",
    "gemini": "Google Gemini CLI",
    "opencode": "opencode (75+ providers, model = \"provider/model\")",
    "aider": "aider (any litellm model)",
    "custom": "your own command, with {prompt} and {model} placeholders",
}
ALL_RUNNERS = {**AGENT_RUNNERS, "api": "a plain chat call to a provider (Devils only: no tools)"}

BINARIES = {"claude": "claude", "codex": "codex", "gemini": "gemini", "opencode": "opencode", "aider": "aider"}


# What a finished session's transcript says about its own spend. A runner that is not listed prints nothing
# Conclave can read in the form `build()` starts it in, so its sessions are recorded as unknown, never as zero.
SPEND_REPORTS = {
    "claude": "usd",  # the last `result` event of --output-format stream-json: total_cost_usd and modelUsage
    "codex": "tokens",  # the "tokens used" footer of `codex exec`: one total, no price
}
CODEX_TOKENS_RE = re.compile(r"^tokens used\r?\n([\d,]+)[ \t]*\r?$", re.M)


def usage(m: Member, log: Path) -> dict:
    """{"usd": float | None, "tokens": int | None, "detail": {...}} read from a session log. None = not reported."""
    try:
        return usage_text(m, log.read_text(errors="replace"))
    except OSError:
        return {"usd": None, "tokens": None, "detail": {}}


def usage_text(m: Member, text: str) -> dict:
    """The same, from output already in hand (a Devil's answer)."""
    out: dict = {"usd": None, "tokens": None, "detail": {}}
    if m.runner == "claude":
        results = []
        for ln in text.splitlines():
            if '"type":"result"' in ln and ln.startswith("{"):
                try:
                    d = json.loads(ln)
                except ValueError:
                    continue
                if isinstance(d, dict) and d.get("type") == "result":
                    results.append(d)
        if not results:
            return out
        last = results[-1]  # a session may print several (one per turn); cost and modelUsage are running totals
        cost = last.get("total_cost_usd")
        if isinstance(cost, (int, float)) and not isinstance(cost, bool):
            out["usd"] = float(cost)
        keys = {"input": "inputTokens", "output": "outputTokens", "cache_read": "cacheReadInputTokens",
                "cache_write": "cacheCreationInputTokens"}
        per_model = [v for v in (last.get("modelUsage") or {}).values() if isinstance(v, dict)]
        if per_model:
            out["detail"] = {k: sum(int(v.get(src) or 0) for v in per_model) for k, src in keys.items()}
        else:  # no modelUsage: `usage` counts one turn each, so add the turns up
            keys = {"input": "input_tokens", "output": "output_tokens", "cache_read": "cache_read_input_tokens",
                    "cache_write": "cache_creation_input_tokens"}
            turns = [r["usage"] for r in results if isinstance(r.get("usage"), dict)]
            if turns:
                out["detail"] = {k: sum(int(u.get(src) or 0) for u in turns) for k, src in keys.items()}
        if out["detail"]:
            out["tokens"] = sum(out["detail"].values())
    elif m.runner == "codex":
        found = CODEX_TOKENS_RE.findall(text)
        if found:
            out["tokens"] = int(found[-1].replace(",", ""))
    return out


def binary_for(m: Member) -> str | None:
    if m.runner == "custom":
        return m.command[0] if m.command else None
    return BINARIES.get(m.runner)


def is_installed(m: Member) -> bool:
    b = binary_for(m)
    return b is None or shutil.which(b) is not None


def build(cfg: Config, m: Member, prompt: str, mode: str = "work") -> tuple[list[str], dict[str, str]]:
    """Returns (argv, extra_env)."""
    if m.runner == "api":
        raise ConfigError(
            f"{m.role} {m.name!r}: runner \"api\" has no tools, so it can only be a Devil. "
            "For an API model as a Cardinal use runner = \"opencode\" or \"aider\", or claude/codex with a provider."
        )
    model = m.model
    work = mode == "work"
    r = m.runner

    if r == "claude":
        argv = ["claude", "-p"]
        if work:
            argv += ["--dangerously-skip-permissions", "--output-format", "stream-json", "--verbose"]
        else:
            # json: one object with the answer (`result`) and what it cost; devils.ask_one unwraps it
            argv += ["--allowedTools", "Read,Grep,Glob,WebSearch,WebFetch", "--output-format", "json"]
        if model:
            argv += ["--model", model]
    elif r == "codex":
        argv = ["codex", "exec", "--skip-git-repo-check"]
        argv += ["--dangerously-bypass-approvals-and-sandbox"] if work else ["--sandbox", "read-only"]
        if model:
            argv += ["-m", model]
    elif r == "gemini":
        argv = ["gemini"]
        if work:
            argv += ["--yolo"]
        if model:
            argv += ["-m", model]
        argv += ["-p"]
    elif r == "opencode":
        argv = ["opencode", "run"]
        if model:
            argv += ["-m", model]
    elif r == "aider":
        argv = ["aider", "--yes-always", "--no-check-update"]
        if model:
            argv += ["--model", model]
        argv += ["--message"]
    elif r == "custom":
        sub = {"prompt": prompt, "model": model or "", "name": m.name, "mode": mode}
        argv = [a.format(**sub) for a in (m.command or [])] + list(m.args)
        return argv, _env(cfg, m)
    else:
        raise ConfigError(f"{m.role} {m.name!r}: unknown runner {r!r} (one of {sorted(ALL_RUNNERS)})")

    argv += list(m.args)
    argv.append(prompt)
    return argv, _env(cfg, m)


def _env(cfg: Config, m: Member) -> dict[str, str]:
    env = provider_env(cfg.provider_for(m))
    for k, v in m.env.items():
        env[k] = os.path.expandvars(v)
    env["CONCLAVE_ROLE"] = m.role
    env["CONCLAVE_NAME"] = m.name
    env["CONCLAVE_ROOT"] = str(cfg.root)
    return env
