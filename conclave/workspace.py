"""The shared files of a Conclave and each Cardinal's git worktree.

.conclave/
  CONCLAVE.md          rules every Cardinal reads first (generated from conclave.toml, then yours to edit)
  DEAN.md              the Dean's playbook
  JUDGE.md, AUDIT.md   how the work is scored, and where the time goes; the Dean writes both before lanes split
  COORD.md             the shared board: Pope's decisions, claims, results, handoffs, requests
  board-archive/       older board lines, one file per day; board-notes/ holds posts too long for one line
  messages.json        direct messages (`tell`) and questions for the Pope (`ask` / `answer`)
  spend.jsonl          what each finished session cost, one line each (see spend.py)
  gates.json, slots.json, peers.json, jobs.json, ledger.json
                       pinned rules and their results; who holds which slot; outside teammates, their outbox and
                       owed results; jobs on outside compute; money spent with providers
  operator.json, approvals.json, OPERATOR.md, HANDOFF.md
                       the operator's notes, schedules and handovers; approvals with scope, budget and expiry; the
                       operator's state file and the last handoff, both generated (see seat.py)
  lanes/<name>.md      one brief per Cardinal (lanes/archive/ keeps replaced ones)
  worktrees/<name>/    each Cardinal's checkout, on branch conclave/<name>
  devils/              one file per Devils round
  logs/                session logs
  run/                 pid files, loop state, waits, lock queues
  STOP, STOP-<name>    stop flags (a running session finishes its cycle, then the loop exits); one set by a
                       reached budget holds the reason
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import subprocess
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from importlib import resources
from pathlib import Path

from conclave.config import Config, Member

LANE_PLACEHOLDER = "(The Dean writes this lane.)"
BRIEF_PLACEHOLDER = "(The Dean fills this in before lanes are split. Delete this line when it is done.)"
BRIEFS = ("JUDGE.md", "AUDIT.md")  # written by the Dean before the lanes are split; see unfilled()
BOARD_SECTIONS = ["Pope's decisions", "Operator", "Claims", "Results", "Handoffs", "Requests", "Peers", "Pings"]


def utcnow() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%MZ")


def local_time(at: str, tz: str) -> str:
    """A board stamp ('2026-12-11T17:35Z', seconds optional) in the human's timezone, e.g. '2026-12-11 12:35 EST'.
    With no tz, or one this machine does not know, the stamp is returned as it is."""
    if not tz or not at:
        return at
    try:
        from zoneinfo import ZoneInfo
        t = datetime.fromisoformat(at.replace("Z", "+00:00")).astimezone(ZoneInfo(tz))
    except (ValueError, KeyError, ImportError, OSError):
        return at
    return t.strftime("%Y-%m-%d %H:%M %Z")


def template(name: str) -> str:
    return resources.files("conclave.templates").joinpath(name).read_text()


def render(tpl: str, **kw: str) -> str:
    text = template(tpl)
    for k, v in kw.items():
        text = text.replace("{{" + k + "}}", v)
    return text


def git(cwd: Path, *args: str, check: bool = True, timeout: float | None = None) -> str:
    """Runs git. With a timeout (the loop's network calls), it never prompts and gives up instead of hanging."""
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"} if timeout else None
    try:
        r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, timeout=timeout, env=env,
                           stdin=subprocess.DEVNULL if timeout else None)
    except subprocess.TimeoutExpired:
        if check:
            raise RuntimeError(f"git {' '.join(args)}: timed out after {timeout:g}s") from None
        return ""
    if check and r.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)}: {r.stderr.strip()}")
    return r.stdout.strip()


def is_git_repo(path: Path) -> bool:
    return subprocess.run(["git", "rev-parse", "--git-dir"], cwd=path, capture_output=True).returncode == 0


def has_remote(path: Path) -> bool:
    return bool(git(path, "remote", check=False))


def branch(m: Member) -> str:
    return f"conclave/{m.name}"


def worktree(cfg: Config, m: Member) -> Path:
    return cfg.workdir / "worktrees" / m.name


def lane_file(cfg: Config, m: Member) -> Path:
    return cfg.workdir / "lanes" / f"{m.name}.md"


def bullet(items: list[str], empty: str = "- (none yet: the Pope adds them here)") -> str:
    return "\n".join(f"- {i}" for i in items) if items else empty


