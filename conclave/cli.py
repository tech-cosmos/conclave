"""conclave: run a managed agent team from the terminal."""

from __future__ import annotations

import argparse
import json
import os
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path

from conclave import (__version__, devils, gates, jobs, loop, messages, notify, peers, registry, runners, scan, seat,
                      spend, waits)
from conclave.config import CONFIG_NAME, NAME_RE, ConfigError, Config, find_root, load, parse_env
from conclave.providers import ProviderError, chat
from conclave.workspace import (BOARD_SECTIONS, LANE_PLACEHOLDER, board_entries, board_new, board_post, board_section,
                                branch, git, has_remote, is_git_repo, lane_file, local_time, scaffold, section_name,
                                strip_lead_time, unfilled, unpushed, utcnow, worktree)

C = {"b": "\033[1m", "d": "\033[2m", "r": "\033[31m", "g": "\033[32m", "y": "\033[33m", "x": "\033[0m"}
if not sys.stdout.isatty() or os.environ.get("NO_COLOR"):
    C = {k: "" for k in C}


def say(msg: str = "") -> None:
    for k, v in C.items():  # color tokens only; never str.format() text that may hold JSON braces
        msg = msg.replace("{" + k + "}", v)
    print(msg)


# ---------------------------------------------------------------- init

KNOWN_KEYS = [  # env var -> (provider name, kind, base_url, a sensible Devil model)
    ("OPENROUTER_API_KEY", "openrouter", "openai", "https://openrouter.ai/api/v1", "deepseek/deepseek-r1"),
    ("ANTHROPIC_API_KEY", "anthropic", "anthropic", None, "claude-opus-5-5"),
    ("OPENAI_API_KEY", "openai", "openai", os.environ.get("OPENAI_BASE_URL"), os.environ.get("OPENAI_MODEL", "gpt-5")),
    ("GEMINI_API_KEY", "gemini", "openai", "https://generativelanguage.googleapis.com/v1beta/openai", "gemini-3.1-pro-preview"),
    ("DEEPSEEK_API_KEY", "deepseek", "openai", "https://api.deepseek.com", "deepseek-reasoner"),
    ("GROQ_API_KEY", "groq", "openai", "https://api.groq.com/openai/v1", "moonshotai/kimi-k2-instruct"),
]


def ask(q: str, default: str = "", yes: bool = False) -> str:
    if yes:
        return default
    d = f" [{default}]" if default else ""
    try:
        a = input(f"{q}{d}: ").strip()
    except EOFError:
        a = ""
    return a or default


def q(s: str) -> str:
    return json.dumps(s, ensure_ascii=False)


def cmd_init(a: argparse.Namespace) -> int:
    root = Path.cwd()
    if (root / CONFIG_NAME).exists() and not a.force:
        say(f"{{y}}{CONFIG_NAME} already exists.{{x}} Edit it, or re-run with --force.")
        return 1
    if not is_git_repo(root):
        say("{y}Not a git repo.{x} Cardinals work on their own branches, so Conclave needs one.")
        if a.yes or ask("Run `git init` here? (y/n)", "y").lower().startswith("y"):
            subprocess.run(["git", "init", "-q", "-b", "main"], cwd=root, check=True)
            subprocess.run(["git", "commit", "-q", "--allow-empty", "-m", "Start a Conclave"], cwd=root, check=True)
        else:
            return 1
    if not git(root, "rev-parse", "--verify", "--quiet", "HEAD", check=False):
        subprocess.run(["git", "commit", "-q", "--allow-empty", "-m", "Start a Conclave"], cwd=root, check=True)
    base = git(root, "branch", "--show-current", check=False) or "main"

    y = a.yes
    say("\n{b}Start a Conclave.{x} You are the Pope: set the goal, the finish line and the budget.\n")
    name = ask("Name", a.name or root.name.lower().replace(" ", "-"), y)
    goal = ask("Goal", a.goal or "Make <something> measurably better", y)
    done = ask("Done when", a.done_when or "<a number you can measure>", y)
    budget = ask("Budget (money, hours, scarce runs)", a.budget or "2 days, $20 of API calls", y)
    say("{d}Rules come in two kinds: the judge's or organisers' (what is actually checked), and your own house rules "
        "(stricter preferences). The team is told which is which, and you are asked what each house rule costs.{x}")
    judge_rules, house = getattr(a, "rule", None), getattr(a, "house_rule", None)  # None: not given, so ask
    if judge_rules is None:
        judge_rules = [ask("A rule of the judge or the organisers (blank = none for now)", "", y)]
    if house is None:
        house = [ask("A house rule of your own, stricter than the judge asks (blank = none)", "", y)]
    judge_rules, house = [r for r in judge_rules if r.strip()], [r for r in house if r.strip()]

    installed = [r for r in runners.BINARIES if shutil.which(runners.BINARIES[r])]
    keys = [k for k in KNOWN_KEYS if os.environ.get(k[0])]
    say(f"\n{{d}}Agent CLIs found: {', '.join(installed) or 'none'}. "
        f"API keys found: {', '.join(k[0] for k in keys) or 'none'}.{{x}}")
    default_runner = installed[0] if installed else "claude"

    n = int(ask("How many Cardinals (workers)", str(a.cardinals or 2), y) or 2)
    cards = []
    for i in range(n):
        cname = ask(f"  Cardinal {i + 1} name", f"cardinal-{i + 1}", y)
        lane = ask(f"  {cname}'s lane (one line; the Dean refines it)", getattr(a, "lane", None) or "", y)
        runner = ask(f"  {cname} runs on ({'/'.join(runners.AGENT_RUNNERS)})", default_runner, y)
        cheap = getattr(a, "cheap_models", {}).get(runner, "")
        model = ask(f"  {cname} model (blank = the CLI's default)", cheap, y)
        cards.append((cname, lane, runner, model))

    devil_rows = []
    for env, pname, kind, url, model in keys[:2]:
        devil_rows.append((f"{pname}-devil", "api", pname, model))
    for r in ("agy", "codex", "gemini"):
        if r in installed and len(devil_rows) < 3 and r != default_runner:
            devil_rows.append((f"{r}-devil", r, None, DEVIL_MODELS.get(r)))

    lines = [
        "# Conclave: a managed agent team. Docs: https://github.com/tech-cosmos/conclave",
        "# Roles: you are the Pope; the Dean orchestrates; Cardinals work; Devils argue back.",
        "",
        "[conclave]",
        f"name = {q(name)}",
        f"goal = {q(goal)}",
        f"done_when = {q(done)}",
        f"budget = {q(budget)}",
        "# `budget` is words for the agents; nothing is paused for money unless you opt in with a cap below.",
        "# budget_usd = 40       # optional cap: at this spend every lane is paused and you are told",
        "# budget_tokens = 0     # optional cap in tokens (use this, or an API-equivalent budget_usd, on a subscription)",
        "# budget_warn_at = 0.8  # you are warned at this fraction of a cap",
        f"base_branch = {q(base)}",
        "# rules: what the judge or the organisers require. A table form names where it is written:",
        '#   { rule = "loss within 1% of the reference", source = "judge/score.py:88" }',
        "rules = [",
        '  "Real improvements only: no gaming the metric, no editing the benchmark.",',
        *[f"  {q(r)}," for r in judge_rules],
        "]",
        "# house_rules: your own, stricter than the judge asks. Each has a reason and a time to look at it again;",
        "# the Dean tells you what each is likely costing in the judged number.",
        '#   { rule = "bit-identical outputs only", why = "upstream-mergeable", review = "day 3" }',
        "house_rules = [",
        *[f"  {{ rule = {q(r)}, why = \"\", review = \"day 3\" }}," for r in house],
        "]",
        "",
        "[pope]",
        'notify = "desktop"   # none | desktop | ntfy:<topic> | command:<shell cmd using {message}>',
        '# tz = "America/New_York"   # show board times in your timezone (they are stored in UTC)',
        "# ask_before_trying: the team asks you before even starting these (default: rule changes, deleting,",
        "# anything public, new logins, spending past the budget).",
        "# ask_before_merging: built and measured freely on a lane's branch; your yes is needed only before the",
        "# Dean merges it, and the ask comes with the measured result.",
        '# ask_before_merging = ["changes to numerics or outputs", "the core training loop"]',
        "",
        "# ---- Providers: where models live. kind = openai (any OpenAI-compatible URL) or anthropic.",
    ]
    for env, pname, kind, url, _ in keys or [KNOWN_KEYS[0]]:
        lines += [f"[providers.{pname}]", f"kind = {q(kind)}", f"api_key_env = {q(env)}"]
        if url:
            lines.append(f"base_url = {q(url)}")
        lines.append("")
    lines += [
        "# [providers.local]                 # e.g. Ollama / LM Studio / vLLM",
        '# kind = "openai"',
        '# base_url = "http://localhost:11434/v1"',
        "",
        "# ---- The Dean: the orchestrator you talk to (`conclave dean` opens it).",
        "[dean]",
        f"runner = {q(default_runner)}",
        "",
        "# ---- Cardinals: one lane each, own branch (conclave/<name>), headless sessions in a loop.",
        "# runner: claude | codex | gemini | agy | opencode | aider | custom.  provider = \"...\" points it at another API.",
        "# budget_usd = 15 on a Cardinal pauses that lane alone at $15 (claude reports USD; codex, agy only budget_tokens).",
    ]
    for cname, lane, runner, model in cards:
        lines += ["[[cardinals]]", f"name = {q(cname)}", f"lane = {q(lane)}", f"runner = {q(runner)}"]
        if model:
            lines.append(f"model = {q(model)}")
        lines.append("")
    lines += ["# ---- Devils: different models, called for fresh ideas when stuck (`conclave devils \"...\"`)."]
    for dname, runner, prov, model in devil_rows:
        lines += ["[[devils]]", f"name = {q(dname)}", f"runner = {q(runner)}"]
        if prov:
            lines.append(f"provider = {q(prov)}")
        if model:
            lines.append(f"model = {q(model)}")
        lines.append("")
    if not devil_rows:
        lines += ["# [[devils]]", '# name = "skeptic"', '# runner = "api"', '# provider = "openrouter"',
                  '# model = "deepseek/deepseek-r1"', ""]
    lines += [
        "[compute]",
        'backend = "local"     # or "remote" with exec_prefix = ["ssh", "gpu-box"] and remote_dir = "~/repo"',
        'locks = []            # shared scarce things, e.g. ["gpu"]; use: conclave lock gpu -- python bench.py',
        '# guard = "pip freeze | sort"   # run before each locked job; the job is refused if the output changed',
        "",
        "# Keys and logins for the team go in .conclave/env (KEY=value lines, chmod 600; or set env_file under",
        "# [conclave]). Every conclave command reads it, and loops run in an environment built from it.",
        "",
        "# [limits]             # limits of the box itself, told to every agent",
        "# max_command_min = 60     # the provider cuts any command after this long (also the default lock timeout)",
        "# idle_timeout_min = 30    # an idle sandbox is deleted after this long",
        "",
        "[loop]",
        "session_timeout_min = 90",
        "pause_between_s = 30",
        "backoff_s = 900       # after a session that dies fast (auth, usage limit, outage)",
        "max_sessions = 0      # 0 = until paused",
        "push = true           # push each Cardinal's branch after every session (if the repo has a remote)",
        "",
        "[board]",
        "keep = 200            # live lines per section in COORD.md; older ones move to .conclave/board-archive/",
        "max_line = 600        # longer posts are cut, with the full text saved under .conclave/board-notes/",
    ]
    if getattr(a, "demo", False):  # one short session, nothing pushed
        lines = [{"session_timeout_min = 90": "session_timeout_min = 15",
                  "max_sessions = 0      # 0 = until paused": "max_sessions = 1      # demo: one session",
                  }.get(ln, ln) for ln in lines]
        lines = [ln.replace("push = true ", "push = false") if ln.startswith("push = true") else ln for ln in lines]
    (root / CONFIG_NAME).write_text("\n".join(lines) + "\n")
    cfg = load(root)
    scaffold(cfg)
    say(f"\n{{g}}Wrote {CONFIG_NAME} and .conclave/{{x}} (CONCLAVE.md, DEAN.md, COORD.md, JUDGE.md, AUDIT.md, lanes/).")
    if getattr(a, "demo", False):
        return 0
    say("Next: {b}conclave doctor{x}, then let the Dean refine the lanes and run {b}conclave start{x}.")
    say("Or open the Dean: {b}conclave dean{x}")
    return 0


# ---------------------------------------------------------------- demo

DEMO_SLOW = '''import time
def count_primes(n):
    return sum(1 for k in range(2, n) if all(k % d for d in range(2, k)))
t = time.perf_counter(); r = count_primes(6000); print(f"primes={r} seconds={time.perf_counter()-t:.3f}")
'''
DEVIL_MODELS = {"agy": "gemini-4-neon-high"}  # a Devil worth asking; the others use their CLI's default
CHEAP_MODELS = {"claude": "haiku", "codex": "gpt-5-mini", "gemini": "gemini-2.5-flash", "agy": "gemini-4-neon-low"}


def _run_slow(path: Path) -> str:
    r = subprocess.run([sys.executable, "slow.py"], cwd=path, capture_output=True, text=True, timeout=120)
    return (r.stdout or r.stderr).strip()


