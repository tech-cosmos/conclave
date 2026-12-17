<p align="center">
  <img src="https://raw.githubusercontent.com/tech-cosmos/conclave/main/docs/images/hero.jpg" alt="The Conclave: a human on the balcony, an orchestrator at the round table, worker agents at their terminals, two devil's advocates in the alcoves" width="100%">
</p>

<h1 align="center">Conclave</h1>

<p align="center">
  <b>A managed agent team for long, measurable goals.</b><br>
  One <b>Dean</b> orchestrates many <b>Cardinals</b> on any model. <b>Devils</b> argue back. You're the <b>Pope</b>.
</p>

<p align="center">
  <a href="#quickstart">Quickstart</a> ·
  <a href="#wire-each-role-to-any-model">Any model</a> ·
  <a href="#the-skills">Skills</a> ·
  <a href="#how-it-works">How it works</a> ·
  <a href="examples/">Examples</a>
</p>

---

You give it a goal with a number on it, like *"make search 2x faster"*, *"push this benchmark"* or
*"get this kernel under 50 µs"*. A team of coding agents then works on it for hours or days, each on
its own git branch. They measure before they build, write down every dead end, and check in with you
only for wins and real decisions.

It's not a swarm. A swarm is peers with no one in charge. A Conclave has a **hierarchy and a human
veto**, so it's an **agent team you manage**:

| | Role | Who plays it | What it does |
|---|---|---|---|
| <img src="https://raw.githubusercontent.com/tech-cosmos/conclave/main/docs/images/role-pope.jpg" width="72"> | **Pope** | **you** | Sets the goal, the finish line, the budget and the rules. Says yes or no to the big stuff. Gets pinged only for wins, decisions and "done". |
| <img src="https://raw.githubusercontent.com/tech-cosmos/conclave/main/docs/images/role-dean.jpg" width="72"> | **Dean** | your agent (Claude Code, Codex...) with the `conclave` skill | Reads the judge, audits where the time goes, splits the work into lanes, starts and pauses Cardinals, **verifies every claimed win**, merges, keeps the board, and calls the Devils on plans, on wins and when the team is stuck. |
| <img src="https://raw.githubusercontent.com/tech-cosmos/conclave/main/docs/images/role-cardinal.jpg" width="72"> | **Cardinals** | headless agent CLIs: `claude`, `codex`, `gemini`, `agy`, `opencode`, `aider`, or your own | One lane each, on their own branch. Fresh short sessions in a loop. **Test before building.** Commits state the measured numbers. |
| <img src="https://raw.githubusercontent.com/tech-cosmos/conclave/main/docs/images/role-devil.jpg" width="72"> | **Devils** | *different* models, via any API | Devil's advocates. They get the team's real numbers and argue back: what's wrong with the plan, what nobody tried, what to stop doing. |

