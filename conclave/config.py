"""Loads and validates conclave.toml.

The file maps every role to a *runner* (an agent CLI such as claude or codex, or a plain API call)
and, optionally, a *provider* (where the model lives and which key to use).
"""

from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

CONFIG_NAME = "conclave.toml"
WORKDIR_NAME = ".conclave"

PROVIDER_KINDS = {"openai", "anthropic"}
NAME_RE = re.compile(r"^[a-z][a-z0-9-]{0,30}$")


class ConfigError(Exception):
    pass


@dataclass
class Provider:
    name: str
    kind: str  # "openai" (any OpenAI-compatible endpoint) or "anthropic" (Messages API)
    base_url: str | None = None
    api_key_env: str | None = None
    headers: dict[str, str] = field(default_factory=dict)

    @property
    def api_key(self) -> str | None:
        return os.environ.get(self.api_key_env) if self.api_key_env else None

    def resolved_base_url(self) -> str:
        if self.base_url:
            return self.base_url.rstrip("/")
        return "https://api.anthropic.com" if self.kind == "anthropic" else "https://api.openai.com/v1"


@dataclass
class Member:
    """A Cardinal, a Devil or the Dean."""

    name: str
    role: str  # "dean" | "cardinal" | "devil"
    runner: str  # claude | codex | gemini | agy | opencode | aider | api | custom
    model: str | None = None
    provider: str | None = None
    lane: str = ""
    paths: list[str] = field(default_factory=list)
    command: list[str] | None = None  # runner = "custom": argv template with {prompt} {model}
    args: list[str] = field(default_factory=list)  # extra CLI args appended to the runner command
    env: dict[str, str] = field(default_factory=dict)
    persona: str = ""  # devils: what kind of contrarian this one is
    budget_usd: float = 0  # cardinals: this lane is paused once its sessions have cost this much (0 = no limit)
    budget_tokens: int = 0  # the same in tokens, for runners that report tokens but no price


@dataclass
class Compute:
    backend: str = "local"  # local | remote
    exec_prefix: list[str] = field(default_factory=list)  # remote: e.g. ["ssh", "gpu-box"]
    remote_dir: str = ""  # remote: where the repo is cloned on the box
    locks: list[str] = field(default_factory=list)  # shared scarce resources, e.g. ["gpu"]
    guard: str = ""  # shell command run before each locked job; the job is refused if its output changed


@dataclass
class Loop:
    session_timeout_min: int = 90
    pause_between_s: int = 30
    backoff_s: int = 900  # after a session that ends too fast (auth, usage limit, outage)
    fast_exit_s: int = 300
    max_sessions: int = 0  # 0 = until stopped
    push: bool = True
    max_backoff_s: int = 3600  # the back-off doubles for each fast exit in a row, up to this
    max_wait_min: int = 360  # the longest a lane may sleep on `conclave wait` before it is woken anyway


@dataclass
class Board:
    keep: int = 200  # live lines per section in COORD.md; older ones move to board-archive/ (0 = keep all)
    max_line: int = 600  # longer posts are cut, with the full text saved under board-notes/ (0 = no cap)


@dataclass
class Limits:
    """Limits of the box itself, quoted to every agent and used as the default `conclave lock` timeout."""

    max_command_min: int = 0  # the provider cuts any single command after this long (0 = no limit)
    idle_timeout_min: int = 0  # an idle sandbox is deleted after this long (0 = never)
    notes: str = ""


@dataclass
class Executor:
    """Compute outside the team's box, as four shell commands the project writes itself (see jobs.py)."""

    name: str
    reach: str = "lane"  # "lane": a Cardinal can run the commands; "operator": only the operator can
    submit: str = ""  # {script} {args} {job}; prints the job's id as its last line
    status: str = ""  # {id}
    logs: str = ""  # {id}
    fetch: str = ""  # {id} {dest}
    note: str = ""


