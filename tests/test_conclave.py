"""Run: python -m unittest discover tests"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from conclave import config, runners
from conclave.providers import provider_env
from conclave.workspace import board_append, board_section, scaffold

FAKE_AGENT = textwrap.dedent("""\
    #!/bin/bash
    echo "$1" > last_prompt.txt
    echo "s$CONCLAVE_SESSION" >> STATE-$CONCLAVE_NAME.md
    git add -A && git commit -qm "$CONCLAVE_NAME s$CONCLAVE_SESSION: score $CONCLAVE_SESSION"
    "$PYTHON" -m conclave board Results "$CONCLAVE_NAME s$CONCLAVE_SESSION done"
""")


def make_repo(tmp: Path, toml: str) -> Path:
    root = tmp / "repo"
    root.mkdir()
    for cmd in (["git", "init", "-q", "-b", "main"], ["git", "commit", "-q", "--allow-empty", "-m", "init"]):
        subprocess.run(cmd, cwd=root, check=True, env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
                                                       "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"})
    (root / "conclave.toml").write_text(textwrap.dedent(toml))
    return root


BASE = """
[conclave]
name = "t"
goal = "go faster"
done_when = "fast"

[providers.router]
kind = "openai"
base_url = "https://openrouter.ai/api/v1"
api_key_env = "TEST_ROUTER_KEY"

[providers.glm]
kind = "anthropic"
base_url = "https://example.com/anthropic"
api_key_env = "TEST_GLM_KEY"

[[cardinals]]
name = "alpha"
runner = "claude"
model = "sonnet"

[[cardinals]]
name = "beta"
runner = "claude"
provider = "glm"
model = "glm-4.6"

[[cardinals]]
name = "gamma"
runner = "opencode"
model = "openrouter/qwen/qwen3-coder"

[[devils]]
name = "skeptic"
provider = "router"
model = "deepseek/deepseek-r1"

[[devils]]
name = "codex-devil"
runner = "codex"
"""


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.root = make_repo(self.tmp, BASE)

    def test_load(self):
        cfg = config.load(self.root)
        self.assertEqual([c.name for c in cfg.cardinals], ["alpha", "beta", "gamma"])
        self.assertEqual(cfg.devils[0].runner, "api")  # provider without runner -> api
        self.assertEqual(cfg.providers["glm"].kind, "anthropic")

    def test_unknown_provider(self):
        (self.root / "conclave.toml").write_text(BASE + '\n[[devils]]\nname = "x"\nprovider = "nope"\nmodel = "m"\n')
        with self.assertRaises(config.ConfigError):
            config.load(self.root)

    def test_bad_name_and_unknown_key(self):
        (self.root / "conclave.toml").write_text(BASE + '\n[[cardinals]]\nname = "Bad Name"\n')
        with self.assertRaises(config.ConfigError):
            config.load(self.root)
        (self.root / "conclave.toml").write_text(BASE + '\n[[cardinals]]\nname = "ok"\nmodle = "typo"\n')
        with self.assertRaises(config.ConfigError):
            config.load(self.root)

    def test_runner_commands(self):
        cfg = config.load(self.root)
        argv, _ = runners.build(cfg, cfg.cardinal("alpha"), "PROMPT")
        self.assertEqual(argv[:2], ["claude", "-p"])
        self.assertIn("--dangerously-skip-permissions", argv)
        self.assertEqual(argv[-1], "PROMPT")
        argv, _ = runners.build(cfg, cfg.cardinal("gamma"), "PROMPT")
        self.assertEqual(argv, ["opencode", "run", "-m", "openrouter/qwen/qwen3-coder", "PROMPT"])
        argv, _ = runners.build(cfg, cfg.devils[1], "PROMPT", mode="advise")
        self.assertIn("read-only", argv)
        agy = config.Member("neon", "cardinal", "agy", model="gemini-4-neon-high", args=["--effort", "high"])
        argv, _ = runners.build(cfg, agy, "PROMPT")
        self.assertEqual(argv, ["agy", "--dangerously-skip-permissions", "--output-format", "stream-json",
                                "--model", "gemini-4-neon-high", "--effort", "high", "-p", "PROMPT"])
        argv, _ = runners.build(cfg, config.Member("neon", "devil", "agy"), "PROMPT", mode="advise")
        self.assertEqual(argv, ["agy", "--mode", "plan", "--output-format", "json", "-p", runners.AGY_ADVISE_NOTE + "PROMPT"])
        self.assertNotIn("--dangerously-skip-permissions", argv)  # with it, plan mode would only be a request
        with self.assertRaises(config.ConfigError):
            runners.build(cfg, cfg.devils[0], "PROMPT")  # api runner cannot work as an agent

    def test_provider_env_points_claude_code_at_another_api(self):
        os.environ["TEST_GLM_KEY"] = "k1"
        cfg = config.load(self.root)
        _, env = runners.build(cfg, cfg.cardinal("beta"), "P")
        self.assertEqual(env["ANTHROPIC_BASE_URL"], "https://example.com/anthropic")
        self.assertEqual(env["ANTHROPIC_AUTH_TOKEN"], "k1")
        os.environ["TEST_ROUTER_KEY"] = "k2"
        self.assertEqual(provider_env(cfg.providers["router"])["OPENAI_BASE_URL"], "https://openrouter.ai/api/v1")


class BoardTests(unittest.TestCase):
    def test_concurrent_appends_lose_nothing(self):
        tmp = Path(tempfile.mkdtemp())
        cfg = config.load(make_repo(tmp, BASE))
        scaffold(cfg)
        with ThreadPoolExecutor(8) as ex:
            list(ex.map(lambda i: board_append(cfg, "Results", f"line {i}"), range(200)))
        self.assertEqual(len(board_section(cfg, "Results")), 200)
        self.assertTrue(board_section(cfg, "Pope's decisions"))


class LoopTests(unittest.TestCase):
    def test_two_sessions_commit_and_report(self):
        tmp = Path(tempfile.mkdtemp())
        agent = tmp / "agent.sh"
        agent.write_text(FAKE_AGENT)
        agent.chmod(0o755)
        root = make_repo(tmp, f"""
            [conclave]
            name = "loop"
            goal = "g"
            [[cardinals]]
            name = "solo"
            runner = "custom"
            command = ["{agent}", "{{prompt}}"]
            [loop]
            max_sessions = 2
            pause_between_s = 0
            push = false
        """)
        env = {**os.environ, "PYTHON": sys.executable, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
               "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t", "CONCLAVE_LOCAL": "1",
               "PYTHONPATH": str(Path(__file__).resolve().parents[1])}  # works from a plain checkout
        r = subprocess.run([sys.executable, "-m", "conclave", "loop", "solo"], cwd=root, env=env,
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        wt = root / ".conclave/worktrees/solo"
        log = subprocess.run(["git", "log", "--format=%s"], cwd=wt, capture_output=True, text=True).stdout
        self.assertIn("solo s2: score 2", log)
        self.assertIn('Cardinal "solo"', (wt / "last_prompt.txt").read_text())
        st = json.loads((root / ".conclave/run/solo.json").read_text())
        self.assertEqual((st["sessions"], st["last_exit"]), (2, 0))
        cfg = config.load(root)
        self.assertEqual(len(board_section(cfg, "Results")), 2)
        loop_log = (root / ".conclave/logs/loop-solo.log").read_text()
        self.assertIn("next session at", loop_log)  # every sleep says when it ends, a productive exit included
        self.assertIn("(pause between sessions)", loop_log)
        self.assertNotIn("step", st)


GIT_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
CLEAR = ("CONCLAVE_NAME", "CONCLAVE_SESSION", "CONCLAVE_ROLE", "CONCLAVE_AS", "CONCLAVE_ROOT", "CONCLAVE_LOCK_DIR")


def cli(root: Path, *args: str, lane: str | None = None, stdin: str | None = None, **extra: str):
    """Runs `conclave <args>` in root; lane="x" makes the call come from inside x's session."""
    env = {k: v for k, v in os.environ.items() if k not in CLEAR}
    env.update(GIT_ENV, CONCLAVE_LOCAL="1", NO_COLOR="1", PYTHONPATH=str(Path(__file__).resolve().parents[1]), **extra)
    if lane:
        env.update(CONCLAVE_NAME=lane, CONCLAVE_SESSION="1")
    return subprocess.run([sys.executable, "-m", "conclave", *args], cwd=root, env=env, capture_output=True,
                          text=True, timeout=60, input=stdin)