def cmd_demo(a: argparse.Namespace) -> int:
    """A throwaway repo with one slow script, the real wizard pre-filled, one short Cardinal session, a verdict."""
    import tempfile
    root = Path(a.dir).expanduser() if a.dir else Path(tempfile.mkdtemp(prefix="conclave-demo-"))
    root.mkdir(parents=True, exist_ok=True)
    if any(root.iterdir()):
        say(f"{{r}}{root} is not empty.{{x}} Pick an empty folder, or leave it out for a temp one.")
        return 1
    env = {**os.environ, "GIT_AUTHOR_NAME": os.environ.get("GIT_AUTHOR_NAME", "conclave-demo"),
           "GIT_AUTHOR_EMAIL": os.environ.get("GIT_AUTHOR_EMAIL", "demo@conclave.local")}
    env.setdefault("GIT_COMMITTER_NAME", env["GIT_AUTHOR_NAME"])
    env.setdefault("GIT_COMMITTER_EMAIL", env["GIT_AUTHOR_EMAIL"])
    (root / "slow.py").write_text(DEMO_SLOW)
    for c in (["git", "init", "-q", "-b", "main"], ["git", "add", "-A"], ["git", "commit", "-q", "-m", "A slow script"]):
        subprocess.run(c, cwd=root, check=True, env=env)
    baseline = _run_slow(root)
    say(f"\n{{b}}Conclave demo{{x}} in {{b}}{root}{{x}}")
    say(f"The repo has one slow script. Right now: {{y}}{baseline}{{x}}")
    say("{d}This is the real `conclave init` wizard with demo answers filled in. Press Enter to accept, or type your own.{x}")

    os.chdir(root)
    a.force, a.name, a.cardinals = False, "demo", 1
    a.goal = "Make slow.py at least 20x faster with exactly the same output"
    a.done_when = "slow.py prints the same primes= line in under 1/20 of the baseline time"
    a.budget = "one short session, well under $1"
    a.lane = "Speed up count_primes in slow.py"
    a.rule, a.house_rule = ["The primes= line slow.py prints must not change"], []
    a.cheap_models, a.demo = CHEAP_MODELS, True
    if cmd_init(a):
        return 1
    cfg = load(root)

    say("\n{b}Checking the setup{x}")
    if cmd_doctor(cfg, argparse.Namespace(ping=False)) and not a.yes:
        if not ask("Some checks failed. Start anyway? (y/n)", "n").lower().startswith("y"):
            say(f"Fix them in {root / CONFIG_NAME}, then: cd {root} && conclave start")
            return 1
    c = cfg.cardinals[0]
    if not a.yes and not ask(f"\nStart Cardinal {c.name} for one session ({c.runner}"
                             f"{' / ' + c.model if c.model else ''})? (y/n)", "y").lower().startswith("y"):
        say(f"Whenever you like: cd {root} && conclave start")
        return 0
    cmd_start(cfg, argparse.Namespace(names=[]))
    say("{d}Working. Usually 1-3 minutes. Ctrl-C stops watching; the Cardinal keeps going "
        f"(then: cd {root} && conclave status).{{x}}")
    t0, seen = time.time(), set()
    try:
        time.sleep(3)
        while loop.alive(cfg, c.name):
            for ln in board_section(cfg, "Claims") + board_section(cfg, "Results") + board_section(cfg, "Pings"):
                if ln not in seen and "conclave: started" not in ln:
                    seen.add(ln)
                    say(f"\r  {{g}}board{{x}} {ln.lstrip('- ')}")
            print(f"\r  {int(time.time() - t0)}s ", end="", flush=True)
            time.sleep(2)
    except KeyboardInterrupt:
        say(f"\nStopped watching. The Cardinal is still working: cd {root} && conclave status")
        return 0

    wt = worktree(cfg, c)
    st = loop.read_state(cfg, c.name)
    say(f"\r\n{{b}}Session finished{{x}} in {int(time.time() - t0)}s (exit {st.get('last_exit')})")
    commits = git(wt, "log", "--format=%h %s", f"{cfg.base_branch}..HEAD", check=False).splitlines()
    say("\n".join(f"  commit {ln}" for ln in commits) or "  {r}no commits{x}")
    after = _run_slow(wt) if wt.exists() else "?"
    say(f"  before  {baseline}\n  after   {after}")
    same = baseline.split()[0] == after.split()[0]
    say(f"  output {'{g}unchanged{x}' if same else '{r}CHANGED{x} (not a real win)'}")
    say(f"\nLook around: {{b}}cd {root}{{x}} then {{b}}conclave status{{x}}, {{b}}cat .conclave/COORD.md{{x}}, "
        f"{{b}}conclave end{{x}} for the report.")
    say(f"Done with it: {{b}}rm -rf {root}{{x}}")
    return 0


# ---------------------------------------------------------------- doctor

def cmd_doctor(cfg: Config, a: argparse.Namespace) -> int:
    bad = 0
    signed_in: dict[str, bool] = {}

    def line(ok: bool, what: str, hint: str = "") -> None:
        nonlocal bad
        bad += not ok
        say(f"  {'{g}ok{x}' if ok else '{r}!!{x}'}  {what}" + (f"  {{d}}{hint}{{x}}" if hint and not ok else ""))

    say(f"{{b}}Conclave {cfg.name}{{x}}  ({cfg.root})")
    line(is_git_repo(cfg.root), "git repo")
    line(bool(git(cfg.root, "rev-parse", "--verify", "--quiet", cfg.base_branch, check=False)),
         f"base branch {cfg.base_branch}", "set conclave.base_branch")
    line(has_remote(cfg.root) or not cfg.loop.push, "git remote (for pushing Cardinal branches)",
         "add one, or set loop.push = false")
    line(bool(cfg.goal and "<" not in cfg.goal), "goal is set", "edit [conclave] goal")
    line(bool(cfg.cardinals), "at least one Cardinal")
    ep = cfg.env_path
    if ep:
        line(ep.exists(), f"env file {ep}", "create it, or remove env_file from conclave.toml")
        if ep.exists():
            line(ep.stat().st_mode & 0o077 == 0, "env file is private (chmod 600)", f"chmod 600 {ep}")
            raw = ep.read_text()
            line(not any(v in raw for v in ("CONCLAVE_NAME", "CONCLAVE_ROLE", "CONCLAVE_AS")),
                 "env file sets no identity", "remove CONCLAVE_NAME/ROLE/AS from it: they are ignored (use --as)")
            line(bool(parse_env(raw)), "env file has KEY=value lines")
    for m in [cfg.dean, *cfg.cardinals, *cfg.devils]:
        if m.runner == "api":
            line(True, f"{m.role} {m.name}: api call")
        else:
            line(runners.is_installed(m), f"{m.role} {m.name}: runner {m.runner}",
                 f"install `{runners.binary_for(m)}` or pick another runner")
        if m.runner == "agy" and runners.is_installed(m) and "agy" not in signed_in:
            signed_in["agy"] = _agy_signed_in()
            line(signed_in["agy"], "agy is signed in", "run `agy login` (or `agy login --no-browser` on a headless box)")
        if m.role == "cardinal" and m.runner == "api":
            line(False, f"cardinal {m.name}: runner api has no tools", "use opencode/aider/claude/codex")
        p = cfg.provider_for(m)
        if p and p.api_key_env:
            line(bool(p.api_key), f"{m.role} {m.name}: ${p.api_key_env} for provider {p.name}", "export it")
    _doctor_budget(cfg)
    if a.ping:
        say("{b}Pinging providers{x} (one tiny call each)")
        seen = set()
        for m in cfg.devils:
            if m.runner != "api" or (m.provider, m.model) in seen:
                continue
            seen.add((m.provider, m.model))
            try:
                r = chat(cfg.provider_for(m), m.model or "", "Reply with one word.", "Say ok.", max_tokens=20, timeout=60)
                line(True, f"{m.provider} / {m.model}: {r[:40]!r}")
            except ProviderError as e:
                line(False, f"{m.provider} / {m.model}", str(e)[:200])
    say(f"\n{'{g}All good.{x}' if not bad else f'{{r}}{bad} problem(s).{{x}}'}")
    return 1 if bad else 0


def _agy_signed_in() -> bool:
    """`agy login --status` exits 0 when signed in: an exact check that calls no model."""
    try:
        return subprocess.run(["agy", "login", "--status"], capture_output=True, stdin=subprocess.DEVNULL,
                              timeout=30).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _doctor_budget(cfg: Config) -> None:
    """Says which budgets are enforced, and which lanes they cannot see. Notes, not failures."""
    team = [spend.money(cfg.budget_usd)] if cfg.budget_usd else []
    team += [f"{spend.count(cfg.budget_tokens)} tokens"] if cfg.budget_tokens else []
    say(f"  {{d}}--{{x}}  spend cap: {', '.join(team) if team else 'none (opt in with [conclave] budget_usd or budget_tokens)'}")
    for c in cfg.cardinals:
        reports = runners.SPEND_REPORTS.get(c.runner)
        usd, tokens = c.budget_usd or cfg.budget_usd, c.budget_tokens or cfg.budget_tokens
        if not reports and (usd or tokens):
            say(f"  {{y}}--{{x}}  cardinal {c.name}: runner {c.runner} does not report what it spends, so its "
                "sessions are recorded as unknown and no budget can stop it")
        elif reports == "tokens" and usd and not tokens:
            say(f"  {{y}}--{{x}}  cardinal {c.name}: runner {c.runner} reports tokens but no USD, so only a "
                "budget_tokens can stop it")


# ---------------------------------------------------------------- who is calling

def whoami(cfg: Config, explicit: str | None = None, default: str = "dean") -> str:
    """The author of a post or message. A session's identity is set by its loop (CONCLAVE_NAME together with
    CONCLAVE_SESSION), never by an env file or a sourced shell, so the Pope's posts are not signed "dean"."""
    me = os.environ.get("CONCLAVE_NAME") if os.environ.get("CONCLAVE_SESSION") else None
    explicit = explicit or (None if me else os.environ.get("CONCLAVE_AS"))
    if explicit:
        if not NAME_RE.match(explicit):
            raise ConfigError(f"--as {explicit!r}: use pope, dean or a Cardinal's name")
        if explicit != me and explicit in [c.name for c in cfg.cardinals]:
            raise ConfigError(f"only {explicit}'s own session can act as {explicit}; from outside use --as pope or --as dean")
        return explicit
    return me or default


def my_lane(cfg: Config, what: str) -> str:
    me = os.environ.get("CONCLAVE_NAME") if os.environ.get("CONCLAVE_SESSION") else None
    if not me or me not in [c.name for c in cfg.cardinals]:
        raise ConfigError(f"`conclave {what}` is for a Cardinal inside its own session (it tells that Cardinal's loop "
                          "when to start the next one)")
    return me


def dur(s: float) -> str:
    s = max(0, int(s))
    if s < 90:
        return f"{s}s"
    if s < 5400:
        return f"{s // 60}m"
    return f"{s // 3600}h{s % 3600 // 60:02d}m"


# ---------------------------------------------------------------- start / pause / retire / assign

def retired(cfg: Config, name: str) -> bool:
    return loop.retired_path(cfg, name).exists()


def _names(cfg: Config, names: list[str]) -> list[str]:
    for n in names:
        cfg.cardinal(n)
    return names or [c.name for c in cfg.cardinals if not retired(cfg, c.name)]


def cmd_start(cfg: Config, a: argparse.Namespace) -> int:
    scaffold(cfg)
    names = _names(cfg, a.names)
    if not a.names:
        (cfg.workdir / "STOP").unlink(missing_ok=True)
    started: dict[str, int] = {}
    for n in names:
        (cfg.workdir / f"STOP-{n}").unlink(missing_ok=True)
        loop.retired_path(cfg, n).unlink(missing_ok=True)
        m = cfg.cardinal(n)
        if m.runner == "api":
            say(f"  {{r}}{n}: runner api cannot be a Cardinal (no tools){{x}}")
            continue
        if not runners.is_installed(m):
            say(f"  {{r}}{n}: `{runners.binary_for(m)}` not found{{x}}")
            continue
        over = spend.enforce(cfg, n)  # sets the stop flag again: a budget that is used up starts nothing
        if over:
            say(f"  {{r}}{n}: not started, {over}{{x}}. Raise the budget in {CONFIG_NAME} (the Pope's call), "
                "then start again.")
            continue
        pid = loop.alive(cfg, n)
        if pid:
            st = loop.read_state(cfg, n)
            stuck = _stuck(st)
            if st.get("running"):
                say(f"  {n}: already running (pid {pid}), in session {st.get('sessions')}")
            elif stuck:
                say(f"  {{r}}{n}: its loop (pid {pid}) is not sleeping, it is stuck {stuck}{{x}}, so it cannot be woken. "
                    f"`conclave restart {n}` replaces the loop.")
            else:
                loop.wake_path(cfg, n).touch()
                say(f"  {n}: already running (pid {pid}); woken, its next session starts now")
            continue
        from conclave.workspace import ensure_worktree
        ensure_worktree(cfg, m)
        started[n] = loop.read_state(cfg, n).get("sessions", 0)
        pid = loop.spawn(cfg, n)
        say(f"  {{g}}{n}{{x}}: started (pid {pid}) in {worktree(cfg, m).relative_to(cfg.root)}")
    if started:
        _confirm_started(cfg, started)
        board_post(cfg, "Results", "conclave", f"started {', '.join(started)}")
    return 0


STUCK_S = 600  # a loop that spends this long on one step between sessions (a pull, a push) is stuck


def _stuck(st: dict) -> str:
    """'pushing for 41m' when the loop has been on one step between sessions for too long; '' otherwise."""
    if st.get("running") or st.get("next_wake_ts") or not st.get("step_ts"):
        return ""
    ran = time.time() - st["step_ts"]
    return f"{st.get('step', 'between sessions')} for {dur(ran)}" if ran > STUCK_S else ""


def cmd_restart(cfg: Config, a: argparse.Namespace) -> int:
    """Replaces a lane's loop: for a loop that is alive but not moving. A running session is left alone unless --now."""
    names = _names(cfg, a.names)
    for n in names:
        pid, st = loop.alive(cfg, n), loop.read_state(cfg, n)
        if pid and st.get("running") and not a.now:
            say(f"  {n}: session {st.get('sessions')} is running; it was not touched. `conclave restart {n} --now` "
                "kills it too.")
            continue
        if pid:
            loop.kill(cfg, n)
            for _ in range(50):
                if not loop.alive(cfg, n):
                    break
                time.sleep(0.2)
            else:
                os.kill(pid, 9)
            loop.pid_path(cfg, n).unlink(missing_ok=True)
            say(f"  {n}: stopped loop {pid}" + (f" (it was stuck {_stuck(st)})" if _stuck(st) else ""))
    started = [n for n in names if not loop.alive(cfg, n)]
    return cmd_start(cfg, argparse.Namespace(names=started)) if started else 0


def _confirm_started(cfg: Config, started: dict[str, int], wait_s: float = 3.0) -> None:
    """A failed login looks like success for the first second: look again, and say what the first session did."""
    time.sleep(wait_s)
    for n, before in started.items():
        st = loop.read_state(cfg, n)
        began = st.get("sessions", 0) > before
        if began and st.get("running"):
            say(f"    {n}: session {st['sessions']} is running")
        elif began and st.get("last_result") == "ok":
            say(f"    {n}: session {st['sessions']} already finished ({st.get('last_duration_s')}s)")
        elif began:
            say(f"    {{r}}{n}: session {st['sessions']} ended at once: {st.get('last_result')}{{x}} "
                f"(exit {st.get('last_exit')}). See `conclave logs {n}`.")
        elif not loop.alive(cfg, n):
            log = cfg.workdir / "logs" / f"loop-{n}.log"
            last = log.read_text().splitlines()[-2:-1] if log.exists() else []
            out = (cfg.workdir / "logs" / f"loop-{n}.out")
            err = out.read_text().strip().splitlines()[-1:] if out.exists() else []
            say(f"    {{r}}{n}: the loop exited without starting a session{{x}}: {' '.join(last + err)[:200]}")
        else:
            say(f"    {n}: loop is up, first session not started yet (check `conclave status`)")


def cmd_pause(cfg: Config, a: argparse.Namespace) -> int:
    names = _names(cfg, a.names)
    scaffold(cfg)
    if not a.names:
        (cfg.workdir / "STOP").touch()
    for n in names:
        (cfg.workdir / f"STOP-{n}").touch()
        if a.now and loop.kill(cfg, n):
            say(f"  {n}: killed")
        else:
            say(f"  {n}: will stop after its current session")
    _check_pushed(cfg, names)
    return 0


