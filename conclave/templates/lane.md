# Lane: {{cardinal}}

Your branch: `{{branch}}` (a worktree of the main repo; your working directory).

## What this lane is for

{{lane}}

## Your paths

{{paths}}

## Plan (the Dean keeps this current)

1. Read {{workdir}}/JUDGE.md and AUDIT.md. Write the measurement first: a script that prints the number
   this lane is judged on, with a fixed seed and enough repeats to see noise. Record the baseline in
   STATE-{{cardinal}}.md.
2. Rank ideas by (share of measured time it removes) / (cost to test), and say which line of AUDIT.md
   the share comes from. Keep at least one idea on the list that replaces the slow path instead of
   tuning it. Test the top one cheaply.
3. Build only what passes. A change that fails only for some sizes or modes is kept behind that
   condition, not dropped. Hand reusable pieces to other lanes under "Handoffs".

## Notes from the Dean

(The Dean adds lane-specific direction here as the Conclave goes.)