class FeedbackTests(unittest.TestCase):
    """One test per behaviour asked for in the v0.1.1 field feedback."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.root = make_repo(self.tmp, BASE + '\n[board]\nkeep = 20\nmax_line = 80\n[pope]\nnotify = "none"\n')
        self.cfg = config.load(self.root)
        scaffold(self.cfg)

    def test_board_author_is_never_borrowed_from_the_environment(self):
        # a sourced env file that names the Dean must not sign the Pope's posts
        r = cli(self.root, "board", "decisions", "ship the 4-bit run", CONCLAVE_NAME="alpha")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn(" pope: ship the 4-bit run", board_section(self.cfg, "Pope's decisions")[-1])
        cli(self.root, "board", "res", "merged alpha")
        self.assertIn(" dean: merged alpha", board_section(self.cfg, "Results")[-1])
        cli(self.root, "board", "Results", "p95 41 ms", lane="alpha")
        self.assertIn(" alpha: p95 41 ms", board_section(self.cfg, "Results")[-1])
        r = cli(self.root, "board", "results", "forged", "--as", "alpha")  # not alpha's session
        self.assertEqual(r.returncode, 2)
        self.assertEqual(cli(self.root, "board", "nosuch", "x").returncode, 2)

    def test_board_since_last_shows_each_line_once_in_time_order(self):
        cli(self.root, "board", "results", "one", lane="alpha")
        cli(self.root, "board", "requests", "two", lane="beta")
        first = cli(self.root, "board", "--since", "last", lane="gamma").stdout
        self.assertLess(first.index("one"), first.index("two"))
        self.assertIn("[Requests] beta: two", first)
        cli(self.root, "board", "handoffs", "three", lane="alpha")  # same minute as the lines above
        second = cli(self.root, "board", "--since", "last", lane="gamma").stdout
        self.assertIn("three", second)
        self.assertNotIn("one", second)
        only = json.loads(cli(self.root, "board", "--since", "1h", "--from", "beta", "--json").stdout)
        self.assertEqual([(e["section"], e["from"], e["text"]) for e in only], [("Requests", "beta", "two")])

    def test_board_rotates_old_lines_and_caps_long_ones(self):
        from conclave.workspace import board_entries, board_post
        for i in range(40):
            board_post(self.cfg, "Results", "alpha", f"run {i}")
            board_post(self.cfg, "Pope's decisions", "pope", f"decision {i}")
        live = board_section(self.cfg, "Results")
        self.assertLessEqual(len(live), 30)
        self.assertIn("run 39", live[-1])
        self.assertEqual(len(board_section(self.cfg, "Pope's decisions")), 41)  # decisions are never rotated
        texts = [e["text"] for e in board_entries(self.cfg, archive=True) if e["section"] == "Results"]
        self.assertEqual(texts, [f"run {i}" for i in range(40)])  # nothing lost, still in order
        line = board_post(self.cfg, "Results", "alpha", "x" * 500)
        self.assertLess(len(line), 400)
        full = Path(line.split("full text: ")[1].rstrip(")"))
        self.assertEqual(full.read_text().strip(), "x" * 500)

    def test_messages_asks_and_answers(self):
        from conclave import loop, messages
        self.assertEqual(cli(self.root, "tell", "alpha", "use seed 7").returncode, 0)
        self.assertEqual(cli(self.root, "tell", "nobody", "hi").returncode, 2)
        r = cli(self.root, "ask", "may I delete the old cache?", lane="alpha", CONCLAVE_ROOT=str(self.root))
        self.assertIn("question #2", r.stdout)
        st = json.loads(cli(self.root, "status", "--json").stdout)
        self.assertEqual([m["id"] for m in st["asks"]], [2])
        self.assertEqual(st["cardinals"][0]["inbox"], [1])
        text = loop._inbox_text(self.cfg, "alpha", 5)
        self.assertIn("#1 from dean: use seed 7", text)
        self.assertEqual(loop._inbox_text(self.cfg, "beta", 5), "")
        self.assertEqual(cli(self.root, "answer", "2", "yes, delete it").returncode, 0)
        self.assertIn("answer from pope", loop._inbox_text(self.cfg, "alpha", 6))
        cli(self.root, "ack", "1", "2", lane="alpha")
        self.assertEqual(messages.inbox(messages.all_(self.cfg), "alpha"), [])
        self.assertIn("no open questions", cli(self.root, "asks").stdout)

    def test_wait_conditions(self):
        from conclave import messages, waits
        self.assertEqual(cli(self.root, "wait", "--file", "x").returncode, 2)  # only a Cardinal's session may wait
        self.assertEqual(cli(self.root, "wait", lane="alpha").returncode, 2)  # wait for what?
        flag = self.tmp / "done.flag"
        r = cli(self.root, "wait", "--file", str(flag), "--board-line", "EVAL DONE", "--max", "2h", lane="alpha")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        w = waits.read(self.cfg, "alpha")
        self.assertIsNone(waits.check(self.cfg, "alpha", w))
        board_append(self.cfg, "Results", "2026-01-01T00:00Z alpha: will launch on EVAL DONE")  # its own line
        self.assertIsNone(waits.check(self.cfg, "alpha", w))
        board_append(self.cfg, "Results", "2026-01-01T00:00Z beta: EVAL DONE seed-0")
        self.assertIn("board line", waits.check(self.cfg, "alpha", w))
        w["board"] = None
        flag.touch()
        self.assertIn("exists", waits.check(self.cfg, "alpha", w))
        flag.unlink()
        messages.add(self.cfg, "tell", "pope", "alpha", "stop that")
        self.assertEqual(waits.check(self.cfg, "alpha", w), "a message arrived")
        self.assertEqual(waits.parse_duration("1h30m"), 5400)
        with self.assertRaises(config.ConfigError):
            waits.parse_duration("soon")

    def test_loops_get_the_projects_environment_not_the_callers(self):
        from conclave import loop
        os.environ.update(CLAUDECODE="1", CONCLAVE_NAME="alpha", STRAY_FROM_CALLER="x", TEST_ROUTER_KEY="k2")
        try:
            env = loop.session_env(self.cfg)  # no env file: the caller's, minus what its agent session set
            self.assertNotIn("CLAUDECODE", env)
            self.assertNotIn("CONCLAVE_NAME", env)
            self.assertEqual(env["STRAY_FROM_CALLER"], "x")
            (self.root / ".conclave/env").write_text('export MY_TOKEN="abc def"\nCONCLAVE_NAME=dean\n# note\nN=1 # one\n')
            self.assertEqual(self.cfg.file_env(), {"MY_TOKEN": "abc def", "N": "1"})
            env = loop.session_env(self.cfg)  # with one: a clean environment built from the file
            self.assertEqual(env["MY_TOKEN"], "abc def")
            self.assertNotIn("STRAY_FROM_CALLER", env)
            self.assertNotIn("CONCLAVE_NAME", env)
            self.assertEqual(env["TEST_ROUTER_KEY"], "k2")  # a key conclave.toml names is the project's
            self.assertIn("PATH", env)
        finally:
            for k in ("CLAUDECODE", "CONCLAVE_NAME", "STRAY_FROM_CALLER"):
                os.environ.pop(k, None)

    def test_lock_timeout_log_queue_and_guard(self):
        from conclave import loop
        logs = self.tmp / "locklogs"
        r = cli(self.root, "lock", "gpu", "--log-dir", str(logs), "--on-acquire", f"touch {self.tmp}/cleaned",
                "--", sys.executable, "-c", "print('ran --with flags')", lane="alpha")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("ran --with flags", r.stdout)
        self.assertIn("ran --with flags", next(logs.glob("gpu-*-alpha.log")).read_text())
        self.assertTrue((self.tmp / "cleaned").exists())
        r = cli(self.root, "lock", "gpu", "--timeout", "0.02", "--", sys.executable, "-c", "import time; time.sleep(30)")
        self.assertEqual(r.returncode, 124)
        self.assertEqual(loop.lock_queue(self.cfg), {})
        (self.root / "conclave.toml").write_text(BASE + f'\n[compute]\nguard = "cat {self.tmp}/pkgs"\n')
        (self.tmp / "pkgs").write_text("numpy 2.1\n")
        self.assertEqual(cli(self.root, "lock", "gpu", "--", "true").returncode, 0)
        (self.tmp / "pkgs").write_text("numpy 1.26\n")  # another lane changed the shared environment
        r = cli(self.root, "lock", "gpu", "--", "true")
        self.assertEqual(r.returncode, 3)
        self.assertIn("shared environment changed", r.stderr)
        self.assertEqual(cli(self.root, "lock", "gpu", "--accept-guard", "--", "true").returncode, 0)
        self.assertEqual(cli(self.root, "lock", "gpu", "--", "true").returncode, 0)

    def test_logs_scan_finds_and_redacts_secrets_and_fragments(self):
        secret = "s3cr3t-" + "A1b2C3d4" * 4
        (self.root / ".conclave/env").write_text(f"MY_SERVICE_TOKEN={secret}\n")
        log = self.root / ".conclave/logs/alpha-1204T0100-1.log"
        log.write_text(f"ok\nps: run --token {secret[:14]}\nfull {secret}\ngit push https://ghp_{'a' * 36}@github.com\n")
        r = cli(self.root, "logs", "--scan")
        self.assertEqual(r.returncode, 1)
        self.assertNotIn(secret[:14], r.stdout)  # the report never repeats the secret
        self.assertIn("alpha-1204T0100-1.log:2", r.stdout)
        self.assertIn("GitHub token", r.stdout)
        self.assertEqual(cli(self.root, "logs", "--scan", "--redact").returncode, 0)
        text = log.read_text()
        self.assertNotIn(secret[:12], text)
        self.assertNotIn("ghp_", text)
        self.assertEqual(cli(self.root, "logs", "--scan").returncode, 0)

    def test_assign_replaces_the_brief_and_retire_hides_the_lane(self):
        lane = self.root / ".conclave/lanes/alpha.md"
        lane.write_text(lane.read_text() + "\n## Update\nthis outranks your older lane text\n")
        r = cli(self.root, "assign", "alpha", "-", stdin="# Tokenizer v2\n\nRebuild the vocab.\n")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertNotIn("outranks", lane.read_text())
        self.assertIn("Rebuild the vocab.", lane.read_text())
        self.assertEqual(len(list((self.root / ".conclave/lanes/archive").glob("alpha-*.md"))), 1)
        cli(self.root, "retire", "gamma")
        st = json.loads(cli(self.root, "status", "--json").stdout)
        self.assertEqual([c["name"] for c in st["cardinals"]], ["alpha", "beta"])
        self.assertEqual(st["cardinals"][0]["assignment"], "Tokenizer v2")
        self.assertEqual(st["cardinals"][0]["state"], "not started")
        self.assertIn("gamma", cli(self.root, "status", "--all").stdout)
        self.assertIn("health:", cli(self.root, "status", "--health").stdout)
        report = cli(self.root, "watch", "--once").stdout
        self.assertIn("## Waiting on the Pope", report)
        self.assertIn("### alpha: not started", report)

    def test_status_tells_waiting_stalled_and_dead_apart(self):
        import time
        from conclave import loop
        from conclave.cli import _lane_state, _last_session
        now = time.time()
        me = os.getpid()
        self.assertEqual(_lane_state(self.cfg, {"sessions": 3, "running": True, "started_ts": now - 600}, me, False, False)[0], "working")
        s = _lane_state(self.cfg, {"sessions": 3, "next_wake_ts": now + 500, "sleep_reason": "back-off"}, me, False, False)
        self.assertEqual(s[0], "sleeping")
        self.assertIn("8m", s[1])
        w = {"sessions": 3, "next_wake_ts": now + 500, "next_wake": "x", "waiting_for": "file a"}
        self.assertEqual(_lane_state(self.cfg, w, me, False, False)[0], "waiting")
        self.assertEqual(_lane_state(self.cfg, {"sessions": 3, "next_wake_ts": now - 2400}, me, False, False)[0], "stalled")
        self.assertEqual(_lane_state(self.cfg, {"sessions": 3}, None, False, False)[0], "dead")
        self.assertEqual(_lane_state(self.cfg, {"sessions": 3}, None, True, False)[0], "paused")
        self.assertIn("killed at its time limit", _last_session({"last_exit": -1, "last_duration_s": 7210}))
        log = self.tmp / "s.log"
        log.write_text("Not logged in · Please run /login\n")
        self.assertEqual(loop.diagnose(1, True, log), "auth failed")
        for agy in ("Error: not signed in; run 'antigravity login' to sign in",  # what agy prints signed out
                    "Authentication required. Please visit the URL to log in:\nError: authentication timed out.",
                    "Error: Eligibility check failed: Your current account is not eligible for Antigravity."):
            log.write_text(agy + "\n")
            self.assertEqual(loop.diagnose(1, True, log), "auth failed", agy)
        self.assertEqual(loop.diagnose(-1, False, log), "timed out")


WAITING_AGENT = textwrap.dedent("""\
    #!/bin/bash
    # commits nothing: without `conclave wait` each of these sessions would cost a 10-minute back-off
    echo "$1" > "prompt-$CONCLAVE_SESSION.txt"
    if [ "$CONCLAVE_SESSION" = 1 ]; then
      ( sleep 1; touch "$FLAG" ) &
      "$PYTHON" -m conclave wait --file "$FLAG" --max 5m
    fi