def cmd_retire(cfg: Config, a: argparse.Namespace) -> int:
    for n in a.names:
        cfg.cardinal(n)
    scaffold(cfg)
    for n in a.names:
        (cfg.workdir / f"STOP-{n}").touch()
        loop.retired_path(cfg, n).touch()
        if a.now:
            loop.kill(cfg, n)
        say(f"  {n}: retired (hidden from `conclave status`; `conclave start {n}` brings it back)")
    _check_pushed(cfg, a.names)
    return 0


def _check_pushed(cfg: Config, names: list[str]) -> None:
    for n in names:
        u = unpushed(cfg, cfg.cardinal(n))
        if u:
            say(f"  {{y}}{n}: {u}{{x}} (push before deleting any machine)")


def assignment(cfg: Config, c) -> str:
    """One line: what the lane is working on now (the head of its current brief)."""
    lf = lane_file(cfg, c)
    lines = lf.read_text().splitlines() if lf.exists() else []
    for head in ("## Current assignment", "## What this lane is for"):
        if head in lines:
            for ln in lines[lines.index(head) + 1:]:
                if ln.startswith("## "):
                    break
                ln = ln.strip().lstrip("#").strip()
                if ln and not ln.startswith("Assigned ") and LANE_PLACEHOLDER not in ln:
                    return ln
    return c.lane.splitlines()[0] if c.lane else ""


def cmd_assign(cfg: Config, a: argparse.Namespace) -> int:
    c = cfg.cardinal(a.name)
    brief = (sys.stdin.read() if a.file == "-" else Path(a.file).expanduser().read_text()).strip()
    if not brief:
        say("{r}The brief is empty.{x}")
        return 1
    who = whoami(cfg, a.sender)
    scaffold(cfg)
    lf = lane_file(cfg, c)
    old = None
    if lf.exists():
        arch = lf.parent / "archive"
        arch.mkdir(exist_ok=True)
        old = arch / f"{c.name}-{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}.md"
        lf.rename(old)
    lf.write_text(
        f"# Lane: {c.name}\n\nYour branch: `{branch(c)}` (a worktree of the main repo; your working directory).\n\n"
        f"## Current assignment\n\nAssigned {utcnow()} by {who}. This is the whole brief: it replaces every earlier "
        f"one for this lane, and nothing from an older brief still applies unless it is repeated here.\n\n{brief}\n")
    say(f"{{g}}{c.name}{{x}}: new assignment: {assignment(cfg, c)[:100]}")
    if old:
        say(f"  {{d}}old brief archived: {old.relative_to(cfg.root)}{{x}}")
    board_post(cfg, "Results", who, f"assigned {c.name}: {assignment(cfg, c)[:200]}")
    if loop.alive(cfg, c.name) and not loop.read_state(cfg, c.name).get("running"):
        loop.wake_path(cfg, c.name).touch()
    return 0


# ---------------------------------------------------------------- status / health

def _lane_state(cfg: Config, st: dict, pid: int | None, paused: bool, is_retired: bool,
                why: str = "") -> tuple[str, str]:
    """(state, detail). States: working, waiting, sleeping, stalled, paused, retired, dead, finished, not started."""
    now = time.time()
    if pid:
        if st.get("running"):
            ran = now - st.get("started_ts", now)
            if ran > cfg.loop.session_timeout_min * 60 + 300:
                return "stalled", f"session {st.get('sessions')} has run {dur(ran)}, past its time limit"
            return "working", f"session {st.get('sessions')} running for {dur(ran)}"
        nw = st.get("next_wake_ts")
        if nw is None:
            stuck = _stuck(st)
            if stuck:
                return "stalled", f"its loop (pid {pid}) is stuck {stuck}; `conclave restart` replaces it"
            return "sleeping", f"between sessions: {st['step']}" if st.get("step") else "next session starting"
        if now > nw + 120:
            return "stalled", f"its next session is {dur(now - nw)} overdue (loop pid {pid} alive but not moving)"
        if st.get("waiting_for"):
            return "waiting", f"for {st['waiting_for']}; wakes by {st.get('next_wake')} at the latest (in {dur(nw - now)})"
        return "sleeping", f"next session in {dur(nw - now)} ({st.get('sleep_reason', 'pause')})"
    if is_retired:
        return "retired", ""
    if paused:
        return "paused", why  # why: a budget did it (`spend.pause_reason`); empty when someone ran `conclave pause`
    if not st.get("sessions"):
        return "not started", ""
    if cfg.loop.max_sessions and st["sessions"] >= cfg.loop.max_sessions and not st.get("running"):
        return "finished", f"max_sessions {cfg.loop.max_sessions} reached"
    return "dead", ("its loop died in the middle of a session" if st.get("running") else
                    "its loop is not running and nobody paused it") + "; `conclave start` restarts it"


def _last_session(st: dict) -> str:
    if "last_exit" not in st:
        return ""
    res = st.get("last_result") or ("timed out" if st["last_exit"] == -1 else "ok" if st["last_exit"] == 0 else "failed")
    if res == "timed out":
        res = "killed at its time limit"
    elif res != "ok":
        res += f" (exit {st['last_exit']})"
    ago = f", ended {dur(time.time() - st['last_end_ts'])} ago" if st.get("last_end_ts") else ""
    cost = ""
    if "last_spend" in st:
        ls = st["last_spend"]
        cost = ", cost " + (spend.money(ls["usd"]) if ls["usd"] is not None else
                            f"{spend.count(ls['tokens'])} tokens" if ls["tokens"] is not None else "unknown")
    return f"{res} after {dur(st.get('last_duration_s', 0))}{ago}{cost}"


def status_data(cfg: Config, all_: bool = False) -> dict:
    """What `conclave status --json` prints. Field reference: README, "status --json"."""
    out = {"name": cfg.name, "goal": cfg.goal, "now": utcnow(), "stopped": (cfg.workdir / "STOP").exists(),
           "cardinals": []}
    entries = board_entries(cfg)
    msgs = messages.all_(cfg)
    pushing = cfg.loop.push and has_remote(cfg.root)
    money = spend.summary(cfg)
    out["spend"] = {
        **money["team"], "budget_usd": cfg.budget_usd or None, "budget_tokens": cfg.budget_tokens or None,
        "warn_at": cfg.budget_warn_at, "text": spend.describe(money["team"], cfg.budget_usd, cfg.budget_tokens),
        "unknown_lanes": [n for n, t in money["lanes"].items() if t["unknown_sessions"]],
        "devils": {**money["devils"], "text": spend.describe(money["devils"])},  # already inside the totals above
    }
    for c in cfg.cardinals:
        is_retired = retired(cfg, c.name)
        if is_retired and not all_:
            continue
        wt = worktree(cfg, c)
        st = loop.read_state(cfg, c.name)
        pid = loop.alive(cfg, c.name)
        paused = (cfg.workdir / f"STOP-{c.name}").exists()
        last = git(wt, "log", "-1", "--format=%cr: %s", check=False) if wt.exists() else ""
        state_file = wt / f"STATE-{c.name}.md"
        why = spend.pause_reason(cfg, c.name)
        state, detail = _lane_state(cfg, st, pid, paused or out["stopped"], is_retired, why)
        mine = [e for e in entries if e["from"] == c.name]
        now = time.time()
        lane = money["lanes"][c.name]
        out["cardinals"].append({
            "name": c.name, "runner": c.runner, "model": c.model, "pid": pid, "paused": paused,
            "retired": is_retired, "state": state, "detail": detail, **st,
            "paused_reason": why if state == "paused" else None,
            "spend": {**lane, "budget_usd": c.budget_usd or None, "budget_tokens": c.budget_tokens or None,
                      "reports": runners.SPEND_REPORTS.get(c.runner, "unknown"),
                      "text": spend.describe(lane, c.budget_usd, c.budget_tokens)},
            "running_for_s": round(now - st["started_ts"]) if pid and st.get("running") and st.get("started_ts") else None,
            "wakes_in_s": round(st["next_wake_ts"] - now) if pid and st.get("next_wake_ts") else None,
            "last_session": _last_session(st), "assignment": assignment(cfg, c), "last_commit": last,
            "last_board": {k: mine[-1][k] for k in ("section", "at", "text")} if mine else None,
            "inbox": [m["id"] for m in messages.inbox(msgs, c.name)],
            "state_head": state_file.read_text().splitlines()[:3] if state_file.exists() else [],
            "health": {
                "loop_alive": bool(pid), "last_result": st.get("last_result"), "pushing": pushing,
                "fast_exits_in_a_row": st.get("fast_exits", 0),
                "limit_exits": st.get("limit_exits", 0), "auth_failures": st.get("auth_failures", 0),
                "timeouts": st.get("timeouts", 0), "push_failures": st.get("push_failures", 0),
                "last_push_error": st.get("last_push_error"), "last_push_ok": st.get("last_push_ok"),
                "unpushed": unpushed(cfg, c),
            },
        })
    out["asks"] = messages.open_asks(msgs)
    out["messages"] = [m for m in msgs if m["kind"] == "tell" and not m["acked"]]
    out["locks"] = loop.lock_queue(cfg)
    out["gates"] = [{k: v for k, v in g.items() if k != "versions"} for g in gates.overview(cfg)]
    out["slots"] = gates.slots(cfg)
    out["peers"] = {n: {**{k: v for k, v in p.items() if k != "seen"}, "presence": peers.presence(p)}
                    for n, p in peers.all_(cfg).get("peers", {}).items()}
    out["owes"] = peers.owes(cfg)
    out["outbox"] = peers.outbox(cfg)
    out["jobs"] = [j for j in jobs.all_(cfg) if j["state"] in jobs.OPEN]
    out["providers"] = spend.ledger(cfg)
    out["approvals"] = [{k: v for k, v in ap.items() if k != "history"} for ap in seat.approvals(cfg, live_only=True)]
    running = [c["name"] for c in out["cardinals"] if c["pid"]]
    out["briefs_unfilled"] = unfilled(cfg)  # JUDGE.md / AUDIT.md the Dean has not written yet
    out["setup_warnings"] = [f"{n} is still empty and {len(running)} lane(s) are running: the Dean writes it before "
                             "lanes are split (DEAN.md, section 2)" for n in out["briefs_unfilled"]] if running else []
    out["claims"] = board_section(cfg, "Claims")
    out["requests"] = board_section(cfg, "Requests")
    out["pings"] = board_section(cfg, "Pings")[-3:]
    return out


STATE_COLOR = {"working": "g", "waiting": "g", "sleeping": "g", "stalled": "r", "dead": "r", "paused": "y"}


def _health_problems(h: dict, state: str) -> list[str]:
    bad = []
    if state in ("stalled", "dead"):
        bad.append(state)
    if h["last_result"] in ("auth failed", "usage limit", "runner missing", "timed out"):
        bad.append(f"last session: {h['last_result']}")
    if h["fast_exits_in_a_row"] >= 2:
        bad.append(f"{h['fast_exits_in_a_row']} fast exits in a row")
    if h["last_push_error"]:
        bad.append("last push failed")
    return bad


def cmd_status(cfg: Config, a: argparse.Namespace) -> int:
    d = status_data(cfg, all_=a.all)
    if a.json:
        print(json.dumps(d, indent=2))
        return 0
    say(f"{{b}}Conclave {d['name']}{{x}}: {d['goal']}  {{d}}({d['now']}){{x}}")
    for c in d["cardinals"]:
        col = STATE_COLOR.get(c["state"], "d")
        model = f" / {c['model']}" if c["model"] else ""
        detail = ("" if not c["detail"] else f" {c['detail']}" if c["detail"].startswith("for ") else f", {c['detail']}")
        say(f"  {{b}}{c['name']}{{x}} ({c['runner']}{model}): {{{col}}}{c['state']}{{x}}{detail}")
        if c["last_session"]:
            say(f"    {{d}}last session ({c.get('sessions', 0) - bool(c.get('running'))}): {c['last_session']}{{x}}")
        say(f"    {{d}}spend: {c['spend']['text']}{{x}}")
        if c["assignment"]:
            say(f"    {{d}}assignment: {c['assignment'][:110]}{{x}}")
        if c["last_commit"]:
            say(f"    {{d}}last commit {c['last_commit'][:110]}{{x}}")
        if c["last_board"]:
            lb = c["last_board"]
            say(f"    {{d}}last post ({lb['section']}, {lb['at'][11:] or '?'}): {lb['text'][:120]}{{x}}")
        if a.health:
            h = c["health"]
            bad = _health_problems(h, c["state"])
            say(f"    health: {'{r}' + ', '.join(bad) + '{x}' if bad else '{g}ok{x}'}"
                f"  · loop {'alive' if h['loop_alive'] else 'not running'}"
                f" · fast exits in a row {h['fast_exits_in_a_row']} · usage-limit exits {h['limit_exits']}"
                f" · login failures {h['auth_failures']} · time-limit kills {h['timeouts']}"
                + (f" · failed pushes {h['push_failures']} · last good push {h['last_push_ok'] or 'never'}"
                   f" · unpushed: {h['unpushed'] or 'nothing'}" if h["pushing"] else " · pushing is off"))
            if h["last_push_error"]:
                say(f"    {{r}}push error: {h['last_push_error'][:160]}{{x}}")
    if a.health:
        for w in d["setup_warnings"]:
            say(f"  {{y}}{w}{{x}}")
    hidden = sum(retired(cfg, c.name) for c in cfg.cardinals) if not a.all else 0
    if hidden:
        say(f"  {{d}}{hidden} retired lane(s) hidden; --all shows them{{x}}")
    sp = d["spend"]
    used = max([sp[u] / sp[f"budget_{u}"] for u in ("usd", "tokens") if sp[u] is not None and sp[f"budget_{u}"]],
               default=0)
    col = "r" if used >= 1 else "y" if sp["warn_at"] and used >= sp["warn_at"] else "x"
    say(f"{{b}}Team spend{{x}}: {{{col}}}{sp['text']}{{x}}"
        + (f"  {{d}}(of which Devils, {sp['devils']['sessions']} answer(s): {sp['devils']['text']}){{x}}"
           if sp["devils"]["sessions"] else "")
        + (f"  {{d}}(cost unknown for: {', '.join(sp['unknown_lanes'])}){{x}}" if sp["unknown_lanes"] else "")
        + ("" if sp["budget_usd"] or sp["budget_tokens"] else "  {d}(no cap set){x}"))
    if d["asks"]:
        say("{b}Waiting on the Pope{x}  {d}(conclave answer <id> \"...\"){x}")
        for m in d["asks"]:
            say(f"  #{m['id']} {m['from']} ({m['at']}): {m['text'][:200]}")
    if d["messages"]:
        say("{b}Messages not yet acknowledged{x}")
        for m in d["messages"]:
            seen = f"delivered in session {m['delivered']}" if m["delivered"] is not None else "not delivered yet"
            say(f"  #{m['id']} {m['from']} -> {m['to']} ({seen}): {m['text'][:140]}")
    if d["gates"]:
        say("{b}Gates{x}  {d}(rules pinned before the results){x}")
        for g in d["gates"]:
            say(_gate_line(g))
    if d["slots"]:
        say("{b}Slots{x}")
        for name, s in d["slots"].items():
            say(f"  {name}: {_slot_text(s)}")
    if d["peers"]:
        say("{b}Peers{x}")
        for name, p in d["peers"].items():
            say(f"  {name}: {_peer_text(p)}")
    if d["owes"]:
        say("{b}Owed{x}")
        for o in d["owes"]:
            say("  " + _owe_text(o))
    if d["outbox"]:
        say("{b}Outbox{x}  {d}(for peers; nothing is posted until: conclave peer send <id>){x}")
        for o in d["outbox"]:
            say(f"  #{o['id']} {o['from']} -> {o['to']} ({o['repo']}#{o['issue']}): {o['text'][:140]}")
    if d["jobs"]:
        say("{b}Jobs{x}")
        for j in d["jobs"]:
            say(("  {y}" if j["state"] == "requested" and j["reach"] == "operator" else "  ") + jobs.describe(j) + "{x}")
    if d["providers"]:
        say("{b}Provider spend{x}  {d}(recorded by hand: conclave spend <provider> <amount>){x}")
        for r in d["providers"]:
            say("  " + spend.ledger_text(r))
    if d["approvals"]:
        say("{b}Approvals in force{x}  {d}(conclave approve){x}")
        for ap in d["approvals"]:
            low = ap["left"] is not None and ap["budget"] and ap["left"] <= 0.2 * ap["budget"]
            say(f"  {'{y}' if low else ''}{seat.approval_text(ap)}{'{x}' if low else ''}")
    if d["locks"]:
        say("{b}Locks{x}")
        for name, rows in d["locks"].items():
            parts = [f"{e['who']} {'holds it' if e['state'] == 'holding' else 'waiting'} "
                     f"{dur(time.time() - e['since_ts'])} ({e['cmd'][:40]})" for e in rows]
            say(f"  {name}: {'; '.join(parts)}")
    for k in ("claims", "requests", "pings"):
        if d[k]:
            say(f"{{b}}{k.title()}{{x}}")
            for ln in d[k][-8:]:
                say(f"  {ln[:140]}")
    return 0