@dataclass
class Pope:
    notify: str = "desktop"  # none | desktop | ntfy:<topic> | command:<shell command with {message}>
    # Ask before even trying these (money, deleting, anything outward-facing). In conclave.toml this list is
    # `ask_before_trying`; `approve` is its older name and still read.
    approve: list[str] = field(default_factory=lambda: [
        "rule changes", "deleting or withdrawing anything", "anything public (posts, emails, releases)",
        "new logins or credentials", "spending past the budget",
    ])
    # Built and measured freely on a lane's own branch; the Pope's yes is needed only before the Dean merges it.
    ask_before_merging: list[str] = field(default_factory=list)
    else_run: bool = False  # may `conclave owe --else-run` start a command unattended when a result is overdue
    tz: str = ""  # show board and decision times in this timezone (e.g. "America/New_York"); stored times stay UTC


@dataclass
class Rule:
    """A rule of the judge or the organisers (`rules`), or one of the Pope's own (`house_rules`).
    A house rule carries why it exists and when it is reviewed, so its cost can be weighed."""

    rule: str
    source: str = ""  # rules: where it is written (a file and line, a page)
    why: str = ""  # house rules: what it protects
    review: str = ""  # house rules: when the Pope looks at it again ("day 3", a date)

    def text(self) -> str:
        extra = "; ".join(filter(None, [f"source: {self.source}" if self.source else "",
                                        f"why: {self.why}" if self.why else "",
                                        f"review: {self.review}" if self.review else ""]))
        return f"{self.rule} ({extra})" if extra else self.rule


@dataclass
class Config:
    root: Path
    name: str
    goal: str
    done_when: str
    budget: str  # the Pope's words (money, hours, scarce runs), quoted to every agent
    rules: list[Rule]  # the judge's or the organisers' rules
    base_branch: str
    providers: dict[str, Provider]
    dean: Member
    cardinals: list[Member]
    devils: list[Member]
    compute: Compute
    loop: Loop
    pope: Pope
    board: Board = field(default_factory=Board)
    limits: Limits = field(default_factory=Limits)
    env_file: str = ""
    # Spend caps are opt-in: nothing is ever paused for money unless one of these is set. `budget` above is
    # only words for the agents, whatever amount it mentions.
    budget_usd: float = 0  # every lane is paused once the team's sessions have cost this much (0 = no cap)
    budget_tokens: int = 0
    budget_warn_at: float = 0.8  # the Pope is warned at this fraction of a budget (0 = no warning)
    executors: dict[str, Executor] = field(default_factory=dict)
    caps: dict[str, float] = field(default_factory=dict)  # opt-in: "provider" or "provider:owner" -> USD
    house_rules: list[Rule] = field(default_factory=list)  # the Pope's own, stricter than the judge asks

    @property
    def workdir(self) -> Path:
        return self.root / WORKDIR_NAME

    @property
    def env_path(self) -> Path | None:
        """The project's own env file: [conclave] env_file, or .conclave/env if it exists."""
        if self.env_file:
            return (self.root / Path(self.env_file).expanduser()).resolve()
        p = self.workdir / "env"
        return p if p.exists() else None

    def file_env(self) -> dict[str, str]:
        p = self.env_path
        if not p:
            return {}
        try:
            return parse_env(p.read_text())
        except OSError as e:
            raise ConfigError(f"env_file {p}: {e}") from e

    def cardinal(self, name: str) -> Member:
        for c in self.cardinals:
            if c.name == name:
                return c
        raise ConfigError(f"no cardinal named {name!r} (have: {', '.join(c.name for c in self.cardinals)})")

    def provider_for(self, m: Member) -> Provider | None:
        if not m.provider:
            return None
        if m.provider not in self.providers:
            raise ConfigError(f"{m.role} {m.name!r} uses unknown provider {m.provider!r}")
        return self.providers[m.provider]


IDENTITY_VARS = ("CONCLAVE_NAME", "CONCLAVE_ROLE", "CONCLAVE_SESSION", "CONCLAVE_AS")  # set per session, never from a file