""")


class WaitLoopTests(unittest.TestCase):
    def test_a_waiting_lane_sleeps_until_its_condition_instead_of_backing_off(self):
        tmp = Path(tempfile.mkdtemp())
        agent = tmp / "agent.sh"
        agent.write_text(WAITING_AGENT)
        agent.chmod(0o755)
        root = make_repo(tmp, f"""
            [conclave]
            name = "waits"
            goal = "g"
            [[cardinals]]
            name = "solo"
            runner = "custom"
            command = ["{agent}", "{{prompt}}"]
            [loop]
            max_sessions = 2
            backoff_s = 600
            push = false
            [limits]
            max_command_min = 60
        """)
        cfg = config.load(root)
        scaffold(cfg)
        from conclave import messages
        messages.add(cfg, "tell", "pope", "solo", "prefer seed 7")
        r = cli(root, "loop", "solo", PYTHON=sys.executable, FLAG=str(tmp / "job.done"))
        self.assertEqual(r.returncode, 0, r.stderr)
        log = (root / ".conclave/logs/loop-solo.log").read_text()
        self.assertIn("waiting for file", log)
        self.assertIn("woke early", log)
        self.assertNotIn("backing off", log)
        self.assertEqual(json.loads((root / ".conclave/run/solo.json").read_text())["sessions"], 2)
        prompt = (root / ".conclave/worktrees/solo/prompt-1.txt").read_text()
        self.assertIn("#1 from pope: prefer seed 7", prompt)
        self.assertIn("cut off after 60 minutes", prompt)


# What `claude -p --output-format stream-json --verbose` ends a session with (fields cut to the ones that are read).
# A session can print several result events; total_cost_usd and modelUsage are running totals, usage is per turn.
CLAUDE_LOG = "\n".join([
    '{"type":"system","subtype":"init","session_id":"s"}',
    '{"type":"assistant","message":{"content":[{"type":"text","text":"{\\"type\\":\\"result\\",\\"total_cost_usd\\":99}"}]}}',
    '{"total_cost_usd":0.7713344,"usage":{"input_tokens":38,"output_tokens":4858,"cache_read_input_tokens":1039312,'
    '"cache_creation_input_tokens":58270},"modelUsage":{"claude-opus-5-5":{"inputTokens":38,"outputTokens":4858,'
    '"cacheReadInputTokens":1039312,"cacheCreationInputTokens":58270,"costUSD":0.7713344}},"is_error":false,'
    '"subtype":"success","type":"result"}',
    'Background tasks still running 10m after the last turn; stopping them.',
    '{"total_cost_usd":2.2638276,"usage":{"input_tokens":78,"output_tokens":17109,"cache_read_input_tokens":3247432,'
    '"cache_creation_input_tokens":32210},"modelUsage":{"claude-opus-5-5":{"inputTokens":100,"outputTokens":20000,'
    '"cacheReadInputTokens":4000000,"cacheCreationInputTokens":90000,"costUSD":2.0},"claude-haiku-5-5":{"inputTokens":40,'
    '"outputTokens":5722,"cacheReadInputTokens":954178,"cacheCreationInputTokens":4749,"costUSD":0.2638276}},'
    '"is_error":false,"subtype":"success","type":"result"}',
]) + "\n"

# How `codex exec` ends its output: one total, no price.
CODEX_LOG = "OpenAI Codex v0.167.2\n--------\nmodel: gpt-6.1-sol\n--------\ncodex\nDone.\ntokens used\n37,633\nDone.\n"

# What `agy --output-format stream-json -p` prints (agy 1.5.28, cut): usage per step, then a result event whose
# usage is the run's total. total_tokens is input + output; thinking and cache reads are counted apart.
AGY_LOG = "\n".join([
    '{"event":"init","conversation_id":"c","init":{"model":"gemini-4-neon-low","cwd":"/tmp/w"}}',
    '{"event":"step_update","step_update":{"step_index":1,"state":"DONE","step_type":"agent_response",'
    '"usage":{"input_tokens":13424,"output_tokens":173,"thinking_tokens":132,"cache_read_tokens":0,"total_tokens":13597}}}',
    '{"event":"step_update","step_update":{"step_index":2,"state":"DONE","step_type":"tool","tool_name":"write_file"}}',
    '{"event":"result","result":{"conversation_id":"c","status":"SUCCESS","response":"Created hello.txt.\\n",'
    '"num_turns":1,"usage":{"input_tokens":18001,"output_tokens":341,"thinking_tokens":188,"cache_read_tokens":22777,'
    '"total_tokens":18342}}}',
]) + "\n"

# What `agy --mode plan --output-format json -p` prints: one object, the answer in `response`.
AGY_JSON = ('{"conversation_id":"c","status":"SUCCESS","response":"Empty input divides by zero.\\n","duration_seconds":8.2,'
            '"num_turns":1,"usage":{"input_tokens":16514,"output_tokens":438,"thinking_tokens":307,'
            '"cache_read_tokens":12169,"total_tokens":16952}}\n')

# A stand-in for the claude binary: one commit, then the result event a real session ends with.
FAKE_CLAUDE = textwrap.dedent("""\
    #!/bin/bash
    for prompt; do :; done
    echo "$prompt" > last_prompt.txt
    echo "s$CONCLAVE_SESSION" >> STATE-$CONCLAVE_NAME.md
    git add -A && git commit -qm "$CONCLAVE_NAME s$CONCLAVE_SESSION"
    echo '{"type":"system","subtype":"init"}'
    echo '{"type":"result","subtype":"success","is_error":false,"total_cost_usd":'"$FAKE_COST"',"modelUsage":{"m":{"inputTokens":10,"outputTokens":20,"cacheReadInputTokens":300,"cacheCreationInputTokens":70,"costUSD":'"$FAKE_COST"'}}}'