def cmd_end(cfg: Config, a: argparse.Namespace) -> int:
    (cfg.workdir / "STOP").touch()
    say("Stop flag set: every Cardinal stops after its current session.")
    if a.now:
        for c in cfg.cardinals:
            if loop.kill(cfg, c.name):
                say(f"  {c.name}: killed")
    _watch_stop(cfg)
    _check_pushed(cfg, [c.name for c in cfg.cardinals])
    hits = scan.scan(cfg)
    if hits:
        say(f"{{y}}{len(hits)} possible secret(s) in session logs{{x}} ({len({h[0] for h in hits})} file(s)). "
            "Before publishing them: {b}conclave logs --scan{x}, then {b}conclave logs --scan --redact{x}.")
    out = write_report(cfg, Path(a.out) if a.out else None)
    say(f"Report: {{b}}{out}{{x}}")
    return 0


# ---------------------------------------------------------------- watch (the steward on the box)

def watch_report(cfg: Config) -> tuple[str, str]:
    """(markdown report, one-line summary)."""
    d = status_data(cfg)
    entries = board_entries(cfg)
    lines = [f"# Conclave {d['name']}: watch report", "", f"Written {d['now']} by `conclave watch`.", "",
             "## Waiting on the Pope", ""]
    lines += [f"- #{m['id']} {m['from']} ({m['at']}): {m['text']}  \n  answer with `conclave answer {m['id']} \"...\"`"
              for m in d["asks"]] or ["Nothing."]
    lines += ["", "## Lanes", ""]
    counts: dict[str, int] = {}
    trouble = []
    for c in d["cardinals"]:
        counts[c["state"]] = counts.get(c["state"], 0) + 1
        bad = _health_problems(c["health"], c["state"])
        if bad:
            trouble.append(f"{c['name']} {bad[0]}")
        res = [e for e in entries if e["from"] == c["name"] and e["section"] == "Results"]
        claim = [e for e in entries if e["from"] == c["name"] and e["section"] == "Claims"]
        h = c["health"]
        lines += [
            f"### {c['name']}: {c['state']}" + (f" ({c['detail']})" if c["detail"] else ""), "",
            f"- Last result: {res[-1]['at']} {res[-1]['text'][:400]}" if res else "- Last result: none posted",
            f"- Doing: {claim[-1]['text'][:300] if claim else c['assignment'] or '(no claim, no assignment)'}",
            f"- Last session: {c['last_session'] or 'none yet'}",
            f"- Spend: {c['spend']['text']}",
            f"- Health: {', '.join(bad) or 'ok'} (fast exits in a row {h['fast_exits_in_a_row']}, usage-limit exits "
            f"{h['limit_exits']}, login failures {h['auth_failures']}, failed pushes {h['push_failures']}, "
            f"unpushed: {h['unpushed'] or 'nothing'})", "",
        ]
    if d["locks"]:
        lines += ["## Locks", ""]
        lines += [f"- {n}: " + "; ".join(f"{e['who']} {e['state']} {dur(time.time() - e['since_ts'])}" for e in rows)
                  for n, rows in d["locks"].items()]
    for title, rows in (
            ("Gates", [_plain(_gate_line(g)) for g in d["gates"]]),
            ("Peers", [f"{n}: {_peer_text(p)}" for n, p in d["peers"].items()]),
            ("Owed", [_plain(_owe_text(o)) for o in d["owes"]]),
            ("Outbox (waiting for your approval)", [f"#{o['id']} {o['from']} -> {o['to']}: {o['text'][:200]}" for o in d["outbox"]]),
            ("Jobs", [jobs.describe(j) for j in d["jobs"]]),
            ("Slots", [f"{n}: {_slot_text(s)}" for n, s in d["slots"].items()]),
            ("Provider spend", [spend.ledger_text(r) for r in d["providers"]]),
            ("Approvals in force", [seat.approval_text(ap) for ap in d["approvals"]])):
        if rows:
            lines += ["", f"## {title}", "", *[f"- {r.strip()}" for r in rows]]
    if d["spend"]["devils"]["sessions"]:
        lines += ["", "## Devils spend (included in the team's)", "", d["spend"]["devils"]["text"]]
    lines += ["", "## Team spend", "", d["spend"]["text"]
              + (f" (cost unknown for: {', '.join(d['spend']['unknown_lanes'])})" if d["spend"]["unknown_lanes"] else "")]
    summary = ", ".join(f"{n} {s}" for s, n in sorted(counts.items())) or "no lanes"
    if d["spend"]["sessions"]:
        summary += f". Spend: {d['spend']['text']}"
    if trouble:
        summary += f". Trouble: {'; '.join(trouble)}"
    late = [f"{o['who']} ({o['what'][:40]})" for o in d["owes"] if o["overdue_s"]]
    if late:
        summary += f". Overdue: {'; '.join(late)}"
    failed = [g["name"] for g in d["gates"] if g["state"] == "FAIL"]
    if failed:
        summary += f". Gates failing: {', '.join(failed)}"
    waiting = len(d["outbox"]) + sum(j["state"] == "requested" and j["reach"] == "operator" for j in d["jobs"])
    if waiting:
        summary += f". {waiting} outbox message(s) or job request(s) need you"
    if d["asks"]:
        summary += f". {len(d['asks'])} question(s) waiting for you (`conclave asks`)"
    return "\n".join(lines) + "\n", summary


def _plain(s: str) -> str:
    for k in C:
        s = s.replace("{" + k + "}", "")
    return s


def _steward(cfg: Config) -> None:
    """What `watch` does each cycle besides reporting: read the peers' comments, act on overdue results."""
    for step in (peers.sync, peers.fire_due, seat.fire_reminders):
        try:
            step(cfg)
        except Exception as e:  # GitHub down, gh logged out: say so and keep watching
            say(f"{utcnow()} {step.__name__}: {e}")


def _watch_pid(cfg: Config) -> int | None:
    try:
        pid = int((cfg.workdir / "run" / "watch.pid").read_text())
        os.kill(pid, 0)
        return pid
    except (OSError, ValueError):
        return None


def _watch_stop(cfg: Config) -> bool:
    pid = _watch_pid(cfg)
    if pid:
        os.kill(pid, 15)
    (cfg.workdir / "run" / "watch.pid").unlink(missing_ok=True)
    return bool(pid)


def cmd_watch(cfg: Config, a: argparse.Namespace) -> int:
    scaffold(cfg)
    if a.stop:
        say("watch stopped" if _watch_stop(cfg) else "no watch was running")
        return 0
    every = waits.parse_duration(a.every)
    out = cfg.workdir / "WATCH.md"
    if a.detach:
        if _watch_pid(cfg):
            say(f"a watch is already running (pid {_watch_pid(cfg)}); `conclave watch --stop` first")
            return 1
        argv = [sys.executable, "-m", "conclave", "watch", "--every", a.every] + (["--ping"] if a.ping else [])
        p = subprocess.Popen(argv, cwd=cfg.root, stdin=subprocess.DEVNULL, start_new_session=True,
                             stdout=open(cfg.workdir / "logs" / "watch.out", "a"), stderr=subprocess.STDOUT,
                             env=loop.session_env(cfg))
        say(f"watch started (pid {p.pid}): a report every {dur(every)} in {out}"
            f"{', pinged to the Pope' if a.ping else ''}. Stop it with `conclave watch --stop`.")
        return 0
    if not a.once:
        (cfg.workdir / "run" / "watch.pid").write_text(str(os.getpid()))
    try:
        while True:
            _steward(cfg)
            text, summary = watch_report(cfg)
            out.write_text(text)
            if a.ping:
                notify.ping(cfg, summary, "watch", log=False)
            if a.once:
                print(text)
                return 0
            say(f"{utcnow()} {summary}")
            time.sleep(every)
    finally:
        if not a.once:
            (cfg.workdir / "run" / "watch.pid").unlink(missing_ok=True)


# ---------------------------------------------------------------- report

def write_report(cfg: Config, dest: Path | None) -> Path:
    money = spend.summary(cfg)
    lines = [
        "---", f"title: Conclave {cfg.name}", f"created: {utcnow()[:10]}", "tags: [conclave, agent-team]", "---", "",
        f"# Conclave: {cfg.name}", "", f"> **Goal:** {cfg.goal}  ", f"> **Done when:** {cfg.done_when}  ",
        f"> **Budget:** {cfg.budget}  ",
        f"> **Spent:** {spend.describe(money['team'], cfg.budget_usd, cfg.budget_tokens)}", "", "## Cardinals", "",
    ]
    for c in cfg.cardinals:
        wt = worktree(cfg, c)
        st = loop.read_state(cfg, c.name)
        lines += [f"### {c.name} ({c.runner}{' / ' + c.model if c.model else ''})", "",
                  f"Lane: {c.lane or '(see lane file)'}  ",
                  f"Branch: `conclave/{c.name}`, {st.get('sessions', 0)} sessions  ",
                  f"Spend: {spend.describe(money['lanes'][c.name], c.budget_usd, c.budget_tokens)}", ""]
        sf = wt / f"STATE-{c.name}.md"
        if sf.exists():
            lines += ["**Final state:**", "", sf.read_text().strip(), ""]
        if wt.exists():
            log = git(wt, "log", f"{cfg.base_branch}..HEAD", "--format=- %h %s", check=False)
            if log:
                lines += ["**Commits:**", "", log, ""]
    every = board_entries(cfg, archive=True)
    for sec in ("Pope's decisions", "Results", "Handoffs"):
        items = [e["raw"] for e in every if e["section"] == sec]
        if items:
            lines += [f"## {sec}", "", *items, ""]
    rounds = sorted((cfg.workdir / "devils").glob("*.md"))
    if rounds:
        lines += ["## Devils rounds", "", *[f"- {r.name}" for r in rounds], ""]
        if money["devils"]["sessions"]:
            lines += [f"Devils spend (included in the total above): {spend.describe(money['devils'])}", ""]
    text = "\n".join(lines)
    out = cfg.workdir / "REPORT.md"
    out.write_text(text)
    if dest:
        dest = dest.expanduser()
        target = dest / f"Conclave - {cfg.name}.md" if dest.is_dir() else dest
        target.write_text(text)
        return target
    return out


def cmd_report(cfg: Config, a: argparse.Namespace) -> int:
    say(str(write_report(cfg, Path(a.out) if a.out else None)))
    return 0


# ---------------------------------------------------------------- devils / ping / board / messages

def cmd_devils(cfg: Config, a: argparse.Namespace) -> int:
    brief = Path(a.file).read_text() if a.file else " ".join(a.brief)
    if not brief.strip():
        say("{r}Give the Devils a brief:{x} conclave devils \"we're stuck at X; tried A, B; numbers ...\"")
        return 1
    say(f"Calling {len(a.only or cfg.devils)} Devil(s)...")
    out = devils.round_(cfg, brief, a.only)
    say(f"{{g}}Done:{{x}} {out}")
    if a.print:
        print(out.read_text())
    return 0


def cmd_ping(cfg: Config, a: argparse.Namespace) -> int:
    say(notify.ping(cfg, " ".join(a.message), whoami(cfg, a.sender)))
    return 0


def cmd_board(cfg: Config, a: argparse.Namespace) -> int:
    section = None
    if a.section:
        section = section_name(a.section)
        if not section:
            raise ConfigError(f"no board section {a.section!r}. Sections: {', '.join(BOARD_SECTIONS)} "
                              "(any case, a prefix such as `req`, or `decisions`)")
    if a.text:  # post
        if section == "Pings":
            raise ConfigError("to ping the Pope use `conclave ping \"...\"` (it also logs under Pings)")
        who = whoami(cfg, a.sender, "pope" if section == "Pope's decisions" else "dean")
        _, dropped = strip_lead_time(" ".join(" ".join(a.text).split()))
        board_post(cfg, section, who, " ".join(a.text))
        if dropped:
            say(f"{{d}}dropped the hand-typed time {dropped!r}: the board stamps every post itself{{x}}")
        return 0
    tz = a.tz if a.tz is not None else cfg.pope.tz

    def keep(e: dict) -> bool:
        return (not section or e["section"] == section) and (not a.author or e["from"] == a.author)

    def show(e: dict) -> None:
        text = e["text"] if not a.width or len(e["text"]) <= a.width else e["text"][:a.width] + " …"
        if a.json:
            print(json.dumps({k: e[k] for k in ("section", "at", "from", "text", "archived")}), flush=True)
        else:
            print(f"{local_time(e['at'], tz) or '(no time)':17} [{e['section']}] {e['from'] or '?'}: {text}", flush=True)
    if a.follow:  # one line per new post, as it is posted: a watcher a session can leave running
        seen = {e["id"] for e in board_entries(cfg)}
        if a.since == "last":
            for e in board_new(cfg, whoami(cfg, a.sender, "pope"), peek=a.peek):
                if keep(e):
                    show(e)
        elif a.since:
            t = waits.stamp(waits.parse_time(a.since, past=True))
            for e in board_entries(cfg, archive=True):
                if e["at"][:16] >= t[:16] and keep(e):
                    show(e)
        try:
            while True:
                time.sleep(a.every)
                for e in board_entries(cfg):
                    if e["id"] not in seen:
                        seen.add(e["id"])
                        if keep(e):
                            show(e)
        except KeyboardInterrupt:
            return 0
    # read: every section in time order, or what is new
    if a.since == "last":
        entries = board_new(cfg, whoami(cfg, a.sender, "pope"), peek=a.peek)
    else:
        entries = board_entries(cfg, archive=bool(a.since))
        if a.since:
            t = waits.stamp(waits.parse_time(a.since, past=True))
            entries = [e for e in entries if e["at"][:16] >= t[:16]]
    entries = [e for e in entries if keep(e)]
    if a.n:
        entries = entries[-a.n:]
    if a.json:
        print(json.dumps([{k: e[k] for k in ("section", "at", "from", "text", "archived")} for e in entries], indent=1))
        return 0
    for e in entries:
        show(e)
    if not entries and a.since:
        say("{d}nothing new{x}")
    return 0