def parse_env(text: str) -> dict[str, str]:
    """KEY=VALUE lines (optional `export`, quotes, # comments). Identity variables are ignored."""
    out: dict[str, str] = {}
    for ln in text.splitlines():
        ln = ln.strip()
        if not ln or ln.startswith("#") or "=" not in ln:
            continue
        k, v = ln.removeprefix("export ").split("=", 1)
        k, v = k.strip(), v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
            v = v[1:-1]
        elif " #" in v:
            v = v.split(" #", 1)[0].rstrip()
        if re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", k) and k not in IDENTITY_VARS:
            out[k] = v
    return out


def find_root(start: Path | None = None) -> Path:
    env = os.environ.get("CONCLAVE_ROOT")  # set for every Cardinal, whose worktree may hold its own copy
    if env and (Path(env) / CONFIG_NAME).exists():
        return Path(env)
    p = (start or Path.cwd()).resolve()
    for d in [p, *p.parents]:
        if (d / CONFIG_NAME).exists():
            return d
    raise ConfigError(f"no {CONFIG_NAME} found here or above. Run `conclave init` first.")


def _amount(d: dict, key: str, where: str, top: float | None = None) -> float:
    v = d.get(key, 0)
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v < 0 or (top is not None and v > top):
        raise ConfigError(f"{where}: {key} must be a number{f' from 0 to {top:g}' if top is not None else ', 0 or more'}")
    return v


def _rules(items, key: str) -> list[Rule]:
    """A list of strings, or of tables: rules = [{ rule = "...", source = "..." }], house_rules = [{ rule = "...",
    why = "...", review = "..." }]."""
    allowed = {"rule", "source"} if key == "rules" else {"rule", "why", "review"}
    if not isinstance(items, list):
        raise ConfigError(f"[conclave] {key} must be a list")
    out = []
    for it in items:
        if isinstance(it, str):
            out.append(Rule(it))
        elif isinstance(it, dict) and isinstance(it.get("rule"), str) and set(it) <= allowed:
            out.append(Rule(**{k: str(v) for k, v in it.items()}))
        else:
            raise ConfigError(f"[conclave] {key}: each item is a string or {{ {', '.join(sorted(allowed))} }} "
                              f"with rule set, not {it!r}")
    return out


def _member(d: dict, role: str, default_name: str) -> Member:
    known = {"name", "runner", "model", "provider", "lane", "paths", "command", "args", "env", "persona",
             "budget_usd", "budget_tokens"}
    extra = set(d) - known
    if extra:
        raise ConfigError(f"{role} {d.get('name', default_name)!r}: unknown keys {sorted(extra)}")
    name = d.get("name", default_name)
    if not NAME_RE.match(name):
        raise ConfigError(f"{role} name {name!r}: use lowercase letters, digits and dashes (max 31)")
    runner = d.get("runner", "api" if role == "devil" and d.get("provider") else "claude")
    if runner == "custom" and not d.get("command"):
        raise ConfigError(f"{role} {name!r}: runner = \"custom\" needs command = [...]")
    if runner == "api" and not d.get("provider"):
        raise ConfigError(f"{role} {name!r}: runner = \"api\" needs a provider")
    if role != "cardinal" and ("budget_usd" in d or "budget_tokens" in d):
        raise ConfigError(f"{role} {name!r}: budgets are for Cardinals (and [conclave] for the whole team)")
    return Member(
        name=name, role=role, runner=runner, model=d.get("model"), provider=d.get("provider"),
        lane=d.get("lane", ""), paths=list(d.get("paths", [])), command=d.get("command"),
        args=list(d.get("args", [])), env=dict(d.get("env", {})), persona=d.get("persona", ""),
        budget_usd=_amount(d, "budget_usd", f"{role} {name!r}"),
        budget_tokens=int(_amount(d, "budget_tokens", f"{role} {name!r}")),
    )