""")


class SpendTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def unit_cfg(self, team: str = "", alpha: str = ""):
        toml = BASE.replace('done_when = "fast"', f'done_when = "fast"\n{team}')
        toml = toml.replace('name = "alpha"', f'name = "alpha"\n{alpha}')
        cfg = config.load(make_repo(self.tmp, toml + '\n[pope]\nnotify = "none"\n'))
        scaffold(cfg)
        return cfg

    def session(self, cfg, lane: str, i: int, text: str):
        from conclave import spend
        log = cfg.workdir / "logs" / f"{lane}-0101T0000-{i}.log"
        log.write_text(text)
        return spend.record(cfg, cfg.cardinal(lane), i, log)

    def loop_repo(self, runner: str, team: str = "", lane: str = "", loop: str = "max_sessions = 0"):
        """A repo whose one or two lanes run a stand-in agent; returns (root, the env the loop needs)."""
        bin_ = self.tmp / "bin"
        bin_.mkdir()
        for name, body in (("claude", FAKE_CLAUDE), ("agent.sh", FAKE_AGENT)):
            (bin_ / name).write_text(body)
            (bin_ / name).chmod(0o755)
        self.pinged = self.tmp / "pinged.txt"
        root = make_repo(self.tmp, f"""
            [conclave]
            name = "money"
            goal = "g"
            {team}
            [[cardinals]]
            name = "solo"
            {runner}
            {lane}
            [[cardinals]]
            name = "other"
            {runner}
            [loop]
            {loop}
            pause_between_s = 0
            push = false
            [pope]
            notify = "command:echo {{message}} >> {self.pinged}"
        """)
        return root, {"PATH": f"{bin_}{os.pathsep}{os.environ['PATH']}", "PYTHON": sys.executable}

    def test_spend_is_read_from_each_runners_own_output(self):
        m = lambda runner: config.Member("x", "cardinal", runner)  # noqa: E731
        log = self.tmp / "s.log"
        log.write_text(CLAUDE_LOG)
        u = runners.usage(m("claude"), log)  # the last result event: running totals, every model added up
        self.assertAlmostEqual(u["usd"], 2.2638276)
        self.assertEqual(u["detail"], {"input": 140, "output": 25722, "cache_read": 4954178, "cache_write": 94749})
        self.assertEqual(u["tokens"], 140 + 25722 + 4954178 + 94749)
        log.write_text(CLAUDE_LOG.replace('"modelUsage"', '"modelUsageGone"'))  # per-turn usage is added up instead
        self.assertEqual(runners.usage(m("claude"), log)["detail"]["output"], 4858 + 17109)
        log.write_text('{"type":"assistant"}\n[conclave] session timed out after 90 min\n')  # killed: no result event
        self.assertEqual(runners.usage(m("claude"), log), {"usd": None, "tokens": None, "detail": {}})
        log.write_text(CODEX_LOG)
        self.assertEqual(runners.usage(m("codex"), log), {"usd": None, "tokens": 37633, "detail": {}})
        log.write_text(AGY_LOG)
        self.assertEqual(runners.usage(m("agy"), log), {"usd": None, "tokens": 18342, "detail": {
            "input": 18001, "output": 341, "thinking": 188, "cache_read": 22777}})
        self.assertEqual(runners.usage_text(m("agy"), AGY_JSON)["tokens"], 16952)
        for text in (CLAUDE_LOG, CODEX_LOG, "Error: not signed in\n"):  # nothing agy wrote: unknown
            self.assertEqual(runners.usage_text(m("agy"), text), {"usd": None, "tokens": None, "detail": {}})
        for text in (CLAUDE_LOG, CODEX_LOG):  # these print no spend Conclave can read: unknown, whatever the text holds
            log.write_text(text)
            for runner in ("gemini", "opencode", "aider", "custom"):
                self.assertEqual(runners.usage(m(runner), log), {"usd": None, "tokens": None, "detail": {}}, runner)
        self.assertEqual(runners.usage(m("claude"), self.tmp / "missing.log")["usd"], None)

    def test_a_spend_cap_is_opt_in_and_validated(self):
        cfg = self.unit_cfg('budget = "2 days, $40 of API calls"', "budget_usd = 15\nbudget_tokens = 2000000")
        self.assertEqual((cfg.budget_usd, cfg.budget_warn_at), (0, 0.8))  # a cap is opt-in: the words enforce nothing
        from conclave import spend
        self.assertEqual(spend.checks(cfg, "beta", spend.summary(cfg)), [])
        self.assertEqual((cfg.cardinal("alpha").budget_usd, cfg.cardinal("alpha").budget_tokens), (15, 2000000))
        toml = (self.tmp / "repo/conclave.toml")
        base = toml.read_text()
        toml.write_text(base.replace('budget = "2 days', 'budget_usd = 40\nbudget_warn_at = 0.5\nbudget = "2 days'))
        cfg = config.load(self.tmp / "repo")
        self.assertEqual((cfg.budget_usd, cfg.budget_warn_at), (40, 0.5))
        for bad in ('budget_warn_at = 1.5\nbudget = "2 days', 'budget_usd = "forty"\nbudget = "2 days',
                    'budget_tokens = -1\nbudget = "2 days'):
            toml.write_text(base.replace('budget = "2 days', bad))
            with self.assertRaises(config.ConfigError, msg=bad):
                config.load(self.tmp / "repo")
        toml.write_text(base.replace('name = "codex-devil"', 'name = "codex-devil"\nbudget_usd = 3'))
        with self.assertRaises(config.ConfigError):  # only Cardinals are metered
            config.load(self.tmp / "repo")

    def test_totals_keep_usd_tokens_and_unknown_apart(self):
        from conclave import spend
        cfg = self.unit_cfg("budget_usd = 10")
        self.assertEqual(spend.summary(cfg)["team"]["usd"], None)
        self.assertIn("no sessions recorded yet", spend.describe(spend.summary(cfg)["team"], 10))
        self.session(cfg, "alpha", 1, CLAUDE_LOG)
        self.session(cfg, "alpha", 2, CLAUDE_LOG)
        self.session(cfg, "alpha", 3, "killed\n")  # a claude session with no result event
        self.session(cfg, "gamma", 1, "opencode prints no spend\n")
        s = spend.summary(cfg)
        self.assertAlmostEqual(s["lanes"]["alpha"]["usd"], 2 * 2.2638276, places=5)
        self.assertEqual((s["lanes"]["alpha"]["sessions"], s["lanes"]["alpha"]["unknown_sessions"]), (3, 1))
        self.assertEqual(s["lanes"]["beta"], {"usd": None, "tokens": None, "sessions": 0, "no_usd_sessions": 0,
                                               "unknown_sessions": 0})
        self.assertEqual((s["lanes"]["gamma"]["usd"], s["lanes"]["gamma"]["tokens"]), (None, None))
        self.assertEqual(spend.describe(s["lanes"]["alpha"], 15), "$4.53 of $15.00 (30%), plus 1 session(s) with no USD figure")
        text = spend.describe(s["lanes"]["gamma"], 15)
        self.assertTrue(text.startswith("unknown (1 session(s)"), text)
        self.assertIn("the $15.00 budget cannot be checked", text)
        self.assertNotIn("$0", text)
        self.assertAlmostEqual(s["team"]["usd"], 2 * 2.2638276, places=5)
        self.assertEqual(s["team"]["unknown_sessions"], 2)
        with open(cfg.workdir / "spend.jsonl", "a") as f:
            f.write('{"lane": "alp')  # a torn last line hides nothing
        self.assertEqual(spend.summary(cfg)["team"]["sessions"], 4)

    def test_token_only_lanes_are_stopped_by_a_token_budget(self):
        from conclave import spend
        toml = BASE.replace('runner = "opencode"', 'runner = "codex"\nbudget_usd = 1\nbudget_tokens = 70000')
        cfg = config.load(make_repo(self.tmp, toml + '\n[pope]\nnotify = "none"\n'))
        scaffold(cfg)
        self.session(cfg, "gamma", 1, CODEX_LOG)
        self.assertIsNone(spend.enforce(cfg, "gamma"))  # 37,633 of 70,000: under the 80% mark, nothing said
        self.assertEqual(board_section(cfg, "Pings"), [])
        self.session(cfg, "gamma", 2, CODEX_LOG)
        self.assertEqual(spend.enforce(cfg, "gamma"), "gamma reached its budget: 75k tokens of 70k tokens")
        t = spend.summary(cfg)["lanes"]["gamma"]
        self.assertEqual((t["usd"], t["tokens"]), (None, 75266))
        self.assertEqual(spend.describe(t, 1, 70000),
                         "75k tokens of 70k tokens (108%), no USD reported, the $1.00 budget cannot be checked")
        self.assertTrue((cfg.workdir / "STOP-gamma").exists())
        self.assertFalse((cfg.workdir / "STOP").exists())
        self.assertIsNone(spend.enforce(cfg, "alpha"))  # another lane is not touched

    def test_a_lane_is_warned_then_paused_at_its_budget_across_restarts(self):
        root, env = self.loop_repo('runner = "claude"', lane="budget_usd = 1")
        once = lambda: cli(root, "loop", "solo", "--once", FAKE_COST="0.45", **env)  # noqa: E731
        cfg = config.load(root)
        self.assertEqual(once().returncode, 0)  # $0.45 of $1: nothing to say
        self.assertEqual(board_section(cfg, "Pings"), [])
        self.assertEqual(once().returncode, 0)  # a new loop process: $0.90, past the 80% mark
        pings = board_section(cfg, "Pings")
        self.assertEqual(len(pings), 1)
        self.assertIn(" conclave: budget warning: solo has used $0.90 of $1.00 (90%)", pings[0])
        self.assertFalse((root / ".conclave/STOP-solo").exists())
        prompt = (root / ".conclave/worktrees/solo/last_prompt.txt").read_text()
        self.assertIn("Budget: your lane has used $0.45 of $1.00.", prompt)
        self.assertEqual(once().returncode, 0)  # $1.35: the limit
        pings = board_section(cfg, "Pings")
        self.assertEqual(len(pings), 2)
        self.assertIn("budget reached, solo is paused: solo reached its budget: $1.35 of $1.00", pings[1])
        self.assertIn("conclave start solo", pings[1])
        self.assertIn("budget reached, solo is paused", self.pinged.read_text())  # the Pope was notified too
        self.assertEqual(len(self.pinged.read_text().splitlines()), 2)
        self.assertTrue((root / ".conclave/STOP-solo").read_text().startswith("budget: "))
        self.assertFalse((root / ".conclave/STOP").exists())

        # nothing starts until the budget is raised, and nothing is announced twice
        (root / ".conclave/STOP-solo").unlink()
        r = cli(root, "loop", "solo", FAKE_COST="0.45", **env)
        self.assertEqual(r.returncode, 0, r.stderr)
        r = cli(root, "start", "solo", FAKE_COST="0.45", **env)
        self.assertIn("solo: not started, solo reached its budget: $1.35 of $1.00", r.stdout)
        self.assertEqual(json.loads((root / ".conclave/run/solo.json").read_text())["sessions"], 3)
        self.assertEqual(len(board_section(cfg, "Pings")), 2)
        self.assertIn("not starting a session", (root / ".conclave/logs/loop-solo.log").read_text())

        d = json.loads(cli(root, "status", "--json").stdout)
        solo, other = d["cardinals"]
        self.assertEqual((solo["state"], solo["detail"]), ("paused", "budget: solo reached its budget: $1.35 of $1.00"))
        self.assertEqual(solo["paused_reason"], solo["detail"])
        self.assertAlmostEqual(solo["spend"]["usd"], 1.35)
        self.assertEqual((solo["spend"]["tokens"], solo["spend"]["sessions"], solo["spend"]["unknown_sessions"]), (1200, 3, 0))
        self.assertEqual((solo["spend"]["budget_usd"], solo["spend"]["reports"]), (1, "usd"))
        self.assertEqual(solo["last_spend"], {"usd": 0.45, "tokens": 400})
        self.assertEqual((other["state"], other["paused_reason"], other["spend"]["usd"]), ("not started", None, None))
        self.assertAlmostEqual(d["spend"]["usd"], 1.35)
        self.assertEqual((d["spend"]["budget_usd"], d["spend"]["unknown_lanes"]), (None, []))
        text = cli(root, "status").stdout
        self.assertIn("solo (claude): paused, budget: solo reached its budget: $1.35 of $1.00", text)
        self.assertIn("spend: $1.35 of $1.00 (135%)", text)
        self.assertIn("spend: no sessions recorded yet", text)
        self.assertIn("Team spend: $1.35  (no cap set)", text)
        self.assertIn("cost $0.45", text)
        self.assertIn("- Spend: $1.35 of $1.00 (135%)", cli(root, "watch", "--once").stdout)

        # the Pope raises it: the lane runs again and the new limit gets its own warning
        toml = root / "conclave.toml"
        toml.write_text(toml.read_text().replace("budget_usd = 1", "budget_usd = 2"))
        (root / ".conclave/STOP-solo").unlink()  # what `conclave start solo` does first
        r = cli(root, "loop", "solo", "--once", FAKE_COST="0.45", **env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads((root / ".conclave/run/solo.json").read_text())["sessions"], 4)
        self.assertIn("budget warning: solo has used $1.80 of $2.00 (90%)", board_section(cfg, "Pings")[-1])

    def test_the_team_budget_pauses_every_lane(self):
        root, env = self.loop_repo('runner = "claude"', team='budget = "an afternoon"\n            budget_usd = 1')
        r = cli(root, "loop", "solo", FAKE_COST="0.6", **env)  # no session limit: only the budget can end this loop
        self.assertEqual(r.returncode, 0, r.stderr)
        cfg = config.load(root)
        self.assertEqual(json.loads((root / ".conclave/run/solo.json").read_text())["sessions"], 2)
        self.assertIn("paused: the Conclave reached its budget: $1.20 of $1.00",
                      (root / ".conclave/logs/loop-solo.log").read_text())
        self.assertTrue((root / ".conclave/STOP").read_text().startswith("budget: the Conclave reached"))
        pings = board_section(cfg, "Pings")
        self.assertEqual(len(pings), 1)  # 60% then 120%: no warning came first
        self.assertIn("budget reached, every lane is paused", pings[0])
        r = cli(root, "loop", "other", FAKE_COST="0.6", **env)  # the other lane starts nothing either
        self.assertFalse((root / ".conclave/run/other.json").exists())
        d = json.loads(cli(root, "status", "--json").stdout)
        self.assertEqual([c["state"] for c in d["cardinals"]], ["paused", "paused"])
        self.assertIn("the Conclave reached its budget", d["cardinals"][1]["paused_reason"])
        self.assertEqual((d["spend"]["budget_usd"], d["spend"]["text"]), (1, "$1.20 of $1.00 (120%)"))
        self.assertIn("Team spend: $1.20 of $1.00 (120%)", cli(root, "status").stdout)
        self.assertIn("not started, the Conclave reached its budget", cli(root, "start", **env).stdout)
        self.assertEqual(len(board_section(cfg, "Pings")), 1)
        self.assertIn("**Spent:** $1.20 of $1.00 (120%)", (Path(cli(root, "report").stdout.strip())).read_text())

    def test_devils_are_counted_in_the_teams_spend_and_stopped_by_its_cap(self):
        from conclave import devils, providers, spend
        cfg = self.unit_cfg()
        replies = {
            "https://openrouter.ai/api/v1/chat/completions": {
                "choices": [{"message": {"content": "try a bloom filter"}}],
                "usage": {"prompt_tokens": 900, "completion_tokens": 100, "total_tokens": 1000, "cost": 0.012}},
            "https://example.com/anthropic/v1/messages": {
                "content": [{"type": "text", "text": "ok"}], "usage": {"input_tokens": 40, "output_tokens": 2}},
        }
        real = providers._post
        providers._post = lambda url, headers, body, timeout: replies[url]
        os.environ.update(TEST_ROUTER_KEY="k", TEST_GLM_KEY="k")
        try:
            text, use = providers.chat_usage(cfg.providers["glm"], "glm-4.6", "s", "u")
            self.assertEqual((text, use["usd"], use["tokens"]), ("ok", None, 42))  # no price list: tokens only
            out = devils.round_(cfg, "stuck at 48 ms", only=["skeptic"])
            self.assertIn("try a bloom filter", out.read_text())
            self.assertIn("## Cost of this round", out.read_text())
            s = spend.summary(cfg)
            self.assertEqual((s["devils"]["usd"], s["devils"]["tokens"], s["team"]["usd"]), (0.012, 1000, 0.012))
            self.assertNotIn("skeptic", s["lanes"])  # a Devil is not a lane
            self.assertIn("cost: $0.01", board_section(cfg, "Results")[-1])
            status = cli(self.tmp / "repo", "status").stdout
            self.assertIn("of which Devils, 1 answer(s): $0.01", status)
            toml = self.tmp / "repo/conclave.toml"
            toml.write_text(toml.read_text().replace('done_when = "fast"', 'done_when = "fast"\nbudget_usd = 0.01'))
            capped = config.load(self.tmp / "repo")
            with self.assertRaises(config.ConfigError):  # the cap is used up: no new round
                devils.round_(capped, "one more", only=["skeptic"])
            self.assertEqual(spend.summary(capped)["devils"]["sessions"], 1)
        finally:
            providers._post = real
        claude_devil = config.Member(name="c", role="devil", runner="claude")
        use = runners.usage_text(claude_devil, '{"type":"result","result":"answer","total_cost_usd":0.3,'
                                               '"modelUsage":{"m":{"inputTokens":10,"outputTokens":5}}}')
        self.assertEqual((use["usd"], use["tokens"]), (0.3, 15))
        argv, _ = runners.build(cfg, claude_devil, "P", mode="advise")
        self.assertEqual(argv[argv.index("--output-format") + 1], "json")

    def test_an_agy_devil_answers_with_its_response_and_reports_tokens(self):
        from conclave import devils
        bin_ = self.tmp / "bin"
        bin_.mkdir()
        (bin_ / "agy").write_text(f"#!/bin/bash\ncat <<'EOF'\n{AGY_JSON}EOF\n")
        (bin_ / "agy").chmod(0o755)
        cfg = self.unit_cfg()
        path = os.environ["PATH"]
        os.environ["PATH"] = f"{bin_}{os.pathsep}{path}"
        try:
            answer, use = devils.ask_one(cfg, config.Member("neon", "devil", "agy"), "brief", "ctx")
        finally:
            os.environ["PATH"] = path
        self.assertEqual(answer, "Empty input divides by zero.")
        self.assertEqual(use["tokens"], 16952)

    def test_a_runner_that_reports_nothing_is_unknown_never_zero(self):
        runner = f'runner = "custom"\ncommand = ["{self.tmp}/bin/agent.sh", "{{prompt}}"]'
        root, env = self.loop_repo(runner, team="budget_usd = 0.01", lane="budget_usd = 0.01", loop="max_sessions = 2")
        r = cli(root, "loop", "solo", **env)
        self.assertEqual(r.returncode, 0, r.stderr)
        rows = [json.loads(ln) for ln in (root / ".conclave/spend.jsonl").read_text().splitlines()]
        self.assertEqual([(x["lane"], x["session"], x["usd"], x["tokens"]) for x in rows],
                         [("solo", 1, None, None), ("solo", 2, None, None)])
        self.assertFalse((root / ".conclave/STOP-solo").exists())  # an unknown cost is not a reached budget
        d = json.loads(cli(root, "status", "--json").stdout)
        solo = d["cardinals"][0]
        self.assertEqual((solo["spend"]["usd"], solo["spend"]["tokens"], solo["spend"]["unknown_sessions"]), (None, None, 2))
        self.assertEqual((solo["spend"]["reports"], solo["last_spend"]), ("unknown", {"usd": None, "tokens": None}))
        self.assertEqual((d["spend"]["usd"], d["spend"]["unknown_lanes"]), (None, ["solo"]))
        text = cli(root, "status").stdout
        self.assertIn("spend: unknown (2 session(s); the runner does not report what it spends)", text)
        self.assertIn("cost unknown", text)
        self.assertIn("(cost unknown for: solo)", text)
        self.assertNotIn("$0.00", text)
        self.assertIn("does not report what it spends", cli(root, "doctor").stdout)


FAKE_GH = textwrap.dedent("""\
    #!/bin/bash
    echo "$@" >> "$GH_LOG"
    if [ "$1" = api ]; then
      case "$2" in
        *issues/8/*) echo '[{"id":101,"user":{"login":"dan-gh"},"body":"B200 run finished: dev3 0.81","created_at":"2026-12-09T10:00:00Z"},
                            {"id":102,"user":{"login":"passerby"},"body":"unrelated","created_at":"2026-12-09T10:01:00Z"}]';;
        *) echo '[]';;
      esac
    elif [ "$1" = issue ]; then cat > "$GH_LOG.body"; echo "https://github.com/acme/halo/issues/$3#issuecomment-1"; fi
""")


class TeamTests(unittest.TestCase):
    """Round 2 of the field feedback: gates, slots, peers, owed results, provider spend, outside compute."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.root = make_repo(self.tmp, BASE + textwrap.dedent("""
            [pope]
            notify = "none"
            [executors.jarvis]
            reach = "operator"
            submit = "sbatch {script}"
            note = "behind the VPN"
            [executors.box]
            submit = "echo queued; echo job-77"
            status = "echo RUNNING {id}"
            fetch = "echo out > {dest}/result.txt"
            [caps]
            daytona = 100
            "modal:dan" = 195
        """))
        self.cfg = config.load(self.root)
        scaffold(self.cfg)
        bin_ = self.tmp / "bin"
        bin_.mkdir()
        (bin_ / "gh").write_text(FAKE_GH)
        (bin_ / "gh").chmod(0o755)
        self.gh = {"PATH": f"{bin_}{os.pathsep}{os.environ['PATH']}", "GH_LOG": str(self.tmp / "gh.log")}

    def test_a_gate_is_pinned_once_and_judged_from_the_numbers(self):
        from conclave import gates
        r = cli(self.root, "gate", "svg", "--rule", "no area below 0, dev-3 at least 0.80",
                "--check", "dev3 >= 0.80 and min_area >= 0", "--as", "operator")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(cli(self.root, "gate", "svg", "--rule", "dev-3 at least 0.5").returncode, 2)  # never edited
        self.assertIn("FAIL", cli(self.root, "result", "svg", "dev3=0.82", "min_area=-0.1", lane="alpha").stdout)
        self.assertIn("PASS", cli(self.root, "result", "svg", "dev3=0.82", "min_area=0", lane="alpha").stdout)
        self.assertEqual(cli(self.root, "result", "svg", "dev3=0.9", lane="alpha").returncode, 2)  # min_area missing
        self.assertEqual(cli(self.root, "gate", "svg", "--judge", "fail").returncode, 2)  # a check is not overridden
        g = json.loads(cli(self.root, "status", "--json").stdout)["gates"][0]
        self.assertEqual((g["state"], g["pinned_by"], g["amended"], g["results"]), ("PASS", "operator", 0, 2))
        cli(self.root, "gate", "svg", "--rule", "dev-3 at least 0.5", "--check", "dev3 >= 0.5", "--amend")
        out = cli(self.root, "status").stdout
        self.assertIn("rule changed 1x", out)  # a rule moved after the numbers came in is visible
        self.assertIn("judged under the earlier rule", out)
        cli(self.root, "gate", "look", "--rule", "the render looks right", "--as", "pope")
        self.assertIn("waits for a person", cli(self.root, "result", "look", "seed", "3", lane="alpha").stdout)
        cli(self.root, "gate", "look", "--judge", "pass", "--why", "by eye", "--as", "operator")
        self.assertIn("operator (operator)", cli(self.root, "decisions").stdout)
        for bad in ('__import__("os").system("x")', "a.b > 1", "open('x')", "[1][0] > 0"):
            with self.assertRaises(config.ConfigError, msg=bad):
                gates.names_in(bad)
        self.assertTrue(gates.evaluate("0 <= lo < hi and max(a, b) / 2 > 1", {"lo": 0, "hi": 3, "a": 1, "b": 4}))

    def test_slots_are_claimed_once(self):
        self.assertEqual(cli(self.root, "slot", "ft-nemotron", "--claim", lane="alpha").returncode, 0)
        r = cli(self.root, "slot", "ft-nemotron", "--claim", lane="beta")
        self.assertEqual(r.returncode, 2)
        self.assertIn("held by alpha", r.stdout)
        cli(self.root, "slot", "ft-nemotron", "--owner", "dan", "--status", "finance entry", "--force")
        s = json.loads(cli(self.root, "status", "--json").stdout)["slots"]["ft-nemotron"]
        self.assertEqual((s["owner"], s["status"], s["history"][0]["owner"]), ("dan", "finance entry", "alpha"))

    def test_a_peers_comments_come_in_and_nothing_goes_out_without_approval(self):
        r = cli(self.root, "peer", "add", "dan", "--github", "acme/halo", "--issues", "6,8", "--login", "dan-gh",
                "--post", **self.gh)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(cli(self.root, "peer", "add", "alpha").returncode, 2)  # a Cardinal's name
        self.assertIn("1 new comment", cli(self.root, "peer", "sync", **self.gh).stdout)
        self.assertIn("nothing new", cli(self.root, "peer", "sync", **self.gh).stdout)  # each comment once
        line = board_section(self.cfg, "Peers")[-1]
        self.assertIn(" dan: [acme/halo#8", line)
        self.assertIn("B200 run finished", line)
        self.assertNotIn("unrelated", "\n".join(board_section(self.cfg, "Peers")))  # only dan's login
        cli(self.root, "peer", "set", "dan", "--status", "limited", "--until", "12h", "--quiet-until", "6h",
            "--note", "usage limit")
        st = json.loads(cli(self.root, "status", "--json").stdout)
        self.assertIn("limited until", st["peers"]["dan"]["presence"])
        self.assertIn("do not contact until", st["peers"]["dan"]["presence"])
        r = cli(self.root, "tell", "dan", "please post the B200 log", "--issue", "8", lane="alpha", **self.gh)
        self.assertIn("not posted yet", r.stdout)
        self.assertNotIn("issue comment", (self.tmp / "gh.log").read_text())  # a lane cannot post to GitHub
        self.assertEqual(cli(self.root, "peer", "send", "1", **self.gh).returncode, 2)  # quiet hours hold it
        r = cli(self.root, "peer", "send", "1", "--force", lane="alpha", **self.gh)  # an agent session may not approve
        self.assertEqual(r.returncode, 2)
        self.assertNotIn("issue comment", (self.tmp / "gh.log").read_text())
        r = cli(self.root, "peer", "send", "1", "--force", **self.gh)
        self.assertIn("posted to acme/halo#8", r.stdout)
        self.assertIn("please post the B200 log", (self.tmp / "gh.log.body").read_text())
        self.assertIn("From alpha", (self.tmp / "gh.log.body").read_text())
        self.assertEqual(cli(self.root, "peer", "send", "1", "--force", **self.gh).returncode, 2)  # never twice
        cli(self.root, "peer", "add", "eve")  # no bridge: relayed by hand, and visible until someone did
        self.assertIn("relays it by hand", cli(self.root, "tell", "eve", "hello").stdout)
        self.assertEqual(json.loads(cli(self.root, "status", "--json").stdout)["messages"][0]["to"], "eve")

    def test_an_owed_result_fires_its_fallback_once_when_overdue(self):
        import time
        from conclave import loop, messages, peers
        self.assertEqual(cli(self.root, "owe", "dan", "full benchmark", "--by", "1h", "--else-run", "touch x").returncode, 2)
        r = cli(self.root, "owe", "dan", "verified", "full", "benchmark", "--by", "1s",
                "--else", "launch the fallback runner", "--else-tell", "alpha", "--as", "operator")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(peers.fire_due(self.cfg), [])  # not due yet
        time.sleep(1.2)
        self.assertEqual(len(peers.fire_due(self.cfg)), 1)
        self.assertEqual(peers.fire_due(self.cfg), [])  # every loop checks; only the first acts
        self.assertIn("overdue (owed #1): dan owes", board_section(self.cfg, "Requests")[-1])
        box = messages.inbox(messages.all_(self.cfg), "alpha")
        self.assertIn("launch the fallback runner", box[0]["text"])
        self.assertIn("OVERDUE", cli(self.root, "status").stdout)
        cli(self.root, "owe", "alpha", "the ablation table", "--by", "3h")
        self.assertIn('You owe: "the ablation table"', loop._team_text(self.cfg, "alpha"))
        cli(self.root, "owe", "done", "1", "arrived on issue 8")
        self.assertEqual([o["id"] for o in json.loads(cli(self.root, "owe", "--json").stdout)], [2])

    def test_provider_spend_is_kept_per_owner_and_a_job_is_never_counted_twice(self):
        cli(self.root, "spend", "modal", "25", "--owner", "dan", "--job", "m1")
        r = cli(self.root, "spend", "modal", "45", "--owner", "dan", "--job", "m1")
        self.assertIn("replaced, not added twice", r.stdout)
        cli(self.root, "spend", "modal", "14")
        cli(self.root, "spend", "daytona", "85")
        rows = {(r["provider"], r["owner"]): r for r in json.loads(cli(self.root, "status", "--json").stdout)["providers"]}
        self.assertEqual((rows["modal", "dan"]["usd"], rows["modal", "dan"]["left"]), (45, 150))
        self.assertEqual((rows["modal", "us"]["usd"], rows["modal", "us"]["cap"]), (14, None))  # no cap: only shown
        self.assertEqual(rows["daytona", "us"]["left"], 15)
        pings = board_section(self.cfg, "Pings")
        self.assertEqual(len(pings), 1)
        self.assertIn("cap nearly used: daytona", pings[0])
        self.assertFalse((self.root / ".conclave/STOP").exists())  # a provider cap warns; it pauses nothing

    def test_jobs_run_on_executors_and_unreachable_ones_become_requests(self):
        from conclave import waits
        script = self.root / "train.sh"
        script.write_text("echo hi\n")
        r = cli(self.root, "run", "--on", "box", "train.sh", "--", "--epochs", "3", lane="alpha")
        self.assertIn("#1 on box: submitted (id job-77)", r.stdout)
        self.assertEqual(cli(self.root, "job", "1", "--status").stdout.strip(), "RUNNING job-77")
        dest = self.tmp / "out"
        self.assertEqual(cli(self.root, "job", "1", "--fetch", str(dest)).returncode, 0)
        self.assertEqual((dest / "result.txt").read_text().strip(), "out")
        r = cli(self.root, "run", "--on", "jarvis", "train.sh", lane="alpha")
        self.assertIn("the operator runs it", r.stdout)
        self.assertIn("job #2 needs the operator", board_section(self.cfg, "Requests")[-1])
        self.assertEqual(cli(self.root, "run", "--on", "nowhere", "train.sh").returncode, 2)
        self.assertEqual(cli(self.root, "wait", "--job", "2", lane="alpha").returncode, 0)
        w = waits.read(self.cfg, "alpha")
        self.assertIsNone(waits.check(self.cfg, "alpha", w))
        cli(self.root, "job", "2", "--submitted", "4242")
        self.assertIsNone(waits.check(self.cfg, "alpha", w))
        cli(self.root, "job", "2", "--done", "--results", "hf://datasets/acme/run1")
        self.assertEqual(waits.check(self.cfg, "alpha", w), "job #2 is done")
        self.assertIn("results: hf://datasets/acme/run1", board_section(self.cfg, "Results")[-1])
        self.assertEqual([j["id"] for j in json.loads(cli(self.root, "jobs", "--json").stdout)], [1])

    def test_the_operator_has_its_own_channel_and_it_wakes_lanes(self):
        from conclave import waits
        before = waits.decisions_count(self.cfg)
        self.assertEqual(cli(self.root, "board", "operator", "Dan is offline, we take the lead", "--as", "operator").returncode, 0)
        self.assertEqual(waits.decisions_count(self.cfg), before + 1)
        self.assertIn(" operator: Dan is offline", board_section(self.cfg, "Operator")[-1])
        cli(self.root, "board", "decisions", "ship the 4-bit bake")
        out = cli(self.root, "decisions").stdout
        self.assertIn("pope (the Pope)", out)
        self.assertIn("operator (operator)", out)
        self.assertIn("steering", out)


class OperatorSeatTests(unittest.TestCase):
    """Round 3 of the field feedback: handing the operator seat to a new session."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.root = make_repo(self.tmp, BASE + '\n[pope]\nnotify = "none"\n[limits]\nmax_command_min = 60\n')
        self.cfg = config.load(self.root)
        scaffold(self.cfg)

    def test_the_board_drops_a_hand_typed_time_and_shows_times_in_the_humans_zone(self):
        r = cli(self.root, "board", "operator", "Pope 17:35Z: hold sft until seed-0 is done", "--as", "operator")
        self.assertIn("dropped the hand-typed time", r.stdout)
        last = board_section(self.cfg, "Operator")[-1]
        self.assertRegex(last, r"Z operator: hold sft until seed-0 is done$")
        cli(self.root, "board", "results", "seed 0 at 12:30Z is done", lane="alpha")  # a time inside the text stays
        self.assertIn("alpha: seed 0 at 12:30Z is done", board_section(self.cfg, "Results")[-1])
        out = cli(self.root, "board", "results", "--tz", "America/New_York", "-n", "1").stdout
        self.assertRegex(out, r"^\d{4}-\d\d-\d\d \d\d:\d\d E[SD]T \[Results\]")

    def test_the_operator_file_approvals_and_a_generated_handoff(self):
        from conclave import seat
        self.assertEqual(cli(self.root, "operator", "note", "limits", "never start a GPU box from the free credit").returncode, 0)
        cli(self.root, "operator", "note", "decided", "the finance entry moves to ft-gpt-oss")
        cli(self.root, "ask", "Raise Daytona to 6 H200-h?", "--recommend", "yes, cap it at 6", "--as", "operator")
        r = cli(self.root, "approve", "h200", "H200 runs for the assembly track", "--by", "shivam",
                "--scope", "conclave/beta", "--budget", "5 H200-h", "--until", "24h")
        self.assertEqual(r.returncode, 0, r.stdout)
        cli(self.root, "approve", "h200", "--budget", "6 H200-h")  # raised mid-run: kept on record
        self.assertEqual(cli(self.root, "approve", "h200", "--use", "1.5 H200-h", lane="beta").returncode, 0)
        self.assertEqual(cli(self.root, "approve", "h200", "--budget", "60 H200-h", lane="beta").returncode, 2)
        self.assertEqual(cli(self.root, "approve", "h200", "--use", "2h", lane="beta").returncode, 2)  # wrong unit
        (a,) = seat.approvals(self.cfg)
        self.assertEqual((a["budget"], a["used"], a["left"], a["state"]), (6, 1.5, 4.5, "live"))
        self.assertEqual(len(a["history"]), 1)
        self.assertIn("h200", cli(self.root, "status").stdout)
        self.assertIn("Approvals in force: h200", __import__("conclave.loop", fromlist=["x"])._team_text(self.cfg, "beta"))
        self.assertIn("approval", cli(self.root, "decisions").stdout)

        state = cli(self.root, "operator").stdout
        for want in ("## Hard limits", "never start a GPU box", "cuts any command after 60 min", "## Standing approvals",
                     "4.5 H200-h left of 6 H200-h", "## Waiting on the human", "Recommendation: yes, cap it at 6",
                     "## Decided by the human", "ft-gpt-oss", "## Entries of record"):
            self.assertIn(want, state)
        self.assertTrue((self.root / ".conclave/OPERATOR.md").exists())

        cli(self.root, "operator", "schedule", "hourly", "--cron", "17 * * * *", "--prompt", "write the hourly report")
        cli(self.root, "operator", "watcher", "board", "--cmd", "conclave board --follow --from dean")
        self.assertEqual(cli(self.root, "operator", "schedule", "bad", "--cron", "every hour", "--prompt", "x").returncode, 2)
        from conclave import waits
        before = waits.decisions_count(self.cfg)
        r = cli(self.root, "handoff", "--to", "fable", "--judgement", "Hold sft; push bake.")
        self.assertEqual(r.returncode, 0, r.stdout)
        text = (self.root / ".conclave/HANDOFF.md").read_text()
        for want in ("Hold sft; push bake.", "### Standing approvals", "## Lanes", "## Branch tips", "`main`",
                     "### hourly: recurring", "write the hourly report", "conclave board --follow --from dean"):
            self.assertIn(want, text)
        self.assertIn("operator handing over to fable", board_section(self.cfg, "Handoffs")[-1])
        r = cli(self.root, "handoff", "--resume", "--model", "opus")
        self.assertIn("write the hourly report", r.stdout)
        self.assertIn("operator resumed on opus", board_section(self.cfg, "Handoffs")[-1])
        self.assertEqual(waits.decisions_count(self.cfg), before)  # a handover is not steering: no lane is woken
        self.assertEqual(cli(self.root, "handoff", lane="alpha").returncode, 2)  # a lane cannot take the seat

    def test_a_reminder_outlives_the_session_that_set_it_and_fires_once(self):
        from conclave import seat
        cli(self.root, "operator", "remind", "dec10", "--at", "2026-12-10T12:00Z", "--prompt", "launch the fallback")
        self.assertIn("overdue: run it now", seat.setup_text(self.cfg))
        self.assertEqual(len(seat.fire_reminders(self.cfg)), 1)
        self.assertEqual(seat.fire_reminders(self.cfg), [])
        self.assertIn("reminder dec10", board_section(self.cfg, "Requests")[-1])
        self.assertIn("already fired", seat.setup_text(self.cfg))

    def test_board_follow_prints_new_posts_as_they_come(self):
        env = {k: v for k, v in os.environ.items() if k not in CLEAR}
        env.update(GIT_ENV, CONCLAVE_LOCAL="1", NO_COLOR="1", PYTHONPATH=str(Path(__file__).resolve().parents[1]))
        p = subprocess.Popen([sys.executable, "-m", "conclave", "board", "--follow", "--from", "dean", "--every", "0.2"],
                             cwd=self.root, env=env, stdout=subprocess.PIPE, text=True)
        self.addCleanup(p.stdout.close)
        try:
            import time
            time.sleep(1.5)
            cli(self.root, "board", "results", "from alpha, filtered out", lane="alpha")
            cli(self.root, "board", "results", "merged beta")
            self.assertIn("dean: merged beta", p.stdout.readline())
        finally:
            p.kill()
            p.wait()

    def test_a_loop_stuck_between_sessions_is_stalled_and_restart_replaces_it(self):
        import threading
        import time
        from conclave import loop
        (self.tmp / "r").mkdir()
        root = make_repo(self.tmp / "r", """
            [conclave]
            name = "stuck"
            goal = "g"
            [pope]
            notify = "none"
            [[cardinals]]
            name = "solo"
            runner = "custom"
            command = ["true", "{prompt}"]
            [loop]
            max_sessions = 4
            push = false
        """)
        cfg = config.load(root)
        scaffold(cfg)
        fake = subprocess.Popen(["sleep", "300"], start_new_session=True)  # a loop that hangs in a push
        threading.Thread(target=fake.wait, daemon=True).start()  # reap it, as init would for a real loop
        self.addCleanup(lambda: fake.poll() is None and fake.kill())
        loop.pid_path(cfg, "solo").write_text(str(fake.pid))
        loop._save(cfg, "solo", {"sessions": 3, "running": False, "last_exit": 0, "last_duration_s": 70, "step": "pushing",
                                 "step_ts": time.time() - 2400})
        lane = json.loads(cli(root, "status", "--json").stdout)["cardinals"][0]
        self.assertEqual(lane["state"], "stalled")
        self.assertIn("stuck pushing for 40m", lane["detail"])
        self.assertIn("cannot be woken", cli(root, "start", "solo").stdout)
        r = cli(root, "restart", "solo")
        self.assertIn(f"stopped loop {fake.pid}", r.stdout)
        self.assertIsNotNone(fake.wait(timeout=10))
        self.assertIn("solo: started", r.stdout)
        for _ in range(50):
            if loop.read_state(cfg, "solo").get("sessions", 0) >= 4:
                break
            time.sleep(0.2)
        self.assertEqual(loop.read_state(cfg, "solo")["sessions"], 4)


class PlaybookTests(unittest.TestCase):
    """Round 4 of the field feedback (the Halo post-mortem): read the judge, audit before splitting, price the
    house rules, approve what is merged rather than what is tried, a proof ladder, slots that say who else entered."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.root = make_repo(self.tmp, BASE.replace('done_when = "fast"', textwrap.dedent("""\
            done_when = "fast"
            rules = ["plain words", { rule = "loss within 1% of the reference", source = "judge/score.py:88" }]
            house_rules = [{ rule = "bit-identical outputs only", why = "upstream-mergeable", review = "day 3" }]
            """)) + textwrap.dedent("""
            [pope]
            notify = "none"
            ask_before_trying = ["deleting anything"]
            ask_before_merging = ["changed numerics"]
        """))
        self.cfg = config.load(self.root)
        scaffold(self.cfg)

    def test_rules_of_the_judge_and_house_rules_are_kept_apart(self):
        self.assertEqual([r.text() for r in self.cfg.rules],
                         ["plain words", "loss within 1% of the reference (source: judge/score.py:88)"])
        self.assertEqual(self.cfg.house_rules[0].text(), "bit-identical outputs only (why: upstream-mergeable; review: day 3)")
        self.assertEqual((self.cfg.pope.approve, self.cfg.pope.ask_before_merging), (["deleting anything"], ["changed numerics"]))
        text = (self.cfg.workdir / "CONCLAVE.md").read_text()
        judge, house = text.index("**The judge's rules**"), text.index("**House rules**")
        self.assertLess(judge, text.index("judge/score.py:88"))
        self.assertLess(text.index("judge/score.py:88"), house)
        self.assertLess(house, text.index("bit-identical outputs only"))
        self.assertIn("- changed numerics", text)
        self.assertIn("- changed numerics", (self.cfg.workdir / "DEAN.md").read_text())
        from conclave import devils, loop
        self.assertIn("HOUSE RULES (the team's own, not required by the judge):\n- bit-identical", devils.context(self.cfg))
        rules = loop._rules_text(self.cfg)  # a running team sees them even if its CONCLAVE.md is older
        self.assertIn("bit-identical outputs only", rules)
        self.assertIn("only before they are merged", rules)
        self.assertIn("A FAIL against a gate narrows the change", loop.SESSION_PROMPT)
        for bad in ('ask_before_trying = ["x"]\napprove = ["y"]', ):
            (self.root / "conclave.toml").write_text((self.root / "conclave.toml").read_text() + bad + "\n")
            with self.assertRaises(config.ConfigError):
                config.load(self.root)

    def test_a_house_rule_must_be_a_string_or_a_rule_table(self):
        toml = (self.root / "conclave.toml").read_text()
        (self.root / "conclave.toml").write_text(toml.replace('review = "day 3"', 'source = "x"'))
        with self.assertRaises(config.ConfigError):
            config.load(self.root)

    def test_judge_and_audit_are_scaffolded_and_status_warns_while_they_are_empty(self):
        from conclave.workspace import BRIEF_PLACEHOLDER, unfilled
        self.assertEqual(unfilled(self.cfg), ["JUDGE.md", "AUDIT.md"])
        st = json.loads(cli(self.root, "status", "--json").stdout)
        self.assertEqual((st["briefs_unfilled"], st["setup_warnings"]), (["JUDGE.md", "AUDIT.md"], []))  # no lane runs
        run = self.cfg.workdir / "run" / "alpha.pid"
        run.write_text(str(os.getpid()))  # a live loop, as far as status can tell
        out = cli(self.root, "status", "--health").stdout
        self.assertIn("JUDGE.md is still empty and 1 lane(s) are running", out)
        j = self.cfg.workdir / "JUDGE.md"
        j.write_text(j.read_text().replace(BRIEF_PLACEHOLDER, ""))
        self.assertEqual(unfilled(self.cfg), ["AUDIT.md"])
        self.assertNotIn("JUDGE.md is still empty", cli(self.root, "status", "--health").stdout)
        scaffold(self.cfg)  # never overwrites what the Dean wrote
        self.assertEqual(unfilled(self.cfg), ["AUDIT.md"])

    def test_a_gate_carries_its_stage_without_amending_the_rule(self):
        r = cli(self.root, "gate", "probe", "--rule", "probe at least 1.3x", "--check", "speedup >= 1.3",
                "--stage", "cheap", "--as", "dean")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("[stage cheap]", r.stdout)
        self.assertIn("probe [cheap]:", cli(self.root, "status").stdout)
        self.assertEqual(cli(self.root, "gate", "probe", "--stage", "full", "--as", "dean").returncode, 0)
        g = json.loads(cli(self.root, "status", "--json").stdout)["gates"][0]
        self.assertEqual((g["stage"], g["amended"]), ("full", 0))
        self.assertEqual(cli(self.root, "gate", "probe", "--stage", "huge").returncode, 2)
        self.assertEqual(cli(self.root, "gate", "nope", "--stage", "free").returncode, 2)

    def test_a_slot_says_who_else_entered_and_keeps_it_when_it_changes_hands(self):
        r = cli(self.root, "slot", "cpu-rows", "--entrants", "3", "--best", "37x", "--as", "dean")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("3 entrant(s) · best published 37x", r.stdout)
        cli(self.root, "slot", "cpu-rows", "--claim", lane="alpha")
        s = json.loads(cli(self.root, "status", "--json").stdout)["slots"]["cpu-rows"]
        self.assertEqual((s["owner"], s["entrants"], s["best"]), ("alpha", 3, "37x"))
        self.assertEqual(cli(self.root, "slot", "cpu-rows", "--entrants", "-1", "--as", "dean").returncode, 2)

    def test_init_asks_for_house_rules_apart_from_the_judges(self):
        root = self.tmp / "fresh"
        root.mkdir()
        subprocess.run(["git", "init", "-q", "-b", "main"], cwd=root, check=True)
        r = cli(root, "init", "--yes", "--goal", "g", "--rule", "tokens must match", "--house-rule", "no new core paths")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        cfg = config.load(root)
        self.assertIn("tokens must match", [x.rule for x in cfg.rules])
        self.assertEqual([x.rule for x in cfg.house_rules], ["no new core paths"])
        self.assertTrue((cfg.workdir / "JUDGE.md").exists() and (cfg.workdir / "AUDIT.md").exists())


if __name__ == "__main__":
    unittest.main()