def cmd_wait(cfg: Config, a: argparse.Namespace) -> int:
    name = my_lane(cfg, a.command)
    if a.command == "sleep":
        w = waits.register(cfg, name, until=waits.parse_time(a.duration))
    else:
        w = waits.register(
            cfg, name, files=a.file or [], board=a.board_line, lock_free=a.lock_free, answer=a.answer,
            until=waits.parse_time(a.until) if a.until else None, max_s=waits.parse_duration(a.max) if a.max else None,
            job=a.job, gate=a.gate)
    print(f"ok: your next session starts when: {waits.describe(w)}. A message for you or a new Pope's decision "
          f"starts it sooner; it starts at {waits.stamp(w['deadline'])} at the latest. Finish your notes and end "
          "this session now.")
    return 0


def _recipient(cfg: Config, to: str) -> str:
    known = ["dean", "pope", "operator", "all", *[c.name for c in cfg.cardinals], *peers.names(cfg)]
    if to not in known:
        raise ConfigError(f"no one called {to!r} (have: {', '.join(known)})")
    return to


def cmd_tell(cfg: Config, a: argparse.Namespace) -> int:
    if a.to in peers.names(cfg):  # someone outside Conclave: nothing reaches them without a person's say-so
        who, text = whoami(cfg, a.sender), " ".join(a.text)
        p = peers.all_(cfg)["peers"][a.to]
        o = peers.queue(cfg, a.to, who, text, a.issue)
        if o:
            say(f"outbox #{o['id']} for {a.to} ({o['repo']}#{o['issue']}): not posted yet. A person approves it with "
                f"`conclave peer send {o['id']}`.")
            board_post(cfg, "Peers", who, f"-> {a.to} (outbox #{o['id']}, waiting for approval): {text}")
        else:
            m = messages.add(cfg, "tell", who, a.to, text)
            say(f"#{m['id']} for {a.to}: Conclave cannot reach them, so someone relays it by hand and then runs "
                f"`conclave ack {m['id']}`. It stays in `conclave status` until then.")
            board_post(cfg, "Peers", who, f"-> {a.to} (to relay by hand, message #{m['id']}): {text}")
        if p.get("quiet_until") and p["quiet_until"] > time.time():
            say(f"  {{y}}{a.to} is not to be contacted until {waits.stamp(p['quiet_until'])}{{x}}: hold it until then.")
        return 0
    m = messages.add(cfg, "tell", whoami(cfg, a.sender), _recipient(cfg, a.to), " ".join(a.text))
    say(f"#{m['id']} for {m['to']} from {m['from']}: it is in their next session's opening prompt (a sleeping lane "
        f"is woken for it) and stays in `conclave status` until they run `conclave ack {m['id']}`.")
    return 0


def cmd_ask(cfg: Config, a: argparse.Namespace) -> int:
    who = whoami(cfg, a.sender)
    if a.wait:
        my_lane(cfg, "ask --wait")
    m = messages.add(cfg, "ask", who, "pope", " ".join(a.text), a.recommend or "")
    rec = f"  Recommended: {m['recommend']}." if m.get("recommend") else ""
    how = notify.ping(cfg, f"{who} asks (#{m['id']}): {m['text']}{rec}  Answer: conclave answer {m['id']} \"...\"", who,
                      log=False)
    seat.write_state(cfg)
    print(f"question #{m['id']} is in the Pope's queue ({how}). The answer comes in your session prompt.")
    if a.wait:
        w = waits.register(cfg, who, answer=m["id"])
        print(f"Your next session starts when it is answered ({waits.stamp(w['deadline'])} at the latest). "
              "Finish your notes and end this session now.")
    else:
        print(f"Work on something that does not depend on it, or end with `conclave wait --answer {m['id']}`.")
    return 0


def cmd_asks(cfg: Config, a: argparse.Namespace) -> int:
    items = [m for m in messages.all_(cfg) if m["kind"] == "ask" and (a.all or m["answer"] is None)]
    if a.json:
        print(json.dumps(items, indent=1))
        return 0
    if not items:
        say("{d}no open questions{x}")
    for m in items:
        say(f"{{b}}#{m['id']}{{x}} {m['from']} ({m['at']}): {m['text']}")
        if m.get("recommend"):
            say(f"    recommendation: {m['recommend']}")
        if m["answer"] is not None:
            say(f"    {{d}}{m['answered_by']} ({m['answered_at']}): {m['answer']}{{x}}")
    return 0


def cmd_answer(cfg: Config, a: argparse.Namespace) -> int:
    m = messages.answer(cfg, a.id, " ".join(a.text), whoami(cfg, a.sender, "pope"))
    seat.write_state(cfg)
    say(f"#{m['id']} answered: {m['from']} gets it at its next session start (a waiting lane is woken now).")
    return 0


def cmd_ack(cfg: Config, a: argparse.Namespace) -> int:
    for i in a.ids:
        messages.ack(cfg, i)
    return 0


# ---------------------------------------------------------------- gates / slots

def cmd_gate(cfg: Config, a: argparse.Namespace) -> int:
    if a.name and a.rule:
        g = gates.define(cfg, a.name, a.rule, a.check, whoami(cfg, a.sender), amend=a.amend, stage=a.stage)
        v = g["versions"][-1]
        n = len(g["versions"])
        say(f"{{g}}gate {a.name}{{x}} {'amended (version ' + str(n) + ', the earlier rule stays on record)' if n > 1 else 'pinned'} "
            f"{v['at']} by {v['by']}" + (f" [stage {g['stage']}]" if g.get("stage") else "") + f": {v['rule']}")
        say(f"  judged by Conclave from the numbers: {v['check']}" if v["check"] else
            "  no --check, so a person judges it: conclave gate " + a.name + " --judge pass|fail --why \"...\"")
        board_post(cfg, "Pope's decisions" if v["by"] == "pope" else "Operator" if v["by"] == "operator" else "Results",
                   v["by"], f"gate {a.name} {'AMENDED to' if n > 1 else 'pinned'}"
                   + (f" ({g['stage']})" if g.get("stage") else "") + f": {v['rule']}"
                   + (f" [check: {v['check']}]" if v["check"] else ""))
        return 0
    if a.name and a.stage and not a.judge:
        gates.set_stage(cfg, a.name, a.stage)
        who = whoami(cfg, a.sender)
        say(f"gate {a.name}: stage {a.stage} (the rule is unchanged)")
        board_post(cfg, "Results", who, f"gate {a.name} moved to stage {a.stage}")
        return 0
    if a.name and a.judge:
        r = gates.judge(cfg, a.name, a.judge, a.why or "", whoami(cfg, a.sender), a.result)
        say(f"gate {a.name}, result {r['n']}: {r['verdict'].upper()} (judged by {r['judged_by']})")
        board_post(cfg, "Results", r["judged_by"], f"gate {a.name}: {r['verdict'].upper()} for result {r['n']} by "
                   f"{r['by']} ({gates.numbers(r)})" + (f": {r['why']}" if r["why"] else ""))
        return 0
    items = [g for g in gates.overview(cfg) if not a.name or g["name"] == a.name]
    if a.name and not items:
        raise ConfigError(f"no gate {a.name!r}. Pin one: conclave gate {a.name} --rule \"...\" [--check \"score >= 0.8\"]")
    if a.json:
        print(json.dumps(items, indent=1))
        return 0
    for g in items:
        say(_gate_line(g))
        if a.name:
            for i, v in enumerate(g["versions"], 1):
                say(f"    rule v{i} ({v['at']}, {v['by']}): {v['rule']}" + (f"  [check: {v['check']}]" if v["check"] else ""))
            for r in registry.read(cfg, "gates")["gates"][a.name]["results"]:
                say(f"    result {r['n']} ({r['at']}, {r['by']}, rule v{r['version']}): {gates.numbers(r)} -> "
                    f"{(r['verdict'] or 'not judged').upper()}" + (f" by {r['judged_by']}" if r["judged_by"] else ""))
    if not items:
        say("{d}no gates. Pin a rule before the results are in: conclave gate <name> --rule \"...\"{x}")
    return 0


def _gate_line(g: dict) -> str:
    col = {"PASS": "g", "FAIL": "r"}.get(g["state"], "y")
    last = g["last"]
    s = f"  {{b}}{g['name']}{{x}}" + (f" [{g['stage']}]" if g.get("stage") else "") + f": {{{col}}}{g['state']}{{x}}"
    if last:
        s += f"  {gates.numbers(last)} ({last['by']}, {last['at']})"
    s += f"  {{d}}rule pinned {g['pinned']} by {g['pinned_by']}: {g['rule'][:160]}{{x}}"
    if g["amended"]:
        s += f"  {{y}}rule changed {g['amended']}x, last {g['last_amended']} by {g['amended_by']}{{x}}"
    if g["stale"]:
        s += "  {y}(that result was judged under the earlier rule){x}"
    return s


def cmd_result(cfg: Config, a: argparse.Namespace) -> int:
    who = whoami(cfg, a.sender)
    r = gates.post(cfg, a.gate, a.values, who)
    g = next(g for g in gates.overview(cfg) if g["name"] == a.gate)
    verdict = r["verdict"].upper() if r["verdict"] else "recorded, waits for a person's judgement"
    print(f"gate {a.gate}: {verdict}. Rule (pinned {g['pinned']} by {g['pinned_by']}"
          f"{', amended ' + str(g['amended']) + 'x' if g['amended'] else ''}): {g['rule']}")
    board_post(cfg, "Results", who, f"gate {a.gate}: {verdict} ({gates.numbers(r)}), rule v{r['version']}")
    if r["verdict"] == "fail":
        notify.ping(cfg, f"gate {a.gate} FAILED for {who}: {gates.numbers(r)}. Rule: {g['rule']}", "conclave", log=False)
    return 0


def cmd_slot(cfg: Config, a: argparse.Namespace) -> int:
    changing = (a.owner or a.branch or a.status or a.note or a.free or a.claim or a.entrants is not None
                or a.best is not None)
    if a.name and changing:
        who = whoami(cfg, a.sender)
        s = gates.slot_set(cfg, a.name, who, owner=a.owner, branch=a.branch, status=a.status, note=a.note,
                           free=a.free, claim=a.claim, force=a.force, entrants=a.entrants, best=a.best)
        say(f"slot {a.name}: {_slot_text(s)}")
        board_post(cfg, "Results", who, f"slot {a.name}: {_slot_text(s)}")
        return 0
    slots = {k: v for k, v in gates.slots(cfg).items() if not a.name or k == a.name}
    if a.json:
        print(json.dumps(slots, indent=1))
        return 0
    for name, s in slots.items():
        say(f"  {{b}}{name}{{x}}: {_slot_text(s)}  {{d}}(set {s['at']} by {s['by']}){{x}}")
        for h in s["history"] if a.name else []:
            say(f"    {{d}}before ({h['at']}, {h['by']}): {_slot_text(h)}{{x}}")
    if not slots:
        say("{d}no slots. One place per track, judge or machine: conclave slot <name> --owner <who> [--branch b] [--status s]{x}")
    return 0


def _slot_text(s: dict) -> str:
    return " · ".join(filter(None, [f"owner {s['owner']}" if s.get("owner") else "free",
                                    f"branch {s['branch']}" if s.get("branch") else "", s.get("status") or "",
                                    s.get("note") or "",
                                    f"{s['entrants']} entrant(s)" if s.get("entrants") is not None else "",
                                    f"best published {s['best']}" if s.get("best") else ""]))


# ---------------------------------------------------------------- peers / owed results

def cmd_peer(cfg: Config, a: argparse.Namespace) -> int:
    act = a.action or "list"
    if act == "add":
        issues = [int(n) for n in (a.issues or "").replace("#", "").split(",") if n.strip()]
        p = peers.add(cfg, a.name, a.github, issues, a.login, a.post, a.note)
        say(f"{{g}}peer {a.name}{{x}} added" + (f": reading {p['github']} issues {', '.join(map(str, issues))} onto the "
            f"board (section Peers) at every `conclave peer sync` and `conclave watch` cycle"
            + ("; messages for them wait in the outbox until you approve each" if a.post else
               "; nothing is ever posted to GitHub (add --post to queue messages for your approval)")
            if p["github"] and issues else ". No GitHub bridge: messages for them are relayed by hand."))
    elif act == "set":
        if a.status and a.status not in peers.STATUSES:
            raise ConfigError(f"--status is one of {', '.join(peers.STATUSES)}")
        issues = [int(n) for n in a.issues.replace("#", "").split(",") if n.strip()] if a.issues else None
        p = peers.update(cfg, a.name, status=a.status, note=a.note, issues=issues, login=a.login, github=a.github,
                         until=waits.parse_time(a.until) if a.until else None,
                         quiet_until=waits.parse_time(a.quiet_until) if a.quiet_until else None,
                         post=True if a.post else None)
        say(f"peer {a.name}: {peers.presence(p)}")
        board_post(cfg, "Peers", whoami(cfg, a.sender), f"{a.name} is {peers.presence(p)}")
    elif act == "remove":
        peers.remove(cfg, a.name)
        say(f"peer {a.name} removed")
    elif act == "sync":
        new = peers.sync(cfg, a.name)
        for name, n, words in new:
            say(f"  {name} #{n}: {words}")
        say(f"{len(new)} new comment(s) put on the board" if new else "{d}nothing new{x}")
    elif act == "outbox":
        box = peers.outbox(cfg, pending_only=not a.all)
        for o in box:
            say(f"  {{b}}#{o['id']}{{x}} {o['from']} -> {o['to']} ({o['repo']}#{o['issue']}, {o['at']}, {o['state']}): {o['text']}")
        say("Post one with `conclave peer send <id>`, discard with `conclave peer drop <id>`." if box else "{d}outbox is empty{x}")
    elif act == "send":
        if os.environ.get("CONCLAVE_SESSION"):
            raise ConfigError("posting to a peer is a person's decision: the Pope or the operator runs "
                              "`conclave peer send`, not an agent session. It stays in the outbox.")
        o = peers.send(cfg, _int(a.name, "an outbox id"), whoami(cfg, a.sender, "pope"), force=a.force)
        say(f"{{g}}posted{{x}} to {o['repo']}#{o['issue']}: {o['url']}")
        board_post(cfg, "Peers", o["from"], f"-> {o['to']} (posted to {o['repo']}#{o['issue']}): {o['text']}")
    elif act == "drop":
        peers.drop(cfg, _int(a.name, "an outbox id"))
        say("dropped")
    else:
        d = peers.all_(cfg).get("peers", {})
        if a.json:
            print(json.dumps(d, indent=1))
            return 0
        for name, p in d.items():
            say(f"  {{b}}{name}{{x}}: {_peer_text(p)}")
        if not d:
            say("{d}no peers. A teammate outside Conclave: conclave peer add <name> [--github owner/repo --issues 6,8]{x}")
    return 0