def unfilled(cfg: Config) -> list[str]:
    """The briefs (JUDGE.md, AUDIT.md) that are missing or still say the Dean has not filled them in."""
    out = []
    for name in BRIEFS:
        p = cfg.workdir / name
        try:
            if BRIEF_PLACEHOLDER not in p.read_text():
                continue
        except OSError:
            pass
        out.append(name)
    return out


def cardinal_table(cfg: Config) -> str:
    rows = ["| Cardinal | Runs on | Lane |", "|---|---|---|"]
    for c in cfg.cardinals:
        on = c.runner + (f" / {c.model}" if c.model else "") + (f" via {c.provider}" if c.provider else "")
        rows.append(f"| {c.name} | {on} | {c.lane.splitlines()[0] if c.lane else '(see lane file)'} |")
    return "\n".join(rows)


def limits_text(cfg: Config) -> str:
    lm, rows = cfg.limits, []
    if lm.max_command_min:
        rows.append(f"- Any single command on this box is cut off after {lm.max_command_min} minutes: split longer "
                    "jobs, or detach them and wait. `conclave lock` stops a job at that limit by default.")
    if lm.idle_timeout_min:
        rows.append(f"- An idle sandbox is deleted after {lm.idle_timeout_min} minutes: copy results off it before "
                    "you stop using it.")
    if lm.notes:
        rows.append(f"- {lm.notes}")
    return "\n".join(rows)


def scaffold(cfg: Config, overwrite: bool = False) -> list[Path]:
    """Writes the shared files that don't exist yet. Returns what it wrote."""
    w = cfg.workdir
    for sub in ["lanes", "worktrees", "devils", "logs", "run"]:
        (w / sub).mkdir(parents=True, exist_ok=True)
    common = dict(
        name=cfg.name, goal=cfg.goal or "(set goal in conclave.toml)", done_when=cfg.done_when or "(not set)",
        budget=cfg.budget or "(not set)", rules=bullet([r.text() for r in cfg.rules]),
        house_rules=bullet([r.text() for r in cfg.house_rules], "- (none)"), approve=bullet(cfg.pope.approve),
        merge=bullet(cfg.pope.ask_before_merging, "- (none set: the Dean merges verified wins on its own)"),
        cardinals=cardinal_table(cfg), root=str(cfg.root), workdir=str(w), base_branch=cfg.base_branch,
        locks=", ".join(cfg.compute.locks) or "(none)", date=utcnow(), max_line=str(cfg.board.max_line or 2000),
        limits=limits_text(cfg),
    )
    wrote = []

    def put(path: Path, text: str) -> None:
        if overwrite or not path.exists():
            path.write_text(text)
            wrote.append(path)

    put(w / "CONCLAVE.md", render("CONCLAVE.md", **common))
    put(w / "DEAN.md", render("DEAN.md", **common))
    put(w / "COORD.md", render("COORD.md", **common))
    for name in BRIEFS:
        put(w / name, render(name, **common))
    for c in cfg.cardinals:
        lf = lane_file(cfg, c)
        if c.lane and lf.exists() and LANE_PLACEHOLDER in lf.read_text():
            lf.unlink()  # lane was written into conclave.toml after init: refresh the untouched placeholder
        put(lf, render(
            "lane.md", **common, cardinal=c.name, lane=c.lane or LANE_PLACEHOLDER,
            paths=bullet(c.paths) if c.paths else "- anywhere in the repo, but stay out of other lanes' paths",
            branch=branch(c),
        ))
    gi = w / ".gitignore"
    put(gi, "*\n")
    return wrote


def ensure_worktree(cfg: Config, m: Member) -> Path:
    wt = worktree(cfg, m)
    if (wt / ".git").exists():
        return wt
    br = branch(m)
    exists = subprocess.run(["git", "rev-parse", "--verify", "--quiet", br], cwd=cfg.root,
                            capture_output=True).returncode == 0
    if exists:
        git(cfg.root, "worktree", "add", str(wt), br)
    else:
        git(cfg.root, "worktree", "add", "-b", br, str(wt), cfg.base_branch)
    return wt


