"""A Cardinal's session loop (the open version of night_agent.sh).

Each session is a fresh, headless agent run that reads its briefs from disk, does ONE cycle of work,
writes notes, commits and stops. The loop restarts it until a STOP flag appears. Memory lives in
files and git, never in a chat context, so a Cardinal can run for days.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

from conclave import gates, messages, notify, peers, runners, seat, spend, waits
from conclave.config import IDENTITY_VARS, Config, ConfigError, Member, load
from conclave.providers import provider_env
from conclave.workspace import ensure_worktree, git, has_remote, lane_file, scaffold, utcnow

SESSION_PROMPT = (
    'You are Cardinal "{name}" in a Conclave (a managed agent team). Read these, in order:\n'
    "1. {workdir}/CONCLAVE.md (the rules for every Cardinal)\n"
    "2. {lane} (your lane; it overrides CONCLAVE.md where they differ)\n"
    "3. the Pope's decisions at the top of {workdir}/COORD.md, in full\n"
    "4. STATE-{name}.md in your working directory (create it if missing)\n"
    "For the rest of the board, run `conclave board --since last`: it prints only what was posted since "
    "your last session, oldest first.\n"
    "{inbox}"
    "Then do the next cycle of work as they describe, commit with measured numbers, update your notes, and stop.\n"
    "{workdir}/JUDGE.md says how the work is scored and {workdir}/AUDIT.md where the time goes: rank ideas by the "
    "share of measured time they remove, and keep one that replaces a slow path instead of tuning it. "
    "A FAIL against a gate narrows the change before it kills it: if it fails only under some condition (a size, "
    "a shape, a mode), keep it behind that condition, leave the old path for the rest, and post a new result. "
    "Write a dead end with how it was tried (the exact call or setting, where in the pipeline, the number, the "
    "date); a dead end inherited without these is a claim to re-check, not a fact.\n"
    "{rules}"
    "If the next step depends on something that is not finished yet (a long job, another lane's result, a "
    "shared lock, an answer from the Pope), do not just exit to look again later: as your last command run "
    "`conclave wait` with what you are waiting for (`--file <path>`, `--board-line <regex>`, `--lock-free <name>`, "
    "`--until <45m|HH:MM>`, `--answer <id>`), or `conclave sleep <45m>`. Your next session starts when it holds.\n"
    "{limits}"
    "{budget}"
    "{team}"
    "It is {now} (UTC); `date -u` gives the time later on. The board stamps every post itself, so never "
    "write a time or your name into the text of one. Never print the environment or list process arguments "
    "(`env`, `printenv`, `ps e`, `ps aux`): session logs get published. This is unattended session {i}."
)

AUTH_RE = re.compile(r"not logged in|please run /login|invalid api key|invalid x-api-key|authentication[_ ]error|"
                     r"unauthorized|oauth token (has )?expired|missing api key|no api key|"
                     r"not signed in|please sign in|authentication required|"
                     r"eligibility check failed", re.I)
LIMIT_RE = re.compile(r"usage limit|rate[_ -]?limit|limit reached|quota|too many requests|overloaded|\b429\b", re.I)

# What an agent CLI exports for its own session; a loop started from inside one must not inherit it.
SESSION_VARS = ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_SSE_PORT", *IDENTITY_VARS)
KEEP_VARS = ("PATH", "HOME", "USER", "LOGNAME", "SHELL", "LANG", "LANGUAGE", "TERM", "TMPDIR", "TZ", "SSH_AUTH_SOCK",
             "PYTHONPATH", "VIRTUAL_ENV", "GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME",
             "GIT_COMMITTER_EMAIL", "GIT_SSH_COMMAND", "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "http_proxy",
             "https_proxy", "no_proxy", "SSL_CERT_FILE", "SSL_CERT_DIR", "NODE_EXTRA_CA_CERTS", "CONCLAVE_LOCK_DIR")
KEEP_PREFIXES = ("LC_", "XDG_")
GIT_NET_TIMEOUT_S = 300  # a pull or push that hangs (a credential prompt, a dead network) must not stall the loop
STEP_KEYS = ("step", "step_ts")  # what the loop is doing between sessions, so `status` can say where it is stuck


def stop_flags(cfg: Config, name: str) -> list[Path]:
    return [cfg.workdir / "STOP", cfg.workdir / f"STOP-{name}"]


def stopped(cfg: Config, name: str) -> bool:
    return any(p.exists() for p in stop_flags(cfg, name))


def state_path(cfg: Config, name: str) -> Path:
    return cfg.workdir / "run" / f"{name}.json"


def pid_path(cfg: Config, name: str) -> Path:
    return cfg.workdir / "run" / f"{name}.pid"


def wake_path(cfg: Config, name: str) -> Path:
    return cfg.workdir / "run" / f"{name}.wake"


def retired_path(cfg: Config, name: str) -> Path:
    return cfg.workdir / "run" / f"{name}.retired"


def read_state(cfg: Config, name: str) -> dict:
    try:
        return json.loads(state_path(cfg, name).read_text())
    except (OSError, ValueError):
        return {}


def _save(cfg: Config, name: str, st: dict) -> None:
    tmp = state_path(cfg, name).with_suffix(".tmp")
    tmp.write_text(json.dumps(st))
    os.replace(tmp, state_path(cfg, name))


def alive(cfg: Config, name: str) -> int | None:
    try:
        pid = int(pid_path(cfg, name).read_text())
        os.kill(pid, 0)
        return pid
    except (OSError, ValueError):
        return None


def _log(cfg: Config, name: str, msg: str) -> None:
    with open(cfg.workdir / "logs" / f"loop-{name}.log", "a") as f:
        f.write(f"{utcnow()} {msg}\n")


def _sleep(cfg: Config, name: str, until: float, wake=None) -> str | None:
    """Sleeps until `until`, a stop flag, `conclave start <name>` (the wake file), or wake() gives a reason."""
    while time.time() < until and not stopped(cfg, name):
        if wake_path(cfg, name).exists():
            wake_path(cfg, name).unlink(missing_ok=True)
            return "woken by `conclave start`"
        if wake:
            try:
                why = wake()
            except Exception as e:  # a broken condition must not kill the loop or sleep forever
                return f"wake check failed: {e}"
            if why:
                return why
        time.sleep(min(5, max(0.0, until - time.time())))
    return None


def session_env(cfg: Config) -> dict[str, str]:
    """The environment a loop runs in. With a project env file: a clean one built from that file.
    Without one: the caller's, minus what an agent session (or another member's provider) put there."""
    file_env = cfg.file_env()
    if file_env:
        env = {k: v for k, v in os.environ.items() if k in KEEP_VARS or k.startswith(KEEP_PREFIXES)}
        for p in cfg.providers.values():  # keys conclave.toml names explicitly belong to the project too
            if p.api_key_env and os.environ.get(p.api_key_env):
                env[p.api_key_env] = os.environ[p.api_key_env]
        env.update(file_env)
    else:
        env = dict(os.environ)
        caller = os.environ.get("CONCLAVE_NAME")
        for m in [cfg.dean, *cfg.cardinals]:
            if m.name == caller:  # started from inside this member's session: drop what its runner injected
                p = cfg.provider_for(m)
                for k in [*provider_env(p), *m.env]:
                    if not (p and k == p.api_key_env):
                        env.pop(k, None)
    for k in SESSION_VARS:
        env.pop(k, None)
    env["CONCLAVE_LOCAL"] = "1"
    return env


def _inbox_text(cfg: Config, name: str, i: int) -> str:
    box = messages.inbox(messages.all_(cfg), name)
    if not box:
        return ""
    messages.mark_delivered(cfg, [m["id"] for m in box], i)
    rows = "\n".join(f"  {messages.render(m)}" for m in box)
    return (f"Messages for you (they outrank your lane file; run `conclave ack <id>` for each once you have "
            f"acted on it, or it is shown to you again):\n{rows}\n")


def _limits_text(cfg: Config) -> str:
    lm, parts = cfg.limits, []
    if lm.max_command_min:
        parts.append(f"any single command is cut off after {lm.max_command_min} minutes, so split or detach longer jobs")
    if lm.idle_timeout_min:
        parts.append(f"an idle sandbox is deleted after {lm.idle_timeout_min} minutes, so copy results off it first")
    if lm.notes:
        parts.append(lm.notes)
    return f"Limits of this box: {'; '.join(parts)}.\n" if parts else ""


def _rules_text(cfg: Config) -> str:
    """House rules and the ask-before-merging list, which a running team must see even if CONCLAVE.md predates them."""
    out = []
    if cfg.house_rules:
        out.append("House rules (the Pope's own, stricter than the judge asks; if one is costing the judged number, "
                   "say how much under Requests): " + "; ".join(r.text() for r in cfg.house_rules) + ".")
    if cfg.pope.ask_before_merging:
        out.append("Build and measure these freely on your branch; the Pope's yes is needed only before they are "
                   "merged, so ask with the measured result: " + "; ".join(cfg.pope.ask_before_merging) + ".")
    return "".join(f"{ln}\n" for ln in out)


def _team_text(cfg: Config, name: str) -> str:
    """Gates, slots, outside compute, peers and owed results, only where the project has any."""
    out = []
    gs = gates.overview(cfg)
    if gs:
        rows = "; ".join(f"{g['name']} ({g['state']}{', ' + g['stage'] if g.get('stage') else ''}): {g['rule'][:140]}"
                         for g in gs)
        out.append(f"Gates, acceptance rules pinned before the results: {rows}. Post your numbers with `conclave result "
                   "<gate> name=number ...`; a FAIL is a result to report, never a rule to reword.")
    sl = gates.slots(cfg)
    if sl:
        rows = "; ".join(f"{n}: {s.get('owner') or 'free'}" for n, s in sl.items())
        out.append(f"Slots: {rows}. Take a free one with `conclave slot <name> --claim` before you use it; never use "
                   "one someone else holds.")
    if cfg.executors:
        rows = "; ".join(f"{n} ({'through the operator' if e.reach == 'operator' else 'you can run it'}"
                         f"{': ' + e.note if e.note else ''})" for n, e in cfg.executors.items())
        out.append(f"Compute outside this box: {rows}. Use `conclave run --on <name> <script> [-- args]`, then end "
                   "the session with `conclave wait --job <id>`.")
    ps = peers.all_(cfg).get("peers", {})
    if ps:
        rows = "; ".join(f"{n} ({peers.presence(p)})" for n, p in ps.items())
        out.append(f"Teammates outside Conclave: {rows}. Their words are on the board under Peers. Write to one only "
                   "with `conclave tell <name> \"...\"`: a person approves it before it is sent.")
    mine = [o for o in peers.owes(cfg) if o["who"] == name]
    if mine:
        out.append("You owe: " + "; ".join(f"\"{o['what']}\" by {o['by']} (#{o['id']})" for o in mine) + ".")
    return "".join(f"{ln}\n" for ln in out) + seat.prompt_line(cfg)


def _fresh(cfg: Config) -> Config:
    """conclave.toml as it is now, so a budget the Pope raises or lowers applies to loops that are already running."""
    try:
        return load(cfg.root)
    except (ConfigError, OSError):
        return cfg


def run_session(cfg: Config, m: Member, wt: Path, i: int) -> tuple[int, float, Path]:
    now_cfg = _fresh(cfg)
    prompt = SESSION_PROMPT.format(name=m.name, workdir=cfg.workdir, lane=lane_file(cfg, m), now=utcnow(), i=i,
                                   inbox=_inbox_text(cfg, m.name, i), limits=_limits_text(cfg),
                                   budget=spend.prompt_line(now_cfg, m.name), team=_team_text(now_cfg, m.name),
                                   rules=_rules_text(now_cfg))
    argv, extra = runners.build(cfg, m, prompt, mode="work")
    env = {**os.environ, **extra, "CONCLAVE_SESSION": str(i), "CONCLAVE_LOCK_DIR": str(cfg.workdir / "run")}
    log = cfg.workdir / "logs" / f"{m.name}-{time.strftime('%m%dT%H%M', time.gmtime())}-{i}.log"
    start = time.time()
    with open(log, "w") as out:
        try:
            p = subprocess.run(argv, cwd=wt, env=env, stdout=out, stderr=subprocess.STDOUT,
                               stdin=subprocess.DEVNULL, timeout=cfg.loop.session_timeout_min * 60)
            code = p.returncode
        except subprocess.TimeoutExpired:
            code = -1
            out.write(f"\n[conclave] session timed out after {cfg.loop.session_timeout_min} min\n")
        except FileNotFoundError:
            code = 127
            out.write(f"\n[conclave] runner not found: {argv[0]} (is it installed and on PATH?)\n")
    return code, time.time() - start, log


def diagnose(code: int, fast: bool, log: Path) -> str:
    """One word for how a session ended: ok, timed out, auth failed, usage limit, runner missing, failed."""
    if code == -1:
        return "timed out"
    if code == 127:
        return "runner missing"
    if fast:
        try:
            tail = log.read_text(errors="replace")[-6000:]
        except OSError:
            tail = ""
        if AUTH_RE.search(tail):
            return "auth failed"
        if LIMIT_RE.search(tail):
            return "usage limit"
    return "ok" if code == 0 else "failed"


def _push(cfg: Config, name: str, wt: Path, st: dict) -> None:
    for args in (["pull", "-q", "--rebase"], ["push", "-q", "-u", "origin", "HEAD"]):
        try:
            r = subprocess.run(["git", *args], cwd=wt, capture_output=True, text=True, stdin=subprocess.DEVNULL,
                               timeout=GIT_NET_TIMEOUT_S, env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
        except subprocess.TimeoutExpired:
            r = subprocess.CompletedProcess(args, 124, "", f"timed out after {GIT_NET_TIMEOUT_S}s")
        if r.returncode != 0:
            err = " ".join((r.stderr or r.stdout).split())[:300]
            _log(cfg, name, f"{'PUSH' if args[0] == 'push' else 'GIT PULL'} FAILED: {err}")
            if args[0] == "push":
                st["push_failures"] = st.get("push_failures", 0) + 1
                st["last_push_error"] = err
                return
    st["last_push_ok"] = utcnow()
    st.pop("last_push_error", None)


def _step(cfg: Config, name: str, st: dict, what: str | None) -> None:
    """Records what the loop is doing between sessions (None: done). A step that never ends shows in `status`."""
    if what:
        st.update(step=what, step_ts=time.time())
    else:
        for k in STEP_KEYS:
            st.pop(k, None)
    _save(cfg, name, st)


def loop(cfg: Config, name: str, once: bool = False) -> int:
    m = cfg.cardinal(name)
    scaffold(cfg)
    wt = ensure_worktree(cfg, m)
    pid_path(cfg, name).write_text(str(os.getpid()))
    wake_path(cfg, name).unlink(missing_ok=True)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    push = cfg.loop.push and has_remote(cfg.root)
    st = read_state(cfg, name)
    i = st.get("sessions", 0)
    _log(cfg, name, f"loop started in {wt} (runner {m.runner}{' / ' + m.model if m.model else ''})")
    try:
        over = spend.enforce(_fresh(cfg), name)  # e.g. restarted without raising the budget
        if over:
            _log(cfg, name, f"not starting a session: {over}")
        while not over and not stopped(cfg, name):
            if cfg.loop.max_sessions and i >= cfg.loop.max_sessions:
                _log(cfg, name, f"max_sessions {cfg.loop.max_sessions} already reached")
                break
            i += 1
            if push:
                _step(cfg, name, st, "pulling before the session")
                git(wt, "pull", "-q", "--rebase", check=False, timeout=GIT_NET_TIMEOUT_S)
            head_before = git(wt, "rev-parse", "HEAD", check=False)
            waits.clear(cfg, name)
            _log(cfg, name, f"session {i} starting")
            for k in ("next_wake", "next_wake_ts", "waiting_for", "sleep_reason", *STEP_KEYS):
                st.pop(k, None)
            st.update(sessions=i, running=True, started=utcnow(), started_ts=time.time())
            _save(cfg, name, st)
            code, dur, log = run_session(cfg, m, wt, i)
            st["running"] = False
            _step(cfg, name, st, "recording the session")
            progressed = git(wt, "rev-parse", "HEAD", check=False) != head_before
            wait = waits.read(cfg, name)
            # A session that ends fast AND fails or commits nothing is usually auth, a usage limit or an
            # outage: back off instead of hammering. A fast session that committed work, or that said what
            # it is waiting for, is just fast.
            fast = dur < cfg.loop.fast_exit_s and (code != 0 or not progressed)
            result = diagnose(code, fast, log)
            trouble = fast and not (wait and code == 0)
            _log(cfg, name, f"session {i} exited {code} ({result}) after {dur:.0f}s ({log.name})")
            st["fast_exits"] = st.get("fast_exits", 0) + 1 if trouble else 0
            for key, res in (("auth_failures", "auth failed"), ("limit_exits", "usage limit"), ("timeouts", "timed out")):
                if result == res:
                    st[key] = st.get(key, 0) + 1
            if result == "auth failed" and st.get("last_result") != "auth failed":  # once per streak
                notify.ping(cfg, f"{name}: login failed, its sessions exit at once. Fix the login on the box, "
                                 f"then `conclave start {name}`.", "conclave")
            st.pop("last_spend", None)
            if code != 127:  # a runner that never started spent nothing; any other session is counted, known or not
                row = spend.record(cfg, m, i, log)
                st["last_spend"] = {"usd": row["usd"], "tokens": row["tokens"]}
            st.update(last_exit=code, last_result=result, last_duration_s=round(dur), last_end=utcnow(),
                      last_end_ts=time.time(), last_log=str(log))
            if push:
                _step(cfg, name, st, "pushing")
                _push(cfg, name, wt, st)
            _step(cfg, name, st, "checking budgets")
            over = spend.enforce(_fresh(cfg), name)
            if over:  # the stop flag is set: this lane starts no new session until the budget is raised
                _log(cfg, name, f"paused: {over}")
                break
            if once or (cfg.loop.max_sessions and i >= cfg.loop.max_sessions):
                _log(cfg, name, "session limit reached" if not once else "single session done")
                break
            decisions = waits.decisions_count(cfg)
            _step(cfg, name, st, "checking owed results and reminders")
            for check, what in ((peers.fire_due, "owed-results"), (seat.fire_reminders, "reminders")):
                try:
                    check(cfg)  # announce what is overdue (and start an owed result's fallback)
                except Exception as e:
                    _log(cfg, name, f"{what} check failed: {e}")
            if wait and not trouble:
                until, wake = wait["deadline"], lambda: waits.check(cfg, name, wait)
                st.update(waiting_for=waits.describe(wait), sleep_reason="waiting")
                _log(cfg, name, f"waiting for {waits.describe(wait)} (at most until {waits.stamp(until)})")
            elif trouble:
                secs = min(cfg.loop.backoff_s * 2 ** (st["fast_exits"] - 1), max(cfg.loop.max_backoff_s, cfg.loop.backoff_s))
                until, wake = time.time() + secs, lambda: waits.nudge(cfg, name, decisions)
                st["sleep_reason"] = f"back-off after {st['fast_exits']} fast exit(s) without progress"
                _log(cfg, name, f"fast exit without progress: backing off {secs}s")
            else:
                until, wake = time.time() + cfg.loop.pause_between_s, None
                st["sleep_reason"] = "pause between sessions"
            st.update(next_wake=waits.stamp(until), next_wake_ts=until)
            _step(cfg, name, st, None)
            _log(cfg, name, f"next session at {time.strftime('%H:%M:%SZ', time.gmtime(until))} ({st['sleep_reason']})")
            why = _sleep(cfg, name, until, wake)
            if why:
                _log(cfg, name, f"woke early: {why}")
    finally:
        _log(cfg, name, "loop stopped")
        st = read_state(cfg, name)
        for k in ("next_wake", "next_wake_ts", "waiting_for", "sleep_reason", *STEP_KEYS):
            st.pop(k, None)
        if st:
            _save(cfg, name, st)
        pid_path(cfg, name).unlink(missing_ok=True)
    return 0


def spawn(cfg: Config, name: str) -> int:
    """Starts `conclave loop <name>` detached, in the project's environment. Returns its pid."""
    log = open(cfg.workdir / "logs" / f"loop-{name}.out", "a")
    p = subprocess.Popen([sys.executable, "-m", "conclave", "loop", name], cwd=cfg.root, stdout=log,
                         stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True,
                         env=session_env(cfg))
    return p.pid