def load(root: Path | None = None) -> Config:
    root = root or find_root()
    path = root / CONFIG_NAME
    try:
        raw = tomllib.loads(path.read_text())
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"{path}: {e}") from e

    c = raw.get("conclave", {})
    providers = {}
    for pname, p in raw.get("providers", {}).items():
        kind = p.get("kind", "openai")
        if kind not in PROVIDER_KINDS:
            raise ConfigError(f"provider {pname!r}: kind must be one of {sorted(PROVIDER_KINDS)}")
        providers[pname] = Provider(pname, kind, p.get("base_url"), p.get("api_key_env"), dict(p.get("headers", {})))

    dean = _member(raw.get("dean", {}), "dean", "dean")
    cardinals = [_member(d, "cardinal", f"cardinal-{i + 1}") for i, d in enumerate(raw.get("cardinals", []))]
    devils = [_member(d, "devil", f"devil-{i + 1}") for i, d in enumerate(raw.get("devils", []))]

    names = [m.name for m in cardinals + devils]
    dupes = {n for n in names if names.count(n) > 1}
    if dupes:
        raise ConfigError(f"duplicate names: {sorted(dupes)}")

    comp = raw.get("compute", {})
    compute = Compute(
        backend=comp.get("backend", "local"), exec_prefix=list(comp.get("exec_prefix", [])),
        remote_dir=comp.get("remote_dir", ""), locks=list(comp.get("locks", [])), guard=comp.get("guard", ""),
    )
    if compute.backend not in {"local", "remote"}:
        raise ConfigError("compute.backend must be \"local\" or \"remote\"")
    if compute.backend == "remote" and (not compute.exec_prefix or not compute.remote_dir):
        raise ConfigError("compute.backend = \"remote\" needs exec_prefix (e.g. [\"ssh\", \"box\"]) and remote_dir")

    lp = raw.get("loop", {})
    loop = Loop(**{k: lp[k] for k in Loop.__dataclass_fields__ if k in lp})
    pp = dict(raw.get("pope", {}))
    if "ask_before_trying" in pp:
        if "approve" in pp:
            raise ConfigError("[pope]: ask_before_trying is the new name of approve; keep one of them")
        pp["approve"] = pp.pop("ask_before_trying")
    pope = Pope(**{k: pp[k] for k in Pope.__dataclass_fields__ if k in pp})
    bd, lm = raw.get("board", {}), raw.get("limits", {})
    board = Board(**{k: bd[k] for k in Board.__dataclass_fields__ if k in bd})
    limits = Limits(**{k: lm[k] for k in Limits.__dataclass_fields__ if k in lm})

    cfg = Config(
        root=root, name=c.get("name", root.name), goal=c.get("goal", ""), done_when=c.get("done_when", ""),
        budget=c.get("budget", ""), rules=_rules(c.get("rules", []), "rules"), base_branch=c.get("base_branch", "main"),
        providers=providers, dean=dean, cardinals=cardinals, devils=devils, compute=compute, loop=loop, pope=pope,
        board=board, limits=limits, env_file=c.get("env_file", ""),
        budget_usd=_amount(c, "budget_usd", "[conclave]"), budget_tokens=int(_amount(c, "budget_tokens", "[conclave]")),
        budget_warn_at=_amount({"budget_warn_at": 0.8, **c}, "budget_warn_at", "[conclave]", top=1),
        house_rules=_rules(c.get("house_rules", []), "house_rules"),
    )
    for ename, e in raw.get("executors", {}).items():
        extra = set(e) - (set(Executor.__dataclass_fields__) - {"name"})
        if extra or not NAME_RE.match(ename):
            raise ConfigError(f"executor {ename!r}: " + (f"unknown keys {sorted(extra)}" if extra else "bad name"))
        if e.get("reach", "lane") not in ("lane", "operator"):
            raise ConfigError(f"executor {ename!r}: reach must be \"lane\" or \"operator\"")
        cfg.executors[ename] = Executor(name=ename, **{k: str(v) for k, v in e.items()})
    for key in raw.get("caps", {}):
        cfg.caps[key.lower()] = _amount(raw["caps"], key, "[caps]")
    for m in [dean, *cardinals, *devils]:
        cfg.provider_for(m)  # validates provider names
    return cfg
