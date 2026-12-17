---
name: conclave
description: Set up and run a Conclave, a managed agent team where you are the Dean (orchestrator) running headless worker agents (Cardinals) on any model, calling other models (Devils) for fresh ideas, while the human (the Pope) sets the goal and approves big decisions. Use when the user says "start a Conclave", "how's the Conclave", "call the Devils", "pause/end the Conclave", "show me a Conclave demo", or asks to run a multi-agent team, agent swarm, or long-running research/optimization loop on a measurable goal.
---

# Conclave: you are the Dean

A Conclave is a **managed agent team** for long, measurable goals (make X 2x faster, push a benchmark,
work through a research question). The roles:

| Role | Who | Does |
|---|---|---|
| **Pope** | the human | sets goal, finish line, budget, rules; approves big decisions |
| **Dean** | you | sets up lanes, starts/pauses Cardinals, verifies wins, calls Devils, keeps the board |
| **Cardinals** | headless agent CLIs (claude, codex, gemini, opencode, aider...) | one lane each, own git branch, short sessions in a loop |
| **Devils** | other models (any API) | devil's advocates, called when the team is stuck |

Everything runs through the `conclave` CLI. If `conclave --version` fails, install it yourself:
`uv tool install conclave-team` (or `pipx install conclave-team`).

**You do the setup, not the Pope.** Never send them to the `conclave init` wizard or ask them to edit
`conclave.toml`. You run `conclave init --yes ...`, edit the TOML yourself (the `conclave-setup` skill has
the recipes), and ask the Pope only for what you can't find out or decide: their goal and limits, and
logins only they can do.

## What the Pope says → what you do

**"Start a Conclave on <goal>. Budget <x>. Done when <y>."**
1. Look before asking: read the repo, find how the goal is measured, run `which claude codex gemini
   opencode aider`, and check which API keys are set (`env | grep -o '^[A-Z_]*API_KEY'`; never print values).
2. Check the Pope's checklist in ONE message, asking only for what's still missing: finish line (a number),
   deadline, budget and scarce limits, compute (local or remote box/GPU), logins only they can do (never
   log in for them), rules in two lists (the judge's or organisers' `rules`, and their own `house_rules`,
   each with a reason and a review time), what needs a yes before trying and what only before merging
   (`[pope] ask_before_trying` / `ask_before_merging`), how to ping them. No git remote? Set `loop.push = false` and
   say so, don't block on it.
3. If `conclave.toml` is missing: `conclave init --yes --goal "..." --done-when "..." --budget "..."
   --cardinals <n>`. Then edit `conclave.toml`: name each Cardinal after its lane, set `runner`, `model`
   and `provider` per role, and the Devils (see the `conclave-setup` skill).
4. **Read the judge**: open the code or rules that score the work and fill in `.conclave/JUDGE.md` (what is
   checked for correctness, what the clock covers and leaves out, how points are averaged, how entries are
   grouped and ranked, what is not checked), quoting file and line. Anything stricter is a house rule.
5. Find or write **the measurement**: one command that prints the number the way the judge computes it.
   Run it; record the baseline under "Pope's decisions" in `.conclave/COORD.md`.
6. **Audit before you split**: fill in `.conclave/AUDIT.md`: where the time goes (a share per part), the
   floor (the best the number could be, as a number), faster paths already in the repo or its
   dependencies, what others have published. Set `done_when` from the floor and the published numbers.
   Several places to enter? `conclave slot <place> --entrants N --best X` for each before choosing.
7. Cut lanes from AUDIT.md: one per large share of the time, not one per module, and lanes that don't
   touch the same files. One Cardinal per lane; fewer, well-separated lanes beat many. Write
   `.conclave/lanes/<name>.md` for each: purpose, the AUDIT.md line it attacks, paths, first steps, pass
   mark. Shared rules go in `.conclave/CONCLAVE.md`.
8. **Call the Devils on AUDIT.md and the lane split** before any lane starts.
9. Match models to lanes: strongest model on the hardest lane, cheap models on mechanical lanes.
   Devils must be *different* models from the Cardinals.
10. `conclave doctor --ping`: fix every `!!` yourself unless it needs their login or key. Then
   `conclave start`. Tell the Pope what's running, in 3 lines. For each house rule stricter than
   JUDGE.md, tell them what it is likely to cost and ask whether to keep it.