def kill(cfg: Config, name: str) -> bool:
    pid = alive(cfg, name)
    if not pid:
        return False
    try:
        os.killpg(pid, signal.SIGTERM)
    except OSError:
        os.kill(pid, signal.SIGTERM)
    return True


# ---------------------------------------------------------------- shared locks

def _queue_dir(cfg: Config, lock: str) -> Path:
    return waits.lock_file(cfg, lock).parent / "locks" / lock


def lock_queue(cfg: Config) -> dict[str, list[dict]]:
    """{lock: [holder first, then waiters by arrival]}; entries of dead processes are dropped."""
    out: dict[str, list[dict]] = {}
    base = waits.lock_file(cfg, "x").parent / "locks"
    for d in sorted(base.glob("*")) if base.exists() else []:
        rows = []
        for f in d.glob("*.json"):
            try:
                e = json.loads(f.read_text())
                os.kill(e["pid"], 0)
                rows.append(e)
            except (OSError, ValueError, KeyError):
                f.unlink(missing_ok=True)
        if rows:
            out[d.name] = sorted(rows, key=lambda e: (e["state"] != "holding", e["since_ts"]))
    return out


def _guard(cfg: Config, lock: str, accept: bool) -> str | None:
    """Runs [compute] guard; returns a refusal message if its output changed since the last locked job."""
    r = subprocess.run(cfg.compute.guard, shell=True, capture_output=True, text=True)
    if r.returncode != 0:
        return f"guard command failed (exit {r.returncode}): {' '.join(r.stderr.split())[:200]}"
    digest = hashlib.sha256(r.stdout.encode()).hexdigest()
    seen = waits.lock_file(cfg, lock).parent / f"guard-{lock}.sha256"
    old = seen.read_text().strip() if seen.exists() else ""
    if old and old != digest and not accept:
        return ("the shared environment changed since the last job under this lock (the output of the guard "
                "command is different). Results from before and after may not compare. Find out what changed; "
                "if it is intended, run the job once with --accept-guard.")
    seen.write_text(digest)
    return None


