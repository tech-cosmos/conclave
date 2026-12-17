# AUDIT: where the time goes in "{{name}}"

(The Dean fills this in before lanes are split. Delete this line when it is done.)

Lanes are cut from this page: one lane per large share, not one per module name. Every lane ranks its ideas
by the share of measured time they remove, and names the line of this page that share comes from.

## 1. Where the time goes

The baseline broken into parts, with a share for each (for a GPU step: per module, and host time against GPU
time; for a CPU job: wall time against CPU-seconds). How it was measured, and when.

## 2. The floor

The best the number could be if the largest parts were done well (for example bytes divided by a plausible
native throughput). One number, with how it was reached. `done_when` is set from this and from item 4.

## 3. Paths that already exist

Faster code already in the repo or its dependencies that the baseline does not use.

## 4. What others have published

Public forks, posts, papers, leaderboards, with their numbers and the date read.