def unpushed(cfg: Config, m: Member) -> str | None:
    """None if pushed (or there is no remote); otherwise a short description."""
    wt = worktree(cfg, m)
    if not wt.exists() or not has_remote(cfg.root):
        return None
    dirty = git(wt, "status", "--porcelain", check=False)
    upstream = git(wt, "rev-parse", "--abbrev-ref", "@{u}", check=False)
    ahead = git(wt, "rev-list", "--count", "@{u}..HEAD", check=False) if upstream else "all"
    problems = []
    if dirty:
        problems.append(f"{len(dirty.splitlines())} uncommitted file(s)")
    if not upstream:
        problems.append("branch never pushed")
    elif ahead not in ("", "0"):
        problems.append(f"{ahead} commit(s) not pushed")
    return ", ".join(problems) or None


# ---------- the shared board (COORD.md) ----------

STAMP = r"\d{4}-\d\d-\d\dT\d\d:\d\d(?::\d\d)?Z"
LINE_RE = re.compile(rf"^- ({STAMP}) ([^\s:]+): ?(.*)$")  # what the CLI writes: - <time> <who>: <text>
HAND_RE = re.compile(rf"^- ([^\s:]+) ({STAMP}): ?(.*)$")  # what agents write by hand: - <who> <time>: <text>
NO_ROTATE = {"Pope's decisions", "Claims"}  # read in full / deleted by their owners
ALIASES = {"decisions": "Pope's decisions", "pope": "Pope's decisions", "popes": "Pope's decisions"}


def section_name(s: str) -> str | None:
    """Accepts the exact name, any case, a prefix (`req`), or an alias (`decisions`)."""
    k = s.strip().lower().replace("’", "'")
    for sec in BOARD_SECTIONS:
        if k == sec.lower():
            return sec
    if k in ALIASES:
        return ALIASES[k]
    hits = [sec for sec in BOARD_SECTIONS if sec.lower().startswith(k)] if k else []
    return hits[0] if len(hits) == 1 else None


def board_path(cfg: Config) -> Path:
    return cfg.workdir / "COORD.md"