> **Born in a GPU kernel competition.** The Conclave ran three Cardinals for five nights on one shared
> H100 in the Open Kernel Challenge (2026). They built a full MoE decoder layer that measured
> **2.2x faster than SGLang** on the judge's H200. That setup ships as
> [`examples/gpu-kernel-race.toml`](https://github.com/tech-cosmos/conclave/blob/main/examples/gpu-kernel-race.toml).

<p align="center"><img src="https://raw.githubusercontent.com/tech-cosmos/conclave/main/docs/images/architecture.svg" alt="Architecture: Pope above the Dean; the Dean talks to the shared board, the Devils and three Cardinals on different models" width="100%"></p>

## Quickstart

**You talk to your coding agent. It does the setup.** Install once:

```bash
uv tool install conclave-team          # the CLI (Python 3.11+, git; no other dependencies)
```

```
/plugin marketplace add tech-cosmos/conclave      # in Claude Code: the Dean skills
/plugin install conclave@conclave
```

Then, in the repo you want to improve, say:

> *Start a Conclave on making our search API 2x faster. Budget: 2 days and $40. Done when p95 is under 50 ms.*

Your agent becomes **the Dean**. It reads the repo and the code that judges the work (`JUDGE.md`: what is
checked, what the clock covers), finds or writes the command that measures the goal, records the baseline,
audits where the time goes and what the best possible number is (`AUDIT.md`), picks a model for each role
from the CLIs and keys you have, cuts one lane per large share of the time, has the Devils attack that
plan, checks the setup and starts the Cardinals. It asks you **once**, and only for what it can't decide
itself: a missing finish line or budget, logins only you can do, gray-area rules.

After that, ask in plain words:

| You say | The Dean |
|---|---|
| *"How's the Conclave?"* | Best result vs baseline per lane, in five lines, with real numbers it re-checked. |
| *"Call the Devils."* | Briefs other models with the team's real numbers and brings back ideas worth testing. |
| *"Pause the Conclave."* / *"End the Conclave."* | Stops the Cardinals, checks every branch is pushed, writes the report. |
| *"Show me a Conclave demo."* | Runs `conclave demo`: a throwaway repo, one short Cardinal session, before/after. |

**What only you do:** log in to the agent CLIs and export API keys (they're your accounts), set the goal
and the budget, and say yes or no to the big calls. You get pinged for wins, real decisions and "done".

**Just want to see it work first?** `uvx --from conclave-team conclave demo` (nothing to install). It makes a
throwaway repo with one slow script, walks you through the setup with answers filled in, runs one Cardinal
for about a minute (a few cents on Claude Haiku), and prints the numbers before and after.

Not on Claude Code? Copy `skills/conclave` and `skills/conclave-setup` into your agent's skills folder
([details](#the-skills)), or drive the CLI yourself ([commands](#commands)).

## Wire each role to any model

Every role is a few lines in `conclave.toml`. Two ideas:

- **runner**: the program that plays the role. Cardinals need tools, so they use an agent CLI
  (`claude`, `codex`, `gemini`, `agy`, `opencode`, `aider`, or `custom`). Devils can also be `api`: a plain
  chat call with no tools, which is the cheapest way to get a different brain. `gemini` is Gemini CLI on a
  Gemini API key; `agy` is Google's Antigravity CLI on a Google AI Pro / Ultra sign-in (`agy login`), which
  also serves Claude models (`agy models` lists them).
- **provider**: where the model lives, and which env var holds the key. `kind = "openai"` covers any
  OpenAI-compatible URL (OpenAI, OpenRouter, Gemini, DeepSeek, Groq, Ollama, vLLM...). `kind = "anthropic"`
  covers Anthropic and Anthropic-compatible gateways. Set `provider` on a Cardinal and Conclave points
  its CLI at that API, so **Claude Code can drive Kimi, GLM or DeepSeek** and **Codex can drive any
  OpenAI-compatible model**.

```toml
[providers.openrouter]
kind = "openai"
base_url = "https://openrouter.ai/api/v1"
api_key_env = "OPENROUTER_API_KEY"

[providers.kimi]
kind = "anthropic"
base_url = "https://api.moonshot.ai/anthropic"
api_key_env = "MOONSHOT_API_KEY"

[[cardinals]]                  # hardest lane: strongest model, your Claude login
name = "query"
lane = "Query planning and the index lookup"
runner = "claude"
model = "opus"
paths = ["src/search/"]

[[cardinals]]                  # Claude Code's harness, Kimi's brain
name = "db"
runner = "claude"
provider = "kimi"
model = "kimi-k2-thinking"

[[cardinals]]                  # mechanical lane: a cheap model through opencode
name = "serde"
runner = "opencode"
model = "openrouter/qwen/qwen3-coder"

[[devils]]                     # a plain API call
name = "r1"
provider = "openrouter"
model = "deepseek/deepseek-r1"
persona = "a database engineer who thinks every latency problem is a missing index"

[[devils]]                     # an agent CLI as a Devil, run read-only so it can look at the code
name = "codex-devil"
runner = "codex"

[[devils]]                     # Gemini on a Google AI Pro sign-in, in agy's plan mode (writes nothing)
name = "neon"
runner = "agy"
model = "gemini-4-neon-high"   # the effort is part of the id: -low, -medium, -high, -xhigh
```

Rule of thumb: **put the strongest model on the hardest lane, cheap models on mechanical lanes, and make
the Devils different model families from the Cardinals** so they don't share the same blind spots.
Full reference: [`skills/conclave-setup/SKILL.md`](https://github.com/tech-cosmos/conclave/blob/main/skills/conclave-setup/SKILL.md). Complete configs:
[`examples/`](https://github.com/tech-cosmos/conclave/tree/main/examples).

## The skills

Two [Agent Skills](https://docs.claude.com/en/docs/claude-code/skills) ship with the repo:

| Skill | Use it for |
|---|---|
| [`conclave`](https://github.com/tech-cosmos/conclave/blob/main/skills/conclave/SKILL.md) | Makes your agent **the Dean**: understands "Start a Conclave...", "How's the Conclave?", "Call the Devils", "Pause/End the Conclave". |
| [`conclave-setup`](https://github.com/tech-cosmos/conclave/blob/main/skills/conclave-setup/SKILL.md) | Installing, wiring roles to models and keys, remote GPU boxes, fixing `conclave doctor`. |

**Claude Code** (plugin):

```
/plugin marketplace add tech-cosmos/conclave
/plugin install conclave@conclave
```

On Claude Code 2.1.275 or later, one line does both: `/plugin install conclave --marketplace tech-cosmos/conclave`

**Other agents**: copy `skills/conclave` and `skills/conclave-setup` into your agent's skills folder.
For Codex that's `~/.codex/skills/`. `conclave dean` also opens your configured Dean with its playbook
(`.conclave/DEAN.md`) already loaded.

## How it works

<p align="center"><img src="https://raw.githubusercontent.com/tech-cosmos/conclave/main/docs/images/session-loop.svg" alt="Session loop: read, claim, measure first, build, commit with numbers, stop; the loop restarts with a fresh session" width="100%"></p>

**Memory lives in files and git, never in a chat context.** Each Cardinal session starts fresh, reads its
briefs, does one cycle (45-90 min), commits, writes notes and exits. The loop starts the next session, so
a Cardinal can run for days without its context filling up or drifting.

```
conclave.toml              every role → runner / model / provider; compute; loop settings
.conclave/
  CONCLAVE.md              the rules every Cardinal reads first (yours to edit)
  DEAN.md                  the Dean's playbook, filled in for this Conclave
  JUDGE.md                 how the work is scored, quoted from the judge's code; the Dean writes it first
  AUDIT.md                 where the time goes, the floor, faster paths that exist, what others published
  COORD.md                 the shared board: Pope's decisions · Claims · Results · Handoffs · Requests · Pings
  board-archive/<day>.md   older board lines (COORD.md keeps the newest 200 per section)
  messages.json            direct messages and questions for the Pope (`tell`, `ask`, `answer`)
  spend.jsonl              what every finished session cost, one line each (the totals in `status` are summed from it)
  gates.json slots.json peers.json jobs.json ledger.json
                           pinned rules and results · slot owners · outside teammates, outbox, owed results ·
                           jobs on outside compute · money spent with providers
  env                      optional: the team's keys (KEY=value, chmod 600); every command and loop reads it
  lanes/<name>.md          one brief per Cardinal (`conclave assign` replaces it and archives the old one)
  WATCH.md                 the latest `conclave watch` report
  worktrees/<name>/        each Cardinal's checkout on branch conclave/<name>, with STATE-<name>.md and NOTES-<name>.md
  devils/<round>.md        every Devils round, answers side by side
  logs/                    loop logs and full session transcripts
```

What's built in, so you don't have to ask:

- **Test before building.** Every idea gets a cheap measurement and a pass mark first. Most die there,
  and get logged as dead ends, with how they were tried (the call, where in the pipeline, the number, the
  date), so nobody tries them twice and nobody inherits "X was not faster" as a fact.
- **The judge's rules and your house rules are kept apart.** `rules` in `conclave.toml` are what the judge
  or the organisers require (with where they say so); `house_rules` are your own, stricter preferences, each
  with a reason and a review time. The Dean tells you what each house rule is likely costing; the Devils are
  asked which one costs the most.
- **Ask before merging, not before trying.** `[pope] ask_before_trying` (money, deleting, anything public)
  blocks the work; `ask_before_merging` (changed numerics, sensitive paths) lets a lane build and measure
  freely, and the ask reaches you with the number attached.
- **A failed gate narrows the change before it kills it.** If a change fails only for some sizes or modes,
  it is kept behind that condition and measured again.
- **Every Cardinal keeps its own git trail**: its own branch, a one-page `STATE`, a long `NOTES` log,
  commits that state the measured numbers, pushed after every session.
- **The board is safe for concurrent writers.** It uses a file lock and atomic replace, so ten Cardinals
  writing at once lose nothing.
- **An idle Cardinal gets paused**, not handed busywork.
- **Back-off.** A session that dies in seconds without a commit (expired login, usage limit, outage)
  backs off instead of burning the budget, longer each time; `status` says which it was.
- **Spend is counted, and you can cap it.** After every session the loop records what it cost. Nothing is
  paused for money unless you set a cap; with one, you are warned at 80% and at the limit no new session
  starts ([Budgets](#budgets)).
- **Waiting costs nothing.** A Cardinal that depends on a long job ends its session with
  `conclave wait --file results.json` (or a board line, a free lock, a time, an answer) and its loop
  sleeps until that holds, instead of waking every 15 minutes to look.
- **The CLI signs and stamps every board line.** Posts from outside a Cardinal's session are never
  recorded under a Cardinal's name, and `conclave board --since last` shows each reader only what is new.
- **Shared hardware.** `conclave lock gpu -- python bench.py` serializes timing runs, so numbers from
  Cardinals sharing one GPU stay clean.
- **The Pope's veto.** Rule changes, deletions, anything public, new logins and overspending all go to you first.

## Commands

| Command | What it does |
|---|---|
| `conclave demo [dir]` | Try it: a throwaway repo with a slow script, the wizard pre-filled, one short Cardinal session, before/after numbers. |
| `conclave init` | Wizard: writes `conclave.toml` and `.conclave/`. Detects installed CLIs and API keys. `--yes` for no questions. |
| `conclave doctor [--ping]` | Checks git, runners and keys, and says which budget is enforced and which lanes it cannot see; `--ping` makes one tiny call per Devil provider. |
| `conclave start [names]` / `resume` | Start (or restart) Cardinal loops in the background, in the project's own environment; says whether the first session really began. Wakes a sleeping lane. A lane whose budget (or the team's) is used up is not started: raise the budget first. |
| `conclave status [--health] [--all] [--json]` | Per lane: working / waiting (for what) / sleeping (until when) / stalled / dead / paused (and whether a budget did it), last session and its cost, spend against the lane's budget, assignment, last post. Then the team's spend against its budget, questions for the Pope, unread messages, lock queues. `--health` adds failed pushes, limit exits, fast exits, unpushed work. |
| `conclave watch [--every 1h] [--ping] [--detach]` | The steward on the box: writes `.conclave/WATCH.md` on a schedule and can ping you the summary. `--once` for cron, `--stop` to end it. |
| `conclave tell <lane> "<msg>"` | A direct message, put into that lane's next session prompt (and it wakes a sleeping lane). Stays in `status` until `conclave ack <id>`. |
| `conclave ask "<question>" [--recommend "..."] [--wait]` / `asks` / `answer <id> "<text>"` | The Pope's queue: agents ask (you get notified), with what they would do, you answer from anywhere, the asker is woken with the answer. |
| `conclave assign <lane> <brief.md>` | Replace a lane's brief (the old one is archived). |
| `conclave retire <lane>` | Stop a lane for good and hide it from `status`. |
| `conclave wait --file/--board-line/--lock-free/--until/--answer/--job/--gate` · `conclave sleep 45m` | For Cardinals: start my next session when this holds. |
| `conclave gate <name> --rule "..." [--check "<expr>"] [--stage free\|cheap\|full]` · `conclave result <gate> k=v ...` | Pin an acceptance rule before the results; lanes post numbers and get PASS / FAIL against it. `--amend` records a visible rule change; `--judge pass\|fail` for rules in words; `--stage` marks the step of the proof ladder. |
| `conclave owe <who> "<result>" --by <when> --else "..."` · `owe done <id>` | A result someone owes by a time, with a fallback that is announced (and sent to a lane with `--else-tell`) when it is overdue. Kept in the project, checked by every loop. |
| `conclave peer add\|set\|sync\|outbox\|send\|drop\|remove` | Teammates outside Conclave: presence, their GitHub issue comments onto the board, messages for them held until you approve. |
| `conclave slot <name> [--owner --branch --status] [--entrants N --best X] [--claim] [--free]` | Who holds which scarce place (a track, a judge slot), and how crowded it is: entrants so far, the best published result. A claim on a held slot is refused. |
| `conclave run --on <executor> <script> [-- args]` · `conclave jobs` · `conclave job <id> ...` | Jobs on compute outside the box, through executors you define. Unreachable ones become requests to the operator. |
| `conclave spend [<provider> <amount> --owner --job]` | Money spent with providers, per owner, against optional caps. |
| `conclave decisions [--since] [--by]` | Who decided what and when: the Pope, the operator, the Dean, answers, gate rules. |
| `conclave devils "<brief>" [-f file] [--only name]...` | One Devils round, in parallel. Answers land in `.conclave/devils/`. |
| `conclave restart <names> [--now]` | Replace a lane's loop that is alive but not moving (`status` says `stalled`, stuck on a pull or push). A running session is left alone unless `--now`. |
| `conclave operator [note\|close\|schedule\|remind\|watcher\|drop]` | The operator's own state file (`.conclave/OPERATOR.md`): hard limits, standing approvals, what waits on the human, what the human decided, entries of record. Schedules and watchers are kept here too, not in a chat session. |
| `conclave approve <name> "<what>" --by <human> [--scope] [--budget 6h\|$200] [--until]` · `--use 1.5h` · `--revoke` | Record an approval the human gave, with its scope, budget and expiry. Lanes see it in their prompt and draw on it; `status` shows what is left; every change is kept. |
| `conclave handoff [--to <model>] [--judgement "..."]` · `--resume --model <m>` · `--emit-setup` | Write `.conclave/HANDOFF.md` for the next operator session from live state (lanes, branch tips, gates, locks, spend, Requests, approvals, schedules). The new session resumes with one command. |
| `conclave pause [names] [--now]` | Stop after the current session (`--now` kills it). Warns about unpushed work. A reached budget does the same by itself. |
| `conclave end [--out path]` | Stop everything, check every branch is pushed, write the report with what each lane spent (e.g. into your Obsidian vault). |
| `conclave ping "<msg>"` | Notify the Pope: desktop, phone (`ntfy:<topic>`) or any command. |
| `conclave board <section> "<line>" [--as pope\|dean]` | Post a line to COORD.md, stamped and signed by the CLI. A time typed at the start of the text ("Pope 17:35Z: ...") is dropped. Sections take any case or a prefix (`decisions`, `res`, `req`). |
| `conclave board [section] --since last\|2h\|09:30 [--from name] [--tz zone] [--json]` | Read the board in time order across sections; `last` = since you last asked. `--follow` keeps printing new posts as they come (a watcher to leave running); `--tz America/New_York` (or `[pope] tz`) shows times in your zone. |
| `conclave lock <name> [--timeout min] [--log-dir d] [--on-acquire cmd] [--detach] -- <cmd>` | Run a command holding a shared lock (one GPU, one judge). `--detach` queues it so it survives the caller. |
| `conclave logs <name>` · `conclave logs --scan [--redact]` | Tail a Cardinal's latest session transcript; or check every session log for keys and tokens before you publish them. |
| `conclave dean` | Open your Dean agent with the playbook loaded. |

## Remote compute (GPU boxes, sandboxes)

Clone the repo on the box, install `conclave` there, and log the agent CLIs in there (only you can do that
part). Then, locally:

```toml
[compute]
backend = "remote"
exec_prefix = ["ssh", "gpu-box"]   # anything that runs a command on the box
remote_dir = "~/myrepo"
locks = ["gpu"]
```

Every command except `init` and `dean` is forwarded to the box. Set `[pope] notify = "ntfy:<topic>"` so pings
reach your phone. **Cloud sandboxes are sometimes deleted when stopped**, so run `conclave end` first: it warns
about anything unpushed.

Put the team's keys in `.conclave/env` on the box (`KEY=value` lines, `chmod 600`; or point `[conclave] env_file`
at another file). Every `conclave` command reads it by itself, and each loop runs in a clean environment built
from it, so a lane started from inside another agent's session does not inherit that session's login. Tell the
agents the box's limits, and let the steward report while your laptop is shut:

```toml
[limits]
max_command_min = 60     # the provider cuts any command after this (also the default `conclave lock` timeout)
idle_timeout_min = 30    # an idle sandbox is deleted after this

[compute]
guard = "pip freeze | sort"   # a locked job is refused if this output changed since the last one
```

```bash
conclave watch --every 1h --ping --detach   # on the box: a report in .conclave/WATCH.md and on your phone
conclave asks                               # from anywhere: what is waiting on you
conclave answer 7 "yes, two more GPU hours"
```

## Budgets

After each session the loop reads what it cost from the runner's own output and appends it to
`.conclave/spend.jsonl`, so totals survive restarts. **A cap is opt-in.** Without `budget_usd` or
`budget_tokens`, spend is only shown and Conclave never pauses for money, whatever the `budget` line says.

```toml
[conclave]
budget = "2 days, $40 of API calls"   # your words, quoted to every agent; never enforced
budget_usd = 40          # opt in: every lane is paused once the team has spent this
# budget_tokens = 0      # the same in tokens, for lanes whose runner reports no price
# budget_warn_at = 0.8   # you are warned at this fraction of a cap (0 = no warning)

[[cardinals]]
name = "query"
budget_usd = 15          # optional: this lane alone is paused at $15
```

At the warning mark you get one ping. At a limit the loop sets the same stop flag as `conclave pause`: a running
session finishes, no new one starts (for that lane, or for every lane when it is the team's budget), a line goes
on the board under Pings and you are notified through `[pope] notify`. `conclave status` shows the lane as
`paused, budget: ...`. To go on, raise the number in `conclave.toml` and run `conclave start`. A budget is
checked between sessions, so the last session can go past it by up to its own cost.

What each runner reports, in the form Conclave starts it:

| Runner | Recorded | From |
|---|---|---|
| `claude` | USD and tokens | the final `result` event of its stream-json transcript (`total_cost_usd`). It is Claude Code's own figure at list prices: on a subscription login it is what the API would have charged, and with a non-Anthropic `provider` it may not match that provider's bill. |
| `codex` | tokens only | the `tokens used` line that ends `codex exec`. Only `budget_tokens` can stop a Codex lane. |
| `agy` | tokens only | the `usage` of the final result (`--output-format stream-json` for a Cardinal, `json` for a Devil): `total_tokens`, which is input plus output. Thinking and cache-read tokens are recorded in the detail but not in the total. On a subscription the real limit is the plan's five-hour and weekly quota (`agy usage`). |
| `gemini`, `opencode`, `aider`, `custom` | unknown | Conclave does not read spend from these yet (`gemini -p` prints none in text mode). Their sessions are recorded and shown as **unknown**, never as $0, and no budget can stop them: use your provider's own spending limit for these lanes. |

**On a subscription login** (Claude Max and the like) no money is charged per session, so the dollars in
`status` are only what the API would have charged. Leave the cap off, or use it to limit how much of the
subscription the team may use: a `budget_tokens`, or a `budget_usd` in those API-equivalent dollars.

A session that is killed at its time limit before it prints a result is recorded as unknown too.

**Devils are counted too.** Each Devil's answer goes into the same ledger and into the team's total and cap
(`status` shows their share). A Devil called over an API is recorded in tokens, as the API reports them; a
dollar figure is recorded only when the response states one (OpenRouter does), because Conclave has no price
list. A `claude` Devil reports USD, a `codex` Devil tokens. When the team's cap is used up, `conclave devils`
refuses to start a round. The Dean's own session is not counted.

## Working with people and compute outside the team

**Gates.** The best decisions come from writing the rule before seeing the numbers:

```bash
conclave gate svg --rule "no area wholly below 0; dev-3 at least 0.80" --check "dev3 >= 0.80 and min_area >= 0"
conclave result svg dev3=0.82 min_area=-0.1      # a lane: -> FAIL, on the board and in status
```

A `--check` may use the result's names, numbers, `+ - * /`, comparisons, `and / or / not`, `min / max / abs`;
it never runs code. A pinned rule is never edited: `--amend` adds a new version, and `status` then says the rule
changed and which results were judged under the old one. A rule in words only is judged by a person
(`conclave gate <name> --judge pass --why "..."`).

**Prove cheapest first.** The playbook proves an idea in three steps, a gate for each: free (a local
correctness check), cheap (the smallest paid run, on a few points), full (the judged measurement). Mark them
with `--stage free|cheap|full`; `status` shows the stage, so you can see which ideas are stuck between steps.
A standing approval lets the full run start as soon as the cheap one passes its bar:

```bash
conclave gate probe --rule "probe at least 1.3x on 3 points" --check "speedup >= 1.3" --stage cheap
conclave approve full-row "run the full row if probe >= 1.3x" --by shivam --budget '$50' --gate probe
conclave gate probe --stage full      # move a gate to the next step; the rule itself is unchanged
```

**Peers** are teammates who work outside Conclave, with their own agent:

```bash
conclave peer add dan --github acme/halo --issues 6,8 --login dan-gh --post
conclave peer set dan --status limited --until 12h --quiet-until 6h --note "usage limit"
conclave owe dan "verified full benchmark" --by 2026-12-10T12:00Z --else "launch our fallback runner" --else-tell bake
conclave tell dan "please post the B200 log" --issue 8     # goes to the outbox
conclave peer outbox ; conclave peer send 1                # you approve; only then is it posted
```

Their new issue comments are copied to the board (section Peers) by `conclave peer sync` and by every
`conclave watch` cycle, through the `gh` CLI you are logged in to; Conclave holds no token. **Nothing is posted
to GitHub without `conclave peer send <id>`**, and not at all unless the peer was added with `--post`. That
command is refused inside a Cardinal's or the Dean's own session; this is a guard rail for cooperative
agents, not a sandbox. Only
comments written after `peer add` are read. An overdue `owe` is announced once on the board and to you; a
command as fallback (`--else-run`) needs `else_run = true` under `[pope]`.

**Executors** are compute outside the box, described by your own commands. Conclave ships no provider code:

```toml
[executors.jarvis]
reach  = "operator"                 # lanes cannot reach it: a run becomes a request you fulfil
submit = "sbatch --parsable {script} {args}"   # must print the job id as its last line
status = "squeue -h -j {id} -o %T"
fetch  = "rsync -a jarvis:runs/{id}/ {dest}/"
note   = "behind the VPN; images must be Apptainer"
```

A lane runs `conclave run --on jarvis train.sh -- --epochs 3`, then `conclave wait --job <id>`. With
`reach = "lane"` (the default) `submit` runs at once. With `reach = "operator"` you are pinged, run it
yourself, and report with `conclave job <id> --submitted <its id>`, then `--done --results <path or URL>` or
`--failed "why"`, which wakes the lane. Conclave does not run the commands on your laptop for you.

**Provider spend** that Conclave cannot see (GPU hours, a teammate's account) is recorded by hand, with
optional caps. A cap here warns you; it cannot pause anything:

```toml
[caps]
daytona = 1500
"modal:dan" = 195        # provider:owner
```

`conclave spend modal 45 --owner dan --job m1` records it; the same `--job` again replaces the amount, so a
job is never counted twice.

## Handing the operator seat to a new session

The operator (you, or an AI session steering for you from a laptop) runs out of context, restarts, or moves
between models. Lanes never depend on it being online; what *it* needs is kept in the project too:

```bash
conclave operator note limits "the free Daytona credit cannot start GPU sandboxes"
conclave ask "Raise the H200 budget to 6h?" --recommend "yes: seed 2 needs it" --as operator
conclave approve h200 "H200 runs for the assembly track" --by shivam --scope conclave/bake --budget 5h --until 24h
conclave approve h200 --budget 6h            # raised mid-run: kept on record, shown in `decisions`
conclave approve h200 --use 1.5h             # a lane (or you) records what it used; `status` shows what is left
conclave operator schedule hourly --cron "17 * * * *" --prompt-file prompts/hourly.md
conclave operator remind fallback --at 2026-12-10T12:00Z --prompt "no verified result? launch the fallback"
conclave operator watcher board --cmd "conclave board --follow --from dean"
```

`conclave operator` prints `.conclave/OPERATOR.md`, rebuilt from the project after every change: hard limits,
standing approvals (who granted them and when, what is left), what waits on the human (open `ask`s with their
recommendation), what the human decided, and entries of record (slots and their branch tips). A one-shot
reminder is announced on the board and to you when due, by any loop or `watch`, so it outlives the session
that set it.

To hand over:

1. The outgoing session: `conclave handoff --to <model> --judgement "what I would do next, and why"`. It writes
   `.conclave/HANDOFF.md` from live state (lanes, branch tips, gates, locks, spend, open Requests, approvals,
   the operator file, schedules with their full prompts) and posts that it is handing over.
2. You restart on the new model and say "read .conclave/HANDOFF.md".
3. The new session: `conclave handoff --resume --model <model>` posts that it took over and prints the
   schedules and watchers to recreate; then `conclave status --health`.

## `status --json`

`conclave status --json` is meant for scripts. Top level: `name`, `goal`, `now`, `stopped`, `cardinals`,
`asks` (open questions), `messages` (unacknowledged), `locks` (`{name: [holder, waiters...]}`), `gates`
(`name`, `state`: PASS / FAIL / awaiting judgement / no result yet, `rule`, `check`, `stage`, `pinned`, `pinned_by`,
`amended`, `stale`, `last`), `slots` (with `entrants`, `best` when set), `briefs_unfilled` (`JUDGE.md` / `AUDIT.md`
not written yet), `setup_warnings` (the same, once lanes are running), `peers` (with `presence`), `owes` (with `overdue_s`), `outbox`, `jobs`
(open ones), `providers` (`provider`, `owner`, `usd`, `cap`, `left`), `approvals` (live ones: `name`, `what`,
`by`, `scope`, `budget`, `unit`, `used`, `left`, `until`, `gate`, `uses`), `claims`,
`requests`, `pings`, and `spend` for the whole team: `usd`, `tokens`, `sessions`, `no_usd_sessions`,
`unknown_sessions`, `budget_usd`, `budget_tokens`, `warn_at`, `unknown_lanes`, `text`. Each Cardinal:

| Field | Meaning |
|---|---|
| `state`, `detail` | `working`, `waiting`, `sleeping`, `stalled`, `dead`, `paused`, `retired`, `finished`, `not started`, and one sentence of why |
| `pid`, `sessions`, `running`, `started` | loop process (null if none), session count, whether a session is running and since when |
| `running_for_s`, `wakes_in_s`, `next_wake`, `waiting_for`, `sleep_reason` | timing of the current session or the current sleep |
| `step`, `step_ts` | between sessions only: what the loop is doing (`pushing`, `checking budgets`...) and since when; a step that lasts 10 minutes makes the lane `stalled` |
| `last_exit`, `last_result`, `last_duration_s`, `last_end`, `last_log`, `last_session` | how the last session ended: `ok`, `failed`, `timed out`, `auth failed`, `usage limit`, `runner missing` |
| `paused_reason` | for a `paused` lane that a budget stopped: `budget: <who> reached its budget: <spent> of <limit>`; null otherwise |
| `spend` | `usd`, `tokens` (sums over the sessions that reported them; **null = not reported, not zero**), `sessions`, `no_usd_sessions`, `unknown_sessions` (neither figure), `budget_usd`, `budget_tokens` (null = none), `reports` (`usd`, `tokens` or `unknown`: what this runner can report), `text` (the line `status` prints) |
| `last_spend` | `{usd, tokens}` of the last session, null where the runner did not report it |
| `assignment`, `last_commit`, `last_board`, `state_head`, `inbox` | what it is working on, its last commit and board post, the top of its STATE file, unread message ids |
| `health` | `loop_alive`, `fast_exits_in_a_row`, `limit_exits`, `auth_failures`, `timeouts`, `push_failures`, `last_push_error`, `last_push_ok`, `unpushed` |

`conclave board --json` and `conclave asks --json` give the board and the question queue the same way.

## Safety

Cardinals run unattended **with full permissions in their worktree** (`claude --dangerously-skip-permissions`,
`codex --dangerously-bypass-approvals-and-sandbox`, `gemini --yolo`, `agy --dangerously-skip-permissions`). That's what makes overnight runs
possible, and it also means they can run any command your user can. **Run Conclaves in a container, VM or
cloud sandbox** unless you trust the repo and the lanes. Keep secrets out of the box. If you pay per token,
set a [spend cap](#budgets): Conclave pauses the team when it is reached, for the lanes whose runner reports its spend (`claude` in USD,
`codex` and `agy` in tokens) and for the Devils. It checks between sessions and cannot see the other runners or the Dean, so keep
a spending limit on your provider dashboards as the hard stop. Devils that run on an agent CLI are started
read-only.

## Status

`v0.4`: the loop, the board, the Devils, the skills, and local and remote compute all work. They're covered by
tests that use a stand-in agent (`python -m unittest discover tests`), and were checked end to end with real
Claude Code Cardinals and OpenRouter Devils, and in `v0.3.2` with `agy` Cardinals and Devils on a Google AI Pro
sign-in. Cost tracking per Cardinal with a budget pause is in (USD for `claude`, tokens for `codex` and `agy`; the
other runners are recorded as unknown). Next up: a live web view of the board,
spend for the remaining runners, and first-class Daytona/Modal backends. Issues and PRs are welcome.

## License

MIT