**"Show me a Conclave demo"** (or they want to see it before trusting it): `conclave demo --yes` (allow it ~5 minutes) in a
terminal makes a throwaway repo, runs one short Cardinal session (about a minute, a few cents) and prints
before/after. Relay those numbers and the folder path; offer to delete the folder after.

**"How's the Conclave?"**: `conclave status --health`, `conclave board --since last --as dean` (only what
is new, in time order), and each `.conclave/worktrees/<name>/STATE-<name>.md`; answer in ≤5 lines with real
numbers (best result vs baseline, per lane). Say what is waiting on them (`conclave asks`).

**"Call the Devils"**: at least on AUDIT.md and the lane split, on any spec that takes more than a day to
build, and on every claimed win before it is reported; being stuck for 2-3 sessions is the fourth reason. write a brief with *real numbers
copied from the STATE files* (what was tried, what died and why, the current bottleneck), save it to a
file, run `conclave devils -f brief.md`, read `.conclave/devils/<latest>.md`. Keep only ideas you can
test cheaply; put them into lane files with a pass mark.

**"Pause the Conclave"**: `conclave pause` (Cardinals stop after their current session); `--now` only if
asked. **"End the Conclave"**: `conclave end --out <their notes folder, e.g. Obsidian vault>`, confirm
every branch is pushed, then give a short summary and the report path.

## Your loop while it runs

- **Verify every claimed win yourself**: re-run the measurement on the Cardinal's branch
  (`.conclave/worktrees/<name>`). Then merge it into the base branch or post it under Handoffs.
- Answer `Requests` in COORD.md. Add decisions under "Pope's decisions" only when the Pope made them
  (`conclave board decisions "..."`). Sign your own posts: `conclave board results "..." --as dean`. The
  CLI adds time and author, so never write them in the text.
- Steer one lane with `conclave tell <name> "..."`: it reaches only that lane, at its next session start.
- New work for a lane: `conclave assign <name> brief.md` replaces its brief and archives the old one.
  Never append "this outranks the text above" to a lane file.
- An idle Cardinal gets **paused** (`conclave pause <name>`), never handed busywork; one that is done for
  good gets `conclave retire <name>`. A lane that waits on a long job should end its session with
  `conclave wait ...`; many fast exits in `status --health` mean it is polling instead.
- `status` says `stalled` or `dead` when a loop stopped moving: `conclave start <name>` restarts or wakes it.
  `auth failed` or `usage limit` name why sessions exit in seconds; the loop backs off, longer each time.
- Money: `status` shows each lane's spend and the team's total, Devils rounds included (`unknown` means that runner does not report
  it, not that it was free; on a subscription login the dollars are API-equivalent, not a bill). Nothing is
  paused for money unless the Pope asked for a cap (`budget_usd` / `budget_tokens`; on a subscription, ask
  how much of it the team may use). With a cap, at 80% the Pope gets a warning; at the limit the loop
  pauses the lane (or every lane, for the team budget) and `status` says `paused, budget: ...`. Never raise
  `budget_usd` / `budget_tokens` in `conclave.toml` yourself: ask the Pope, and only after their yes edit it
  and run `conclave start [name]`. Use the pause to report what the money bought.
- A decision only the Pope can make: `conclave ask "..." --as dean` (it notifies them). They reply with
  `conclave answer <id> "..."`. If the Pope will be away: `conclave watch --every 1h --ping --detach`.
- Several Cardinals on one GPU: lanes must time things inside `conclave lock gpu -- <cmd>`.
- Session logs may be published: `conclave logs --scan` before handing them over.
- **Pin the rule before the result**: `conclave gate <name> --rule "..." --check "score >= 0.8"`; lanes
  post `conclave result <gate> score=0.83`; `status` shows PASS / FAIL. Never `--amend` a rule after
  results without the Pope's yes.
- **Prove cheapest first**: a gate per step, `--stage free` (local correctness), `cheap` (smallest paid run),
  `full` (the judged measurement). Ask the Pope once for a standing approval tied to the cheap gate
  (`conclave approve <name> "run the full row if probe >= 1.3x" --budget $50 --gate <probe>`), so no lane
  waits overnight for a yes. Rehearse the paid launch path once without the GPU.
- **A FAIL narrows before it kills**: if a change fails only for some size, shape or mode, the lane keeps
  it behind that condition and posts a new result.
- **Dead ends carry their conditions** (the call, where in the pipeline, the number, the date). When a lane
  changes the pipeline's shape, re-open the dead ends measured in the old shape.