def _int(s: str | None, what: str) -> int:
    if not s or not s.lstrip("#").isdigit():
        raise ConfigError(f"give {what} (a number)")
    return int(s.lstrip("#"))


def _peer_text(p: dict) -> str:
    s = peers.presence(p)
    if p.get("github"):
        s += f" · {p['github']} #{', #'.join(map(str, p['issues']))}" if p.get("issues") else f" · {p['github']}"
        s += f" · last heard {p['last_heard']}" if p.get("last_heard") else " · nothing heard yet"
    return s


def _owe_text(o: dict) -> str:
    now = time.time()
    when = (f"{{r}}OVERDUE by {dur(now - o['by_ts'])}{{x}} (was due {o['by']})" if o.get("overdue_s") else
            f"due {o['by']} (in {dur(o['by_ts'] - now)})") if o["state"] == "open" else o["state"]
    other = o["else_text"] or (f"run: {o['else_run']}" if o["else_run"] else "none")
    return f"#{o['id']} {o['who']} owes \"{o['what']}\", {when}; otherwise: {other}"


def cmd_owe(cfg: Config, a: argparse.Namespace) -> int:
    w = a.words
    if w[:1] in (["done"], ["cancel"]):
        o = peers.settle(cfg, _int(w[1] if len(w) > 1 else None, "the id from `conclave owe`"),
                         "done" if w[0] == "done" else "cancelled", " ".join(w[2:]))
        say(f"#{o['id']} ({o['who']}: {o['what']}): {o['state']}")
        board_post(cfg, "Results", whoami(cfg, a.sender), f"owed #{o['id']} from {o['who']} ({o['what']}): {o['state']}"
                   + (f", {o['note']}" if o["note"] else ""))
        return 0
    if w[:1] == ["check"]:
        fired = peers.fire_due(cfg)
        say(f"{len(fired)} overdue, announced now" if fired else "{d}nothing newly overdue{x}")
        return 0
    if w:
        if len(w) < 2 or not a.by:
            raise ConfigError("usage: conclave owe <who> \"<the result>\" --by <2h|09:30|2026-12-10T12:00Z> "
                              "[--else \"<what happens otherwise>\"] [--else-tell <lane>]")
        if a.else_tell:
            cfg.cardinal(a.else_tell)
        o = peers.owe(cfg, w[0], " ".join(w[1:]), waits.parse_time(a.by), whoami(cfg, a.sender), a.otherwise,
                      a.else_tell, a.else_run)
        say(_owe_text({**o, "overdue_s": 0}))
        say("  {d}It is kept in the project, not in this session: every loop and `conclave watch` checks it.{x}")
        board_post(cfg, "Requests", o["set_by"], f"{o['who']} owes \"{o['what']}\" by {o['by']}"
                   + (f"; otherwise: {o['else_text']}" if o["else_text"] else "") + f" (owed #{o['id']})")
        return 0
    items = peers.owes(cfg, open_only=not a.all)
    if a.json:
        print(json.dumps(items, indent=1))
        return 0
    for o in items:
        say("  " + _owe_text(o))
    if not items:
        say("{d}nothing owed{x}")
    return 0


# ---------------------------------------------------------------- provider spend / jobs / decisions

def cmd_spend(cfg: Config, a: argparse.Namespace) -> int:
    if a.provider:
        if a.amount is None:
            raise ConfigError("usage: conclave spend <provider> <amount in USD> [--owner us|<peer>] [--job <id>] [--note ...]")
        row = spend.ledger_add(cfg, a.provider, a.amount, a.owner, a.job, a.note or "", whoami(cfg, a.sender))
        if row["replaced"] is not None:
            say(f"{{y}}job {a.job} was already recorded at {spend.money(row['replaced'])}{{x}}: replaced, not added twice")
    rows = spend.ledger(cfg)
    team = spend.summary(cfg)["team"]
    if a.json:
        print(json.dumps({"providers": rows, "sessions": team}, indent=1))
        return 0
    for r in rows:
        over = r["left"] is not None and r["left"] < 0
        say(f"  {'{r}' if over else ''}{spend.ledger_text(r)}{'{x}' if over else ''}  {{d}}({r['entries']} entr{'y' if r['entries'] == 1 else 'ies'}){{x}}")
    if not rows:
        say("{d}no provider spend recorded: conclave spend <provider> <amount> [--owner us|<peer>] [--job <id>]{x}")
    say(f"  {{d}}Cardinal sessions (counted by Conclave itself): {spend.describe(team, cfg.budget_usd, cfg.budget_tokens)}{{x}}")
    return 0


def cmd_run(cfg: Config, a: argparse.Namespace) -> int:
    who = whoami(cfg, a.sender)
    j = jobs.run(cfg, a.on, a.script, a.args, who, a.note or "")
    print(jobs.describe(j))
    if j["state"] == "failed":
        print(j["detail"])
        return 1
    if j["reach"] == "operator":
        ex = cfg.executors[a.on]
        notify.ping(cfg, f"job #{j['id']} for {a.on}, requested by {who}: {jobs.describe(j)}. See `conclave job {j['id']}`.",
                    "conclave", log=False)
        board_post(cfg, "Requests", who, f"job #{j['id']} needs the operator, on {a.on}: {jobs.describe(j)}"
                   + (f". {j['note']}" if j["note"] else ""))
        print(f"You cannot reach {a.on}{' (' + ex.note + ')' if ex.note else ''}: the operator runs it and reports back. "
              f"Commit and push the script first. To sleep until it is done: conclave wait --job {j['id']}")
    else:
        print(f"conclave job {j['id']} --status | --logs | --fetch;  to sleep until it is done: conclave wait --job {j['id']} "
              "(someone must mark it: conclave job <id> --done)")
    return 0


def cmd_job(cfg: Config, a: argparse.Namespace) -> int:
    if a.command == "jobs" or a.id is None:
        items = [j for j in jobs.all_(cfg) if getattr(a, "all", False) or j["state"] in jobs.OPEN]
        if getattr(a, "json", False):
            print(json.dumps(items, indent=1))
            return 0
        for j in items:
            say("  " + jobs.describe(j))
        if not items:
            say("{d}no open jobs{x}")
        return 0
    new = ("submitted" if a.submitted else "running" if a.running else "done" if a.done else
           "failed" if a.failed is not None else "cancelled" if a.cancel else None)
    if new:
        j = jobs.report(cfg, a.id, new, ext_id=a.submitted, results=a.results, detail=a.failed or a.note)
        say(jobs.describe(j))
        if new in ("done", "failed"):
            board_post(cfg, "Results", whoami(cfg, a.sender), f"job #{j['id']} on {j['on']} (for {j['by']}): {new}"
                       + (f", results: {j['results']}" if j["results"] else "") + (f". {j['detail']}" if j["detail"] else ""))
        return 0
    for what in ("status", "logs", "fetch"):
        if getattr(a, what) not in (None, False):
            code, out = jobs.ask(cfg, a.id, what, a.fetch if what == "fetch" and a.fetch is not True else None)
            print(out)
            return code
    j = jobs.get(cfg, a.id)
    say(jobs.describe(j))
    ex = cfg.executors.get(j["on"])
    for k in ("script", "args", "branch", "note", "detail", "updated"):
        if j.get(k):
            say(f"  {k}: {j[k] if k != 'args' else shlex.join(j[k])}")
    if ex and j["state"] == "requested":
        say(f"  {{d}}to run it ({ex.note or 'the lane cannot reach this executor'}): {ex.submit or '(no submit command set)'}{{x}}")
        say(f"  {{d}}then: conclave job {j['id']} --submitted <its id>, and later --done --results <where> or --failed \"why\"{{x}}")
    return 0


def role_of(cfg: Config, who: str, peer_names: list[str]) -> str:
    if who in ("pope", "operator", "dean"):
        return {"pope": "the Pope", "operator": "operator", "dean": "Dean"}[who]
    if who in peer_names:
        return "peer"
    if who in [c.name for c in cfg.cardinals]:
        return "Cardinal"
    return "Conclave" if who in ("conclave", "watch") else "?"


def cmd_decisions(cfg: Config, a: argparse.Namespace) -> int:
    """Who decided what, and when: the Pope's decisions, the operator's steering, answers and gate rules, in one list."""
    names = peers.names(cfg)
    rows = [{"at": e["at"], "who": e["from"], "kind": "decision" if e["section"] != "Operator" else "steering",
             "text": e["text"]} for e in board_entries(cfg, archive=True) if e["section"] in ("Pope's decisions", "Operator")]
    rows += [{"at": m["answered_at"], "who": m["answered_by"], "kind": "answer",
              "text": f"to {m['from']} asking \"{m['text']}\": {m['answer']}"}
             for m in messages.all_(cfg) if m["kind"] == "ask" and m["answer"] is not None]
    for ap in seat.approvals(cfg):
        rows.append({"at": ap["at"], "who": ap["by"], "kind": "approval",
                     "text": f"{ap['name']}: {ap['what']}" + (f" (scope {ap['scope']})" if ap["scope"] else "")
                     + (f", recorded by {ap['recorded_by']}" if ap["recorded_by"] != ap["by"] else "")})
        rows += [{"at": h["at"], "who": h["by"], "kind": "approval",
                  "text": f"{ap['name']} changed: {h['change']}" + (f", recorded by {h['recorded_by']}"
                                                                    if h["recorded_by"] != h["by"] else "")}
                 for h in ap["history"]]
    for g in gates.overview(cfg):
        if g["last"] and g["last"]["judged_by"] not in (None, "conclave"):
            r = g["last"]
            rows.append({"at": r["at"], "who": r["judged_by"], "kind": "verdict",
                         "text": f"gate {g['name']}: {r['verdict'].upper()} ({gates.numbers(r)}) {r['why']}"})
    rows.sort(key=lambda r: (r["at"] or "")[:16])
    if a.since:
        t = waits.stamp(waits.parse_time(a.since, past=True))
        rows = [r for r in rows if (r["at"] or "")[:16] >= t[:16]]
    if a.by:
        rows = [r for r in rows if r["who"] == a.by]
    rows = rows[-a.n:] if a.n else rows
    for r in rows:
        r["role"] = role_of(cfg, r["who"], names)
        if r["role"] == "?" and r["kind"] == "approval":
            r["role"] = "human"
    if a.json:
        print(json.dumps(rows, indent=1))
        return 0
    tz = a.tz if a.tz is not None else cfg.pope.tz
    for r in rows:
        print(f"{local_time(r['at'] or '', tz) or '(no time)':20} {r['who'] + ' (' + r['role'] + ')':22} {r['kind']:9} {r['text']}")
    if not rows:
        say("{d}no decisions recorded{x}")
    return 0


# ---------------------------------------------------------------- the operator's seat: state, approvals, handoff

def _not_a_lane(cfg: Config, what: str) -> None:
    me = os.environ.get("CONCLAVE_NAME") if os.environ.get("CONCLAVE_SESSION") else None
    if me in [c.name for c in cfg.cardinals]:
        raise ConfigError(f"{what} is for the Pope, the operator or the Dean, not a Cardinal's session")


def _prompt_arg(a: argparse.Namespace) -> str:
    if a.prompt_file:
        return (sys.stdin.read() if a.prompt_file == "-" else Path(a.prompt_file).expanduser().read_text())
    return a.prompt or ""


def cmd_operator(cfg: Config, a: argparse.Namespace) -> int:
    act, w = a.action or "show", a.args
    if act != "show":
        _not_a_lane(cfg, f"`conclave operator {act}`")
    who = whoami(cfg, a.sender, "operator")
    if act == "note":
        if len(w) < 2:
            raise ConfigError("usage: conclave operator note <limits|decided|entries|notes> \"<text>\"")
        n = seat.note(cfg, w[0], " ".join(w[1:]), who)
        say(f"n{n['id']} under {n['section']}: {n['text']}")
        if n["section"] == "Decided by the human":
            board_post(cfg, "Operator", who, f"recorded a decision of the human: {n['text']}")
    elif act == "close":
        n = seat.close(cfg, _int(w[0].lstrip("n") if w else None, "the note's id (n3 or 3)"), who, a.outcome or "")
        say(f"n{n['id']} closed" + (f": {n['outcome']}" if n["outcome"] else ""))
    elif act in ("schedule", "remind", "watcher"):
        if not w:
            raise ConfigError(f"usage: conclave operator {act} <name> ...")
        at = waits.parse_time(a.at) if act == "remind" and a.at else None
        if act == "remind" and not at:
            raise ConfigError("conclave operator remind <name> --at <when: 2h, 09:30 (UTC), an ISO time> --prompt \"...\"")
        if act == "watcher" and not a.cmd:
            raise ConfigError("conclave operator watcher <name> --cmd \"conclave board --follow --from dean\"")
        if act == "schedule" and not a.cron:
            raise ConfigError("conclave operator schedule <name> --cron \"17 * * * *\" --prompt-file <file>")
        sc = seat.schedule(cfg, w[0], who, cron=a.cron if act == "schedule" else None, at=at,
                           cmd=a.cmd if act == "watcher" else None, prompt=_prompt_arg(a),
                           prompt_file=a.prompt_file if a.prompt_file not in (None, "-") else None, note=a.note or "")
        when = {"cron": f"cron \"{sc['cron']}\"", "once": f"once at {sc['at']}", "watch": f"runs: {sc['cmd']}"}[sc["kind"]]
        say(f"{'replaced' if sc.get('replaced') else 'stored'} {sc['name']} ({when}). It is kept in the project: "
            "`conclave handoff --emit-setup` prints it for the next session"
            + ("; Conclave announces it on the board and to the Pope when it is due." if sc["kind"] == "once" else "."))
    elif act == "drop":
        if not w:
            raise ConfigError("usage: conclave operator drop <name>")
        say(f"dropped {seat.drop(cfg, w[0])['name']}")
    else:
        print(seat.write_state(cfg))
    return 0


