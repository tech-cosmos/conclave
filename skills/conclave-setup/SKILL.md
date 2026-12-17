---
name: conclave-setup
description: Install Conclave and wire its roles to models - which agent CLI and model each Cardinal (worker) runs on, which APIs the Devils (devil's advocates) call, and how to connect providers like Anthropic, OpenAI, OpenRouter, Gemini, DeepSeek, Kimi, GLM, Groq or a local Ollama. Use when the user wants to set up, configure or troubleshoot conclave.toml, connect API keys, choose models per role, or run Cardinals on a remote GPU box.
---

# Setting up a Conclave

## 1. Install

```bash
uv tool install conclave-team   # or: pipx install conclave-team (the command is `conclave`)
conclave --version
```
Needs Python 3.11+ and git, plus at least one agent CLI for the Cardinals:
`claude` (Claude Code), `codex`, `gemini`, `agy`, `opencode` or `aider`. Each must be logged in **by the user**.
`gemini` is Gemini CLI on a Gemini API key. `agy` is Google's Antigravity CLI on a Google AI Pro / Ultra
subscription: the user signs in with `agy login` (`--no-browser` on a headless box), and `conclave doctor`
checks it with `agy login --status`.

## 2. Create the config

In the target repo: `conclave init` (interactive), or non-interactive:
`conclave init --yes --goal "..." --done-when "..." --budget "..." --cardinals 3`.
It detects installed CLIs and API keys and writes `conclave.toml` plus `.conclave/`. Add
`--rule "..."` (the judge's or organisers' rules) and `--house-rule "..."` (the Pope's own), each repeatable.

Rules come in two lists, rendered under separate headings so a Cardinal can tell a rule of the competition
from a preference:

```toml
[conclave]
rules = [                       # what the judge or the organisers require; a table names where it is written
  { rule = "loss within 1% of the reference on the first step", source = "judge/score.py:88" },
]
house_rules = [                 # the Pope's own; the Dean reports what each is costing at its review time
  { rule = "bit-identical outputs only", why = "upstream-mergeable", review = "day 3" },
]

[pope]
ask_before_trying = ["deleting anything", "anything public", "spending past the budget"]   # blocks the work
ask_before_merging = ["changed numerics", "the core training loop"]   # built freely; yes before the merge
```

Plain strings still work in both lists, and `approve` is still read as `ask_before_trying`.

## 3. Wire roles to models: the two ideas

- **runner** = the program that runs the role. Cardinals need tools, so they use an agent CLI:
  `claude | codex | gemini | agy | opencode | aider | custom`. Devils can be `api` (a plain chat call, no tools)
  or any agent CLI (run read-only).
- **provider** = where the model lives, and which env var has the key. `kind = "openai"` covers any
  OpenAI-compatible URL; `kind = "anthropic"` covers Anthropic and Anthropic-compatible gateways.
  Setting `provider` on a Cardinal points its CLI at that API (it exports `ANTHROPIC_BASE_URL` /
  `OPENAI_BASE_URL` and the key), so **Claude Code can drive GLM, Kimi or DeepSeek**, and **Codex can drive
  any OpenAI-compatible model**.

### Recipes (copy into conclave.toml)

```toml
[providers.anthropic]
kind = "anthropic"
api_key_env = "ANTHROPIC_API_KEY"

[providers.openrouter]                       # 300+ models behind one key
kind = "openai"
base_url = "https://openrouter.ai/api/v1"
api_key_env = "OPENROUTER_API_KEY"

[providers.gemini]
kind = "openai"
base_url = "https://generativelanguage.googleapis.com/v1beta/openai"
api_key_env = "GEMINI_API_KEY"

[providers.deepseek]
kind = "openai"
base_url = "https://api.deepseek.com"
api_key_env = "DEEPSEEK_API_KEY"

[providers.kimi]                              # Anthropic-compatible: drive it with Claude Code
kind = "anthropic"
base_url = "https://api.moonshot.ai/anthropic"
api_key_env = "MOONSHOT_API_KEY"

[providers.local]                             # Ollama / LM Studio / vLLM: no key
kind = "openai"
base_url = "http://localhost:11434/v1"
```

```toml
[[cardinals]]                 # Claude Code with your Claude login (no provider = the CLI's own auth)
name = "core"
lane = "Make the hot loop in src/engine faster"
runner = "claude"
model = "opus"
paths = ["src/engine/"]

[[cardinals]]                 # Claude Code driving Kimi through its Anthropic-compatible API
name = "io"
runner = "claude"
provider = "kimi"
model = "kimi-k2-thinking"

[[cardinals]]                 # Codex with its own ChatGPT login
name = "tests"
runner = "codex"
model = "gpt-5-codex"

[[cardinals]]                 # Antigravity CLI with a Google AI Pro / Ultra sign-in
name = "ui"
runner = "agy"
model = "gemini-4-neon-medium"  # `agy models` lists the ids; the effort is part of the id

[[cardinals]]                 # opencode with any OpenRouter model
name = "docs"
runner = "opencode"
model = "openrouter/qwen/qwen3-coder"

[[cardinals]]                 # anything else
name = "mine"
runner = "custom"
command = ["my-agent", "--model", "{model}", "--task", "{prompt}"]

[[devils]]                    # a plain API call: cheapest way to get a different brain
name = "skeptic"
provider = "openrouter"
model = "deepseek/deepseek-r1"
persona = "a performance engineer who distrusts micro-benchmarks"

[[devils]]                    # an agent CLI as a Devil: can read the repo (read-only)
name = "codex-devil"
runner = "codex"

[[devils]]                    # agy in plan mode: reads the repo, writes nothing. Neon makes a sharp Devil.
name = "neon"
runner = "agy"
model = "gemini-4-neon-high"
```

Model names are whatever that runner/provider accepts. When unsure, leave `model` out to use the CLI's default.

## 4. Compute

Local (default): each Cardinal gets a git worktree in `.conclave/worktrees/<name>`.
Remote GPU box: clone the repo there, install conclave there, log the agent CLIs in there, then locally:
```toml
[compute]
backend = "remote"
exec_prefix = ["ssh", "gpu-box"]   # anything that runs a command on the box
remote_dir = "~/myrepo"
locks = ["gpu"]                    # Cardinals time things inside: conclave lock gpu -- python bench.py
```
Every `conclave` command except `init` and `dean` is then forwarded to the box. Use `notify = "ntfy:<topic>"`
under `[pope]` so pings reach the phone from the box.

On the box:
- Put keys in `.conclave/env` (`KEY=value` lines, `chmod 600`), or set `env_file = "..."` under `[conclave]`.
  Every `conclave` command reads it, so nothing has to be sourced first, and each loop runs in a clean
  environment built from it. Do not put `CONCLAVE_NAME` in it: identity is per session (it is ignored).
- Write the box's limits down so every agent is told them:
  ```toml
  [limits]
  max_command_min = 60     # longest single command; also the default `conclave lock` timeout
  idle_timeout_min = 30    # an idle sandbox is deleted after this
  ```
- Shared environment (one Python for several lanes)? `guard = "pip freeze | sort"` under `[compute]` makes
  `conclave lock` refuse a job when that output changed since the last one.
- The Pope's laptop will be shut: `conclave watch --every 1h --ping --detach` reports from the box.
- Loops and the watch do not restart by themselves after a box reboot: run `conclave start` (and the
  watch) from the box's own startup, e.g. a systemd user unit or `@reboot` cron line.

## 4b. Compute outside the box, and teammates outside Conclave

Conclave has no provider adapters. An executor is your own shell commands, with `{script}` `{args}` `{id}`
`{dest}` filled in (quoted):

```toml
[executors.cloud]                   # lanes can reach it: `submit` runs when a lane calls `conclave run`
submit = "./tools/submit.sh {script} {args}"    # your wrapper; it must print the job's id as its last line
status = "./tools/status.sh {id}"
logs   = "./tools/logs.sh {id}"

[executors.jarvis]                  # a cluster behind a VPN: only the operator can reach it
reach  = "operator"
submit = "sbatch --parsable {script} {args}"
fetch  = "rsync -a jarvis:runs/{id}/ {dest}/"
note   = "behind the VPN and Okta; images must be Apptainer"

[caps]                              # optional, USD, for spend recorded with `conclave spend`; warns, never pauses
daytona = 1500
"modal:dan" = 195
```

Write the command lines for the tools the Pope actually has and test each once by hand; do not guess flags.
For a `reach = "operator"` executor, tell the Pope what they will be asked to do: run the job themselves, then
`conclave job <id> --submitted <its id>` and `--done --results <where>`.

A teammate with their own agent: `conclave peer add <name> --github owner/repo --issues 6,8 --login <gh-user>`.
This needs the `gh` CLI logged in on the machine that runs `conclave peer sync` / `conclave watch`. Add
`--post` only if the Pope wants replies queued as issue comments; each one still waits for
`conclave peer send <id>`. `[pope] else_run = true` lets an overdue `conclave owe` start a command by itself:
set it only when the Pope asks for that.

`[pope] tz = "America/New_York"` shows board and decision times in the Pope's timezone (they stay UTC on disk).

## 5. Budgets

After every Cardinal session the loop records what it cost (`.conclave/spend.jsonl`); `conclave status` shows
each lane's spend and the team's total. **A spend cap is opt-in**: unless `budget_usd` or `budget_tokens` is
set, nothing is ever paused for money. Do not add one on your own; ask the Pope whether they want one.

```toml
[conclave]
budget = "2 days, $40 of API calls"   # the Pope's words, quoted to every agent; never enforced
budget_usd = 40          # opt in: every lane is paused once the team has spent this (0 or absent = no cap)
budget_tokens = 0        # opt in: a team cap in tokens (0 or absent = none)
budget_warn_at = 0.8     # the Pope is warned once at this fraction of any cap (0 = no warning)

[[cardinals]]
name = "core"
budget_usd = 15          # optional, per Cardinal: this lane alone is paused at $15
budget_tokens = 3000000  # optional, per Cardinal: the same in tokens
```

- At a limit the running session finishes and no new one starts: for that lane (its own budget) or for every
  lane (the team's). A line goes on the board under Pings, the Pope is notified through `[pope] notify`, and
  `conclave status` says `paused, budget: ...`. `conclave start` refuses the lane until the number is raised.
- **Raising a budget is the Pope's decision.** Ask them (`conclave ask`), edit `conclave.toml`, then
  `conclave start [name]`. Running loops read the new numbers at their next session.
- What can be enforced depends on the runner: `claude` reports USD (and tokens), so `budget_usd` works;
  `codex` and `agy` report tokens only, so give those lanes a `budget_tokens`; `gemini`, `opencode`, `aider` and
  `custom` report nothing Conclave reads, so their sessions show as `unknown` and no budget stops them.
  `conclave doctor` names the lanes a budget cannot see. For those, and as the hard stop for all, set a
  spending limit with the provider.
- The USD figure is Claude Code's own (`total_cost_usd`, list prices); with a non-Anthropic `provider` it may
  differ from that provider's bill.
- **Subscription logins** (Claude Max and the like): no money is charged per session, so that figure is only
  what the API would have charged, and by default it stops nothing. If the Pope wants to limit how much of the
  subscription the team uses, ask them for a number and set it as `budget_tokens`, or as `budget_usd` in
  those API-equivalent dollars.
- Devils rounds are in the same ledger and count toward the team's cap: tokens for API Devils (USD only where
  the provider's response states a cost, as OpenRouter's does), USD for a `claude` Devil, tokens for `codex`.
  With the team's cap used up, `conclave devils` refuses to run.
- Token counts are not comparable across runners (Claude Code's include cache reads), so use `budget_tokens`
  per Cardinal rather than for a mixed team.

Tuning, all optional: `[loop] max_backoff_s` (cap for the growing back-off, default 3600), `max_wait_min`
(longest `conclave wait`, default 360); `[board] keep` (live lines per section, default 200) and `max_line`
(default 600).

## 6. Check it

`conclave doctor --ping` must show no `!!` (lines marked `--` are notes: which budget is enforced, which lanes
it cannot see). Typical fixes: export the missing key; install or log in to
the CLI; add a git remote (or `loop.push = false`); give the Conclave a real goal.
Smoke test: set `[loop] max_sessions = 1`, `conclave start`, watch `conclave status` and
`conclave logs <name>`, then set it back to 0.