@contextmanager
def board_lock(cfg: Config):
    cfg.workdir.mkdir(parents=True, exist_ok=True)
    with open(cfg.workdir / ".coord.lock", "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


# A time typed by hand at the start of a post ("Pope 17:35Z: ...", "2026-12-04T10:03Z -", "(09:41 UTC)"): the
# board stamps every post itself, and a hand-typed clock is often wrong, so it is dropped.
LEAD_TIME_RE = re.compile(
    r"^\(?\s*(?:[A-Za-z][\w'-]{0,30}\s+)?(?:s\d+\s+)?"
    r"(?:\d{4}-\d\d-\d\d[T ])?\d\d?:\d\d(?::\d\d)?(?:\s*Z|\s*UTC|(?<=\d)(?=\s*[:\-–—)]))"
    r"\s*\)?\s*[:,\-–—]*\s*", re.I)


def strip_lead_time(text: str) -> tuple[str, str]:
    """(text without a leading hand-typed time, what was dropped). Times later in the text are left alone."""
    m = LEAD_TIME_RE.match(text)
    if not m or not text[m.end():].strip():
        return text, ""
    return text[m.end():], text[:m.end()].strip()


def board_post(cfg: Config, section: str, sender: str, text: str) -> str:
    """Stamps and appends one post. The CLI is the only source of time and author. Returns the line."""
    text, _ = strip_lead_time(" ".join(text.split()))
    cap = cfg.board.max_line
    if cap and len(text) > cap:
        notes = cfg.workdir / "board-notes"
        notes.mkdir(parents=True, exist_ok=True)
        full = notes / f"{time.strftime('%Y%m%dT%H%M%S', time.gmtime())}-{sender}-{os.getpid()}.md"
        full.write_text(text + "\n")
        text = f"{text[:cap].rstrip()} … (cut; full text: {full})"
    line = f"{datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')} {sender}: {text}"  # seconds: real order
    board_append(cfg, section, line)
    return line


def board_append(cfg: Config, section: str, line: str) -> None:
    """Appends one line under '## <section>' (creating the section if missing). Safe across processes."""
    with board_lock(cfg):
        _board_append(cfg, section, line)


def _board_append(cfg: Config, section: str, line: str) -> None:
    p = board_path(cfg)
    text = p.read_text() if p.exists() else ""
    if not text.strip():
        text = render("COORD.md", name=cfg.name, date=utcnow(), goal=cfg.goal, done_when=cfg.done_when,
                      budget=cfg.budget)
    lines = text.splitlines()
    header = f"## {section}"
    try:
        i = lines.index(header)
    except ValueError:
        lines += ["", header, ""]
        i = len(lines) - 2
    j = i + 1
    while j < len(lines) and not lines[j].startswith("## "):
        j += 1
    while j > i + 1 and not lines[j - 1].strip():
        j -= 1
    lines.insert(j, f"- {line}")
    keep = cfg.board.keep
    if keep and section not in NO_ROTATE:
        mine = [k for k in range(i + 1, j + 1) if lines[k].startswith("- ")]
        if len(mine) > keep + max(10, keep // 4):  # rotate in batches, not on every post
            old = mine[:len(mine) - keep]
            _archive(cfg, section, [lines[k] for k in old])
            gone = set(old)
            lines = [ln for k, ln in enumerate(lines) if k not in gone]
    tmp = p.with_suffix(".tmp")
    tmp.write_text("\n".join(lines) + "\n")
    os.replace(tmp, p)  # atomic: readers never see a half-written board


def _archive(cfg: Config, section: str, raws: list[str]) -> None:
    """Moves old lines to board-archive/<day>.md as '- [Section] <rest>'."""
    d = cfg.workdir / "board-archive"
    d.mkdir(parents=True, exist_ok=True)
    by_day: dict[str, list[str]] = {}
    for raw in raws:
        m = re.search(STAMP, raw[:80])
        by_day.setdefault(m.group(0)[:10] if m else utcnow()[:10], []).append(f"- [{section}] {raw[2:]}")
    for day, rows in by_day.items():
        with open(d / f"{day}.md", "a") as f:
            f.write("\n".join(rows) + "\n")


def board_section(cfg: Config, section: str) -> list[str]:
    p = board_path(cfg)
    if not p.exists():
        return []
    out, inside = [], False
    for ln in p.read_text().splitlines():
        if ln.startswith("## "):
            inside = ln[3:].strip() == section
            continue
        if inside and ln.strip():
            out.append(ln)
    return out


def _entry(section: str, raw: str, archived: bool = False) -> dict:
    at = who = ""
    text = raw[2:]
    m = LINE_RE.match(raw)
    if m:
        at, who, text = m.groups()
    elif m := HAND_RE.match(raw):
        who, at, text = m.groups()
    return {"section": section, "at": at, "from": who, "text": text, "raw": raw, "archived": archived,
            "id": hashlib.sha1(f"{section}\0{raw}".encode()).hexdigest()[:12]}


def board_entries(cfg: Config, archive: bool = False) -> list[dict]:
    """Every post as {section, at, from, text, raw, id}, oldest first across all sections."""
    out: list[dict] = []
    if archive:
        for f in sorted((cfg.workdir / "board-archive").glob("*.md")):
            for ln in f.read_text().splitlines():
                m = re.match(r"^- \[([^\]]+)\] (.*)$", ln)
                if m:
                    out.append(_entry(m.group(1), "- " + m.group(2), archived=True))
    p = board_path(cfg)
    section = ""
    for ln in (p.read_text().splitlines() if p.exists() else []):
        if ln.startswith("## "):
            section = ln[3:].strip()
        elif section and ln.startswith("- "):
            out.append(_entry(section, ln))
    last: dict[str, str] = {}
    for e in out:  # a line with no time of its own sorts right after the line above it in its section
        e["_k"] = (e["at"][:-1] + (":00" if len(e["at"]) == 17 else "")) or last.get(e["section"], "")
        last[e["section"]] = e["_k"]
    out.sort(key=lambda e: e.pop("_k"))  # stable: posts with the same time keep file order
    return out


def board_new(cfg: Config, reader: str, peek: bool = False) -> list[dict]:
    """What `reader` has not seen yet (`--since last`). Remembers by line, so same-minute posts are never missed."""
    cur = cfg.workdir / "run" / f"seen-{reader}.json"
    try:
        seen = json.loads(cur.read_text())
    except (OSError, ValueError):
        seen = {"at": 0, "ids": []}
    known = set(seen["ids"])
    arch = cfg.workdir / "board-archive"
    rotated = any(f.stat().st_mtime >= seen["at"] for f in arch.glob("*.md")) if arch.exists() else False
    entries = board_entries(cfg, archive=rotated)
    new = [e for e in entries if e["id"] not in known]
    if not peek:
        cur.parent.mkdir(parents=True, exist_ok=True)
        cur.write_text(json.dumps({"at": time.time(), "ids": [e["id"] for e in entries if not e["archived"]]}))
    return new