def cmd_approve(cfg: Config, a: argparse.Namespace) -> int:
    if not a.name:
        items = seat.approvals(cfg, live_only=not a.all)
        if a.json:
            print(json.dumps(items, indent=1))
            return 0
        for ap in items:
            say(f"  {seat.approval_text(ap)}")
        if not items:
            say("{d}no approvals in force. Record one the human gave: conclave approve <name> \"<what>\" --by <who> "
                "[--scope <branch/path>] [--budget 6h|$200] [--until <when>]{x}")
        return 0
    who = whoami(cfg, a.sender, "operator")
    if a.use:
        ap = seat.use(cfg, a.name, a.use, who, a.note or "")
        say(f"{a.name}: {seat.amount_text(ap['used'], ap['unit'])} used of {seat.amount_text(ap['budget'], ap['unit'])}, "
            f"{seat.amount_text(ap['left'], ap['unit'])} left" + ("  {r}OVER BUDGET: ask the Pope before using more{x}"
                                                                    if ap["left"] < 0 else ""))
        return 0
    _not_a_lane(cfg, "recording or changing an approval")
    if a.revoke:
        ap = seat.revoke(cfg, a.name, who, a.note or "")
        say(f"{a.name}: revoked")
        board_post(cfg, "Operator", who, f"approval {a.name} revoked" + (f": {a.note}" if a.note else ""))
        return 0
    ap, changed = seat.approve(cfg, a.name, who, what=" ".join(a.what) or None, by=a.by, scope=a.scope,
                               budget=a.budget, until=waits.parse_time(a.until) if a.until else None, gate=a.gate)
    say(f"{{g}}approval {a.name}{{x}} {'recorded' if changed == ['new'] else 'changed: ' + '; '.join(changed)}")
    say(f"  {seat.approval_text(ap)}")
    if changed == ["new"]:
        board_post(cfg, "Operator", who, f"approval {a.name} from {ap['by']}: {ap['what']}"
                   + (f" [scope {ap['scope']}]" if ap["scope"] else "")
                   + (f" [budget {seat.amount_text(ap['budget'], ap['unit'])}]" if ap["budget"] is not None else "")
                   + (f" [until {ap['until']}]" if ap["until"] else ""))
    else:
        board_post(cfg, "Operator", who, f"approval {a.name} changed ({ap['by']}): {'; '.join(changed)}")
    return 0


def cmd_handoff(cfg: Config, a: argparse.Namespace) -> int:
    _not_a_lane(cfg, "`conclave handoff`")
    who = whoami(cfg, a.sender, "operator")
    if a.emit_setup:
        print(seat.setup_text(cfg))
        return 0
    if a.resume:
        seat.record_handoff(cfg, "resumed", who, a.model)
        board_post(cfg, "Handoffs", who, f"operator resumed{' on ' + a.model if a.model else ''}")  # wakes no lane
        say(f"{{g}}Recorded: operator resumed{' on ' + a.model if a.model else ''}.{{x}} Now recreate these, then run "
            "`conclave status --health`.\n")
        print(seat.setup_text(cfg))
        return 0
    judgement = (sys.stdin.read() if a.judgement == "-" else a.judgement or "").strip()
    if a.judgement_file:
        judgement = Path(a.judgement_file).expanduser().read_text().strip()
    if judgement or a.to:
        seat.record_handoff(cfg, "handing over", who, a.to, judgement)
    seat.write_state(cfg)
    text = seat.handoff_text(cfg, status_data(cfg), a.to)
    out = cfg.workdir / "HANDOFF.md"
    out.write_text(text)
    targets = [out]
    if a.out:
        dest = Path(a.out).expanduser()
        dest = dest / "HANDOFF.md" if dest.is_dir() else dest
        dest.write_text(text)
        targets.append(dest)
    if a.to:
        board_post(cfg, "Handoffs", who, f"operator handing over to {a.to}; the handoff is {out.relative_to(cfg.root)}")
    if a.print:
        print(text)
    else:
        say(f"Wrote {', '.join(str(t) for t in targets)}" + ("" if judgement or seat.data(cfg).get("judgement") else
            ". Add your judgement (what you would do next, and why): conclave handoff --judgement \"...\""))
    return 0


# ---------------------------------------------------------------- lock / logs / dean

def cmd_lock(cfg: Config, a: argparse.Namespace) -> int:
    if not a.cmd:
        say("usage: conclave lock <name> [--timeout MIN] [--log-dir DIR] [--on-acquire CMD] [--detach] -- <command...>")
        return 2
    timeout = a.timeout if a.timeout is not None else cfg.limits.max_command_min
    log = Path(a.log_file) if a.log_file else None
    log_dir = a.log_dir or (str(cfg.workdir / "logs" / "locks") if a.detach else None)
    if not log and log_dir:
        who = os.environ.get("CONCLAVE_NAME") or "operator"
        log = Path(log_dir).expanduser().resolve() / f"{a.name}-{time.strftime('%m%dT%H%M%S', time.gmtime())}-{who}.log"
    if a.detach:  # the job outlives the session that queued it; pair with `conclave wait --file/--lock-free`
        argv = [sys.executable, "-m", "conclave", "lock", a.name, "--log-file", str(log), "--timeout", str(timeout)]
        argv += (["--on-acquire", a.on_acquire] if a.on_acquire else []) + (["--accept-guard"] if a.accept_guard else [])
        log.parent.mkdir(parents=True, exist_ok=True)
        p = subprocess.Popen([*argv, "--", *a.cmd], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=open(log, "ab"), start_new_session=True)
        print(f"queued for lock {a.name} (pid {p.pid}); it runs when the lock is free, even after this session ends.\n"
              f"log: {log}\nTo sleep until it is done: conclave wait --lock-free {a.name}")
        return 0
    return loop.with_lock(cfg, a.name, a.cmd, timeout_min=timeout, log_file=log, on_acquire=a.on_acquire,
                          accept_guard=a.accept_guard)


def cmd_logs(cfg: Config, a: argparse.Namespace) -> int:
    if a.scan or a.redact:
        hits = scan.scan(cfg, redact=a.redact)
        for f, n, what in hits:
            say(f"  {f.relative_to(cfg.root)}:{n}  {what}")
        if not hits:
            say("{g}No secrets found in .conclave/logs.{x} Checked for the values in the env file and the "
                "configured keys (whole and in part) and for common token shapes.")
        elif a.redact:
            say(f"{{g}}Redacted {len(hits)} place(s).{{x}} A leaked key is still leaked: rotate it.")
        else:
            say(f"{{y}}{len(hits)} place(s).{{x}} `conclave logs --scan --redact` replaces them in the files. "
                "Rotate any key that was printed.")
        return 1 if hits and not a.redact else 0
    if not a.name:
        say("usage: conclave logs <name> [-n N]   or   conclave logs --scan [--redact]")
        return 2
    logs = sorted((cfg.workdir / "logs").glob(f"{a.name}-*.log"), key=lambda p: p.stat().st_mtime)
    if not logs:
        say(f"no session logs for {a.name} yet")
        return 1
    text = logs[-1].read_text(errors="replace").splitlines()
    say(f"{{d}}{logs[-1]}{{x}}")
    print("\n".join(text[-a.n:]))
    return 0


def cmd_loop(cfg: Config, a: argparse.Namespace) -> int:
    return loop.loop(cfg, a.name, once=a.once)


def cmd_dean(cfg: Config, a: argparse.Namespace) -> int:
    scaffold(cfg)
    prompt = (f"You are the Dean of the Conclave \"{cfg.name}\". Read {cfg.workdir}/DEAN.md and follow it. "
              "Start by checking `conclave status` and asking the Pope (me) anything the checklist is missing.")
    r = cfg.dean.runner
    # (the command, the flag that takes the first prompt): that flag goes last, so it takes the prompt as its value
    argv, first = {"claude": (["claude"], []), "codex": (["codex"], []), "gemini": (["gemini"], ["-i"]),
                   "agy": (["agy"], ["-i"]), "opencode": (["opencode"], ["--prompt"])}.get(r, (None, []))
    if not argv:
        say(f"Open your agent and paste:\n\n{prompt}")
        return 0
    if cfg.dean.model:
        argv += ["--model" if r != "codex" else "-m", cfg.dean.model]
    argv += first
    from conclave.providers import provider_env
    os.environ.update(provider_env(cfg.provider_for(cfg.dean)))
    os.environ.update(CONCLAVE_NAME="dean", CONCLAVE_ROLE="dean", CONCLAVE_SESSION="dean")
    os.chdir(cfg.root)
    os.execvp(argv[0], [*argv, prompt])


# ---------------------------------------------------------------- remote forwarding

LOCAL_ONLY = {"init", "dean"}


def forward_remote(cfg: Config, argv: list[str]) -> int:
    inner = f"cd {cfg.compute.remote_dir} && CONCLAVE_LOCAL=1 conclave {shlex.join(argv)}"
    return subprocess.run([*cfg.compute.exec_prefix, "bash", "-lc", shlex.quote(inner)]).returncode


# ---------------------------------------------------------------- main

