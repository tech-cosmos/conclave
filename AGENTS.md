# Working on Conclave itself

- Pure Python 3.11+, **standard library only** (no runtime dependencies). Keep it that way.
- Layout: `conclave/cli.py` (commands), `config.py` (conclave.toml), `runners.py` (role → CLI argv),
  `providers.py` (HTTP to model APIs), `loop.py` (a Cardinal's session loop, its environment, shared locks),
  `workspace.py` (files, worktrees, the COORD.md board and its archive), `waits.py` (`conclave wait` conditions),
  `messages.py` (`tell` / `ask` / `answer`), `scan.py` (secrets in session logs), `spend.py` (session costs, caps,
  the provider ledger), `registry.py` (JSON stores under the board lock), `gates.py` (gates, slots), `peers.py`
  (outside teammates, the GitHub bridge through `gh`, owed results), `jobs.py` (executors), `devils.py`, `notify.py`,
  `templates/` (CONCLAVE.md, DEAN.md, COORD.md, lane.md).
- The CLI is the only source of a board line's time and author (`workspace.board_post`, `cli.whoami`). Identity
  comes from a loop's session (`CONCLAVE_NAME` with `CONCLAVE_SESSION`), never from an env file.
- Nothing leaves the machine without a person's say-so: `peers.send` is the only code that writes to GitHub, and it
  is reached only from `conclave peer send <id>`. Conclave knows no compute provider: an executor is shell commands
  from `conclave.toml`. Spend caps are opt-in.
- `.conclave/CONCLAVE.md` and `DEAN.md` are written once per Conclave, so a new instruction that running teams
  need must also go into `loop.SESSION_PROMPT`.
- Skills live in `skills/`; the Claude Code plugin manifests in `.claude-plugin/`. Check with `claude plugin validate .`.
- Tests: `python -m unittest discover tests`. New runners need a test in `test_runner_commands`.
- Adding a runner: one branch in `runners.build()`, the binary in `BINARIES`, a line in `AGENT_RUNNERS`, docs in
  `skills/conclave-setup/SKILL.md`.