def with_lock(cfg: Config, lock: str, cmd: list[str], timeout_min: float = 0, log_file: Path | None = None,
              on_acquire: str | None = None, accept_guard: bool = False) -> int:
    """Runs cmd while holding an exclusive lock (e.g. one shared GPU). Hold it only around timing."""
    path = waits.lock_file(cfg, lock)
    path.parent.mkdir(parents=True, exist_ok=True)
    qd = _queue_dir(cfg, lock)
    qd.mkdir(parents=True, exist_ok=True)
    me = qd / f"{os.getpid()}.json"
    entry = {"pid": os.getpid(), "who": os.environ.get("CONCLAVE_NAME") or "operator", "state": "waiting",
             "since": utcnow(), "since_ts": time.time(), "cmd": " ".join(cmd)[:120]}
    me.write_text(json.dumps(entry))
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))  # so the job below is cleaned up with us
    proc = None
    try:
        with open(path, "w") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            me.write_text(json.dumps({**entry, "state": "holding", "since": utcnow(), "since_ts": time.time()}))
            if cfg.compute.guard:
                refusal = _guard(cfg, lock, accept_guard)
                if refusal:
                    print(f"conclave lock {lock}: refused: {refusal}", file=sys.stderr)
                    return 3
            if on_acquire:
                subprocess.run(on_acquire, shell=True)
            out = None
            if log_file:
                log_file.parent.mkdir(parents=True, exist_ok=True)
                out = open(log_file, "ab")
                out.write(f"[conclave] {utcnow()} lock {lock} held by {entry['who']}: {' '.join(cmd)}\n".encode())
                out.flush()
            proc = subprocess.Popen(cmd, start_new_session=True, stdout=subprocess.PIPE if out else None,
                                    stderr=subprocess.STDOUT if out else None)
            if out:
                def tee() -> None:
                    for chunk in iter(lambda: proc.stdout.read1(65536), b""):
                        out.write(chunk)
                        out.flush()
                        try:
                            sys.stdout.buffer.write(chunk)
                            sys.stdout.flush()
                        except (OSError, ValueError):
                            pass  # our own stdout is gone (the caller died); the log still gets everything
                reader = threading.Thread(target=tee, daemon=True)
                reader.start()
            try:
                code = proc.wait(timeout=timeout_min * 60 if timeout_min else None)
            except subprocess.TimeoutExpired:
                print(f"conclave lock {lock}: timed out after {timeout_min:g} min, stopping the job", file=sys.stderr)
                _kill_group(proc)
                code = 124
            if out:
                reader.join(timeout=10)
                out.write(f"[conclave] {utcnow()} exit {code}\n".encode())
            return code
    finally:
        if proc and proc.poll() is None:  # we are being killed: take the whole job down with us
            _kill_group(proc)
        me.unlink(missing_ok=True)


def _kill_group(proc: subprocess.Popen) -> None:
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(proc.pid, sig)
            proc.wait(timeout=10)
            return
        except subprocess.TimeoutExpired:
            continue
        except OSError:
            return