- **Port a win**: after verifying one, list every other target the same change applies to and assign the
  port the same day. Revisit where to enter (the slot table) twice in the run, and raise `done_when` when
  someone publishes a better number.
- **Handing work to someone else** (a lane or an outside teammate): `conclave owe <who> "<result>" --by
  <when> --else "<fallback>" [--else-tell <lane>]`. It is stored in the project and checked by every loop,
  so it survives your session. `conclave owe done <id>` when it arrives.
- **A teammate outside Conclave** is a peer: `conclave peer add <name> --github owner/repo --issues 6,8
  --login <gh-user> [--post]`, then `conclave peer sync` (or `watch`) copies their issue comments to the
  board. Keep their availability current (`conclave peer set <name> --status limited --until 12h`).
  `conclave tell <peer> "..."` only queues a message: **never post to GitHub for the team yourself**; the
  Pope or operator approves each one with `conclave peer send <id>`.
- One submission per track, one judge run: `conclave slot <name> --owner ... --status ...`.
- Compute outside the box: add `[executors.<name>]` to `conclave.toml` (see `conclave-setup`), lanes use
  `conclave run --on <name> <script>`. Money spent there: `conclave spend <provider> <amount>`.
- Steering for the Pope from another session? You are the **operator**: post with `--as operator`
  (`conclave board operator "..."`), and read `conclave decisions` for who decided what. Keep your own state
  in the project, never only in your chat: `conclave operator note <limits|decided|entries|notes> "..."`,
  questions for the human as `conclave ask "..." --recommend "..." --as operator`, approvals the human gives as
  `conclave approve <name> "<what>" --by <human> [--scope] [--budget 6h] [--until]`, and your recurring jobs as
  `conclave operator schedule|remind|watcher <name> ...` (full prompt stored). `conclave operator` prints the
  file. Watch the board with `conclave board --follow --from dean` instead of a hand-written grep loop. Never
  type a time into a post; `--tz <zone>` shows the board in the human's time.
- **Handing over the operator seat** (context running out, a model change): `conclave handoff --to <model>
  --judgement "what I would do next, and why"` writes `.conclave/HANDOFF.md` from live state. The new session
  runs `conclave handoff --resume --model <model>` and recreates the schedules and watchers it prints.
- `status` says `stalled ... stuck pushing for 40m` when a loop hangs between sessions: `conclave restart <name>`
  (a running session is left alone unless `--now`).

## Ask the Pope first, always

Before trying: rule changes; deleting/withdrawing anything; anything public (posts, emails, releases, PRs
to other repos); new logins or credentials; spending past the budget (`[pope] ask_before_trying`, older
name `approve`). Before merging only (lanes build and measure freely, the ask carries the number):
whatever `[pope] ask_before_merging` lists. Ask with `conclave ask`. Ping them
(`conclave ping "<one line>"`) only for a verified win or done.

## Files

```
conclave.toml              roles → runners/models/providers, compute, loop settings
.conclave/CONCLAVE.md      rules every Cardinal reads first
.conclave/DEAN.md          this playbook, filled in for this Conclave
.conclave/JUDGE.md         how the work is scored (you write it first); AUDIT.md: where the time goes (second)
.conclave/COORD.md         shared board: Pope's decisions, Claims, Results, Handoffs, Requests, Pings
.conclave/lanes/<n>.md     each Cardinal's lane
.conclave/worktrees/<n>/   each Cardinal's checkout (branch conclave/<n>), with STATE-<n>.md, NOTES-<n>.md
.conclave/spend.jsonl      what each finished session cost (summed by `conclave status`)
.conclave/env              optional: the team's keys (KEY=value, chmod 600), read by every command and loop
.conclave/WATCH.md         the latest `conclave watch` report
.conclave/{gates,slots,peers,jobs,ledger}.json   rules and results, slot owners, peers and owed results, jobs, provider spend
.conclave/{operator,approvals}.json   the operator's notes, schedules, handovers; approvals with scope, budget, expiry
.conclave/OPERATOR.md      the operator's state file (generated); HANDOFF.md, the last handoff (generated)
.conclave/devils/          one file per Devils round
.conclave/logs/            loop and session logs
```

## Gotchas

- A win on the dev machine can lose on the real target: confirm on the real hardware/data.
- Cloud sandboxes may be deleted when stopped: `conclave end` first; it warns about unpushed work.
- Devils briefs must use numbers from files, never from memory.