def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="conclave", description="Run a managed agent team: Dean, Cardinals, Devils.")
    p.add_argument("--version", action="version", version=f"conclave {__version__}")
    s = p.add_subparsers(dest="command", required=True)

    def as_(x: argparse.ArgumentParser) -> None:
        x.add_argument("--as", dest="sender", metavar="NAME",
                       help="who this is from: pope, dean (a Cardinal's name only works inside its own session)")

    i = s.add_parser("init", help="set up conclave.toml and .conclave/ in this repo (wizard)")
    i.add_argument("--yes", "-y", action="store_true", help="accept defaults, no questions")
    i.add_argument("--force", action="store_true")
    for f in ("name", "goal", "done-when", "budget"):
        i.add_argument(f"--{f}")
    i.add_argument("--cardinals", type=int)
    i.add_argument("--rule", action="append", metavar="TEXT", help="a rule of the judge or the organisers (repeatable)")
    i.add_argument("--house-rule", action="append", metavar="TEXT",
                   help="a rule of your own, stricter than the judge asks (repeatable)")

    x = s.add_parser("demo", help="try it: a throwaway repo, the wizard pre-filled, one short Cardinal session")
    x.add_argument("dir", nargs="?", help="an empty folder (default: a new temp folder)")
    x.add_argument("--yes", "-y", action="store_true", help="accept every default, no questions")

    d = s.add_parser("doctor", help="check runners, keys and git")
    d.add_argument("--ping", action="store_true", help="make one tiny call to each Devil's provider")

    for name, hlp in (("start", "start (or resume) Cardinal loops; wakes a sleeping one"), ("resume", "same as start")):
        x = s.add_parser(name, help=hlp)
        x.add_argument("names", nargs="*")
    x = s.add_parser("restart", help="replace a lane's loop (one that is alive but stuck); --now also kills its session")
    x.add_argument("names", nargs="+")
    x.add_argument("--now", action="store_true", help="also kill a session that is running")
    x = s.add_parser("pause", help="stop Cardinals after their current session")
    x.add_argument("names", nargs="*")
    x.add_argument("--now", action="store_true", help="kill the running session too")
    x = s.add_parser("retire", help="stop a Cardinal for good and hide it from status (start brings it back)")
    x.add_argument("names", nargs="+")
    x.add_argument("--now", action="store_true", help="kill the running session too")
    x = s.add_parser("assign", help="give a Cardinal a new brief: replaces its lane file, archives the old one")
    x.add_argument("name")
    x.add_argument("file", help="the brief (markdown), or - for stdin")
    as_(x)
    x = s.add_parser("status", help="who is doing what, what is waiting on the Pope")
    x.add_argument("--json", action="store_true")
    x.add_argument("--health", action="store_true", help="per lane: failed pushes, limit exits, fast exits, unpushed work")
    x.add_argument("--all", action="store_true", help="include retired lanes")
    x = s.add_parser("watch", help="write a report to .conclave/WATCH.md on a schedule (the steward on the box)")
    x.add_argument("--every", default="1h", help="how often, e.g. 30m, 1h (default 1h)")
    x.add_argument("--ping", action="store_true", help="also send each report's one-line summary to the Pope")
    x.add_argument("--once", action="store_true", help="write one report, print it, and exit")
    x.add_argument("--detach", action="store_true", help="keep running in the background")
    x.add_argument("--stop", action="store_true", help="stop the background watch")
    x = s.add_parser("end", help="stop everything, check pushes, write the report")
    x.add_argument("--now", action="store_true")
    x.add_argument("--out", help="also write the report here (a file, or a folder such as your Obsidian vault)")
    x = s.add_parser("report", help="write .conclave/REPORT.md")
    x.add_argument("--out")
    x = s.add_parser("devils", help="call the Devils for fresh ideas")
    x.add_argument("brief", nargs="*")
    x.add_argument("--file", "-f")
    x.add_argument("--only", action="append", metavar="NAME", help="only this Devil (repeat for more)")
    x.add_argument("--print", action="store_true")
    x = s.add_parser("ping", help="notify the Pope (wins, decisions, done)")
    x.add_argument("message", nargs="+")
    x.add_argument("--from", "--as", dest="sender")
    x = s.add_parser("board", help="post a line to a COORD.md section, or read the board in time order",
                     description="Post: conclave board <section> \"<text>\".  Read: conclave board [section] "
                                 "[--since last|2h|09:30|<ISO time>] [--from NAME]. Sections: Decisions (Pope's "
                                 "decisions), Claims, Results, Handoffs, Requests, Pings; any case or prefix.")
    x.add_argument("section", nargs="?")
    x.add_argument("text", nargs="*")
    x.add_argument("--since", metavar="WHEN", help="`last` = since this reader last asked; or 2h, 09:30 (UTC), an ISO time")
    x.add_argument("--from", dest="author", metavar="NAME", help="only posts by this author")
    x.add_argument("--peek", action="store_true", help="with --since last: do not mark what is shown as read")
    x.add_argument("-n", type=int, default=0, help="only the newest N")
    x.add_argument("--width", type=int, default=0, help="cut each post to this many characters")
    x.add_argument("--json", action="store_true")
    x.add_argument("--follow", "-f", action="store_true", help="keep running and print each new post as it comes "
                                                               "(filters apply; a watcher to leave running)")
    x.add_argument("--every", type=float, default=5, help=argparse.SUPPRESS)
    x.add_argument("--tz", metavar="ZONE", help="show times in this timezone, e.g. America/New_York (default: [pope] tz)")
    as_(x)
    x = s.add_parser("wait", help="(Cardinals) sleep until something holds, instead of waking to poll for it")
    x.add_argument("--file", action="append", metavar="PATH", help="this file exists (repeatable)")
    x.add_argument("--board-line", metavar="REGEX", help="someone else posts a board line matching this, from now on")
    x.add_argument("--lock-free", metavar="NAME", help="nobody holds this lock")
    x.add_argument("--until", metavar="WHEN", help="45m, 2h, or HH:MM (UTC)")
    x.add_argument("--answer", type=int, metavar="ID", help="the Pope answered this question")
    x.add_argument("--job", type=int, metavar="ID", help="this job (conclave run) is done or failed")
    x.add_argument("--gate", metavar="NAME", help="a new result is posted for this gate")
    x.add_argument("--max", metavar="DURATION", help="wake anyway after this long (default and cap: loop.max_wait_min)")
    x = s.add_parser("sleep", help="(Cardinals) start the next session after this long, e.g. conclave sleep 45m")
    x.add_argument("duration")
    x = s.add_parser("tell", help="send one lane (or dean, pope, operator, all, a peer) a direct message")
    x.add_argument("to")
    x.add_argument("text", nargs="+")
    x.add_argument("--issue", type=int, help="for a peer with a GitHub bridge: which issue the comment goes on")
    as_(x)
    x = s.add_parser("ask", help="put a question in the Pope's queue (and notify them)")
    x.add_argument("text", nargs="+")
    x.add_argument("--wait", action="store_true", help="(Cardinals) sleep until it is answered")
    x.add_argument("--recommend", metavar="TEXT", help="what you would do: the human can answer \"yes\"")
    as_(x)
    x = s.add_parser("asks", help="questions waiting on the Pope")
    x.add_argument("--all", action="store_true", help="answered ones too")
    x.add_argument("--json", action="store_true")
    x = s.add_parser("answer", help="answer a question: conclave answer <id> \"...\"")
    x.add_argument("id", type=int)
    x.add_argument("text", nargs="+")
    as_(x)
    x = s.add_parser("ack", help="mark messages as read and acted on")
    x.add_argument("ids", type=int, nargs="+")
    x = s.add_parser("gate", help="pin an acceptance rule before the results are in; see PASS / FAIL against it",
                     description="Pin: conclave gate <name> --rule \"...\" [--check \"dev3 >= 0.80 and min_area >= 0\"]. "
                                 "With --check, Conclave judges each result from its numbers; without, a person does "
                                 "(--judge). A pinned rule is never edited: --amend adds a visible new version.")
    x.add_argument("name", nargs="?")
    x.add_argument("--rule", help="the rule, in words")
    x.add_argument("--check", metavar="EXPR", help="the same rule as an expression over the result's numbers")
    x.add_argument("--amend", action="store_true", help="record a changed rule as a new version")
    x.add_argument("--judge", choices=["pass", "fail"], help="a person's verdict on the latest result (no --check)")
    x.add_argument("--why", help="with --judge")
    x.add_argument("--result", type=int, metavar="N", help="with --judge: which result (default: the latest)")
    x.add_argument("--stage", choices=list(gates.STAGES),
                   help="the proof rung this gate stands for: free (local check), cheap (smallest paid run), full "
                        "(the judged measurement); alone, it moves an existing gate to that rung")
    x.add_argument("--json", action="store_true")
    as_(x)
    x = s.add_parser("result", help="post numbers against a gate: conclave result <gate> dev3=0.82 min_area=0.1")
    x.add_argument("gate")
    x.add_argument("values", nargs="+", metavar="name=number")
    as_(x)
    x = s.add_parser("slot", help="who holds which scarce place (a track, a judge slot): list, set, claim, free")
    x.add_argument("name", nargs="?")
    x.add_argument("--owner")
    x.add_argument("--branch")
    x.add_argument("--status")
    x.add_argument("--note")
    x.add_argument("--claim", action="store_true", help="take it for yourself; refused if someone else holds it")
    x.add_argument("--free", action="store_true")
    x.add_argument("--force", action="store_true", help="reassign a slot someone else holds")
    x.add_argument("--entrants", type=int, metavar="N", help="how many have entered this place so far")
    x.add_argument("--best", metavar="RESULT", help="the best published result there, e.g. \"3.2x\"")
    x.add_argument("--json", action="store_true")
    as_(x)
    x = s.add_parser("peer", help="teammates outside Conclave: presence, their GitHub comments, messages for them",
                     description="conclave peer [list] | add <name> [--github owner/repo --issues 6,8 --login gh-user "
                                 "--post] | set <name> [--status active|limited|offline] [--until T] [--quiet-until T] "
                                 "| sync [name] | outbox | send <id> | drop <id> | remove <name>")
    x.add_argument("action", nargs="?", choices=["list", "add", "set", "remove", "sync", "outbox", "send", "drop"])
    x.add_argument("name", nargs="?", help="the peer, or an outbox id for send / drop")
    x.add_argument("--github", metavar="OWNER/REPO")
    x.add_argument("--issues", help="comma-separated issue numbers to read (and post to)")
    x.add_argument("--login", help="their GitHub user: only their comments are read (default: everyone's)")
    x.add_argument("--post", action="store_true", help="queue messages for them as issue comments, each approved by hand")
    x.add_argument("--status")
    x.add_argument("--until", metavar="WHEN", help="when the status ends, e.g. 12h, 22:00, an ISO time")
    x.add_argument("--quiet-until", metavar="WHEN", help="do not contact them before this")
    x.add_argument("--note")
    x.add_argument("--all", action="store_true", help="outbox: sent and dropped ones too")
    x.add_argument("--force", action="store_true", help="send: even during quiet-until")
    x.add_argument("--json", action="store_true")
    as_(x)
    x = s.add_parser("owe", help="a result someone owes by a time, and what happens if it does not come",
                     description="conclave owe <who> \"<result>\" --by <when> [--else \"...\"] [--else-tell <lane>] | "
                                 "conclave owe (list) | conclave owe done <id> [note] | conclave owe cancel <id>")
    x.add_argument("words", nargs="*")
    x.add_argument("--by", metavar="WHEN", help="2h, 09:30 (UTC) or 2026-12-10T12:00Z")
    x.add_argument("--else", dest="otherwise", metavar="TEXT", help="announced on the board and to the Pope when overdue")
    x.add_argument("--else-tell", metavar="LANE", help="also send that to this lane as a message (it wakes for it)")
    x.add_argument("--else-run", metavar="CMD", help="also start this command (only if [pope] else_run = true)")
    x.add_argument("--all", action="store_true")
    x.add_argument("--json", action="store_true")
    as_(x)
    x = s.add_parser("spend", help="money spent with a provider, outside Cardinal sessions: record it, see what is left")
    x.add_argument("provider", nargs="?")
    x.add_argument("amount", nargs="?", type=float, help="USD; negative to correct")
    x.add_argument("--owner", default="us", help="whose account: us (default) or a peer's name")
    x.add_argument("--job", help="the job's id: recording the same job again replaces the amount")
    x.add_argument("--note")
    x.add_argument("--json", action="store_true")
    as_(x)
    x = s.add_parser("run", help="run a script on an executor from conclave.toml: conclave run --on <name> <script> [-- args]")
    x.add_argument("--on", required=True, metavar="EXECUTOR")
    x.add_argument("script")
    x.add_argument("args", nargs="*")
    x.add_argument("--note")
    as_(x)
    x = s.add_parser("jobs", help="open jobs (conclave run)")
    x.add_argument("--all", action="store_true")
    x.add_argument("--json", action="store_true")
    x = s.add_parser("job", help="one job: show it, ask its executor, or report what happened to it")
    x.add_argument("id", type=int, nargs="?")
    x.add_argument("--status", action="store_true", help="run the executor's status command")
    x.add_argument("--logs", action="store_true")
    x.add_argument("--fetch", nargs="?", const=True, metavar="DEST", help="run the fetch command (default dest: results/job-<id>)")
    x.add_argument("--submitted", metavar="ID", help="the operator started it; its id on the executor")
    x.add_argument("--running", action="store_true")
    x.add_argument("--done", action="store_true")
    x.add_argument("--results", metavar="WHERE", help="with --done: a path or URL the lane can read")
    x.add_argument("--failed", metavar="WHY")
    x.add_argument("--cancel", action="store_true")
    x.add_argument("--note")
    as_(x)
    x = s.add_parser("decisions", help="who decided what and when: the Pope, the operator, the Dean, peers")
    x.add_argument("--since", metavar="WHEN")
    x.add_argument("--by", metavar="NAME")
    x.add_argument("-n", type=int, default=0)
    x.add_argument("--json", action="store_true")
    x.add_argument("--tz", metavar="ZONE", help="show times in this timezone (default: [pope] tz)")
    x = s.add_parser("operator", help="the operator's state file, schedules and watchers (kept in the project)",
                     description="conclave operator  (print .conclave/OPERATOR.md) | note <limits|decided|entries|notes> "
                                 "\"...\" | close <n> [--outcome ...] | schedule <name> --cron \"17 * * * *\" --prompt-file F "
                                 "| remind <name> --at <when> --prompt \"...\" | watcher <name> --cmd \"...\" | drop <name>. "
                                 "Questions for the human are `conclave ask --recommend`; approvals are `conclave approve`.")
    x.add_argument("action", nargs="?", choices=["show", "note", "close", "schedule", "remind", "watcher", "drop"])
    x.add_argument("args", nargs="*")
    x.add_argument("--cron", metavar="EXPR", help="schedule: five cron fields, UTC")
    x.add_argument("--at", metavar="WHEN", help="remind: 2h, 09:30 (UTC) or an ISO time")
    x.add_argument("--cmd", metavar="COMMAND", help="watcher: the command the operator session keeps running")
    x.add_argument("--prompt", metavar="TEXT")
    x.add_argument("--prompt-file", metavar="PATH", help="the prompt's full text is stored (- for stdin)")
    x.add_argument("--note")
    x.add_argument("--outcome", metavar="TEXT", help="close: what became of it")
    as_(x)
    x = s.add_parser("approve", help="record what the human approved, with scope, budget and expiry; lanes draw on it",
                     description="conclave approve  (list) | approve <name> \"<what>\" --by <human> [--scope S] "
                                 "[--budget 6h|$200|3 runs] [--until WHEN] [--gate G] | approve <name> --budget 8h "
                                 "(a change, kept on record) | approve <name> --use 1.5h [--note] | approve <name> --revoke")
    x.add_argument("name", nargs="?")
    x.add_argument("what", nargs="*")
    x.add_argument("--by", metavar="WHO", help="the human who approved it")
    x.add_argument("--scope", help="what it covers: a branch, a path, a lane, a provider")
    x.add_argument("--budget", metavar="AMOUNT", help="6h, 30m, $200, 3 runs, 6 H200-h")
    x.add_argument("--until", metavar="WHEN", help="when it expires: 12h, 22:00 (UTC), an ISO time")
    x.add_argument("--gate", help="the gate it goes with")
    x.add_argument("--use", metavar="AMOUNT", help="record what was used (in the budget's unit)")
    x.add_argument("--revoke", action="store_true")
    x.add_argument("--note")
    x.add_argument("--all", action="store_true", help="list: also expired, spent and revoked ones")
    x.add_argument("--json", action="store_true")
    as_(x)
    x = s.add_parser("handoff", help="write HANDOFF.md for the next operator session, from live state",
                     description="Outgoing: conclave handoff --to <model> --judgement \"...\". Incoming: conclave handoff "
                                 "--resume --model <model>. Schedules to recreate: conclave handoff --emit-setup.")
    x.add_argument("--to", metavar="MODEL", help="who takes over; also posts that you are handing over")
    x.add_argument("--judgement", metavar="TEXT", help="what you would do next and why (- for stdin); kept until replaced")
    x.add_argument("--judgement-file", metavar="PATH")
    x.add_argument("--out", help="also write it here (a file or a folder)")
    x.add_argument("--print", action="store_true", help="print it instead of saying where it is")
    x.add_argument("--emit-setup", action="store_true", help="print only the schedules and watchers to recreate")
    x.add_argument("--resume", action="store_true", help="(the new session) record that you took over; print the setup")
    x.add_argument("--model", help="with --resume: the model you run on")
    as_(x)
    x = s.add_parser("lock", help="run a command holding a shared lock, e.g. conclave lock gpu -- python bench.py")
    x.add_argument("name")
    x.add_argument("--timeout", type=float, metavar="MIN", help="stop the job after this long (default: limits.max_command_min)")
    x.add_argument("--log-dir", help="also write the job's output to a log file here")
    x.add_argument("--log-file", help=argparse.SUPPRESS)
    x.add_argument("--on-acquire", metavar="CMD", help="shell command to run first once the lock is held (e.g. clean up "
                                                       "what the previous holder left)")
    x.add_argument("--detach", action="store_true", help="queue the job and return; it runs even if the caller dies")
    x.add_argument("--accept-guard", action="store_true", help="the [compute] guard output changed on purpose: accept it")
    x.add_argument("cmd", nargs="*")
    x = s.add_parser("logs", help="tail a Cardinal's latest session log; --scan checks all logs for secrets")
    x.add_argument("name", nargs="?")
    x.add_argument("-n", type=int, default=40)
    x.add_argument("--scan", action="store_true", help="look for keys and tokens in every session log")
    x.add_argument("--redact", action="store_true", help="with --scan: replace what is found, in place")
    x = s.add_parser("loop", help=argparse.SUPPRESS)
    x.add_argument("name")
    x.add_argument("--once", action="store_true")
    s.add_parser("dean", help="open the Dean (your orchestrator agent) with its playbook")
    return p


HANDLERS = {
    "doctor": cmd_doctor, "start": cmd_start, "resume": cmd_start, "pause": cmd_pause, "status": cmd_status,
    "end": cmd_end, "report": cmd_report, "devils": cmd_devils, "ping": cmd_ping, "board": cmd_board,
    "lock": cmd_lock, "logs": cmd_logs, "loop": cmd_loop, "dean": cmd_dean, "retire": cmd_retire,
    "assign": cmd_assign, "watch": cmd_watch, "wait": cmd_wait, "sleep": cmd_wait, "tell": cmd_tell,
    "ask": cmd_ask, "asks": cmd_asks, "answer": cmd_answer, "ack": cmd_ack, "gate": cmd_gate, "result": cmd_result,
    "slot": cmd_slot, "peer": cmd_peer, "owe": cmd_owe, "spend": cmd_spend, "run": cmd_run, "jobs": cmd_job,
    "job": cmd_job, "decisions": cmd_decisions, "restart": cmd_restart, "operator": cmd_operator,
    "approve": cmd_approve, "handoff": cmd_handoff,
}


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    head, job = argv, []
    if argv[:1] in (["lock"], ["run"]) and "--" in argv:  # everything after -- is the job (or its arguments), flags and all
        k = argv.index("--")
        head, job = argv[:k], argv[k + 1:]
    a = parser().parse_args(head)
    if job:
        setattr(a, "cmd" if a.command == "lock" else "args", job)
    try:
        if a.command == "init":
            return cmd_init(a)
        if a.command == "demo":
            return cmd_demo(a)
        cfg = load(find_root())
        if cfg.compute.backend == "remote" and a.command not in LOCAL_ONLY and not os.environ.get("CONCLAVE_LOCAL"):
            return forward_remote(cfg, argv)
        os.environ.update(cfg.file_env())  # the project's env file applies to every command, sourced or not
        return HANDLERS[a.command](cfg, a) or 0
    except ConfigError as e:
        say(f"{{r}}conclave:{{x}} {e}")
        return 2
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
