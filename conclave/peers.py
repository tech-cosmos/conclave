"""Peers: people who work with the team from outside Conclave (a teammate with their own agent).

.conclave/peers.json holds:
  peers   name -> {github, issues, login, post, status, until, quiet_until, note, last_heard, since, seen}
  outbox  messages for a peer that wait for a person's approval before they are posted on GitHub
  owes    results someone owes by a time, each with what happens if it does not come

GitHub is reached through the `gh` CLI the operator is already logged in to; Conclave holds no token.
Reading a peer's issue comments onto the board is automatic (`conclave peer sync`, and every `conclave
watch` cycle). Posting to GitHub never is: a message for a peer waits in the outbox until someone runs
`conclave peer send <id>`.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import time
from datetime import datetime, timezone

from conclave import messages, notify, registry, waits
from conclave.config import NAME_RE, Config, ConfigError
from conclave.workspace import board_post, utcnow

STATUSES = ("active", "limited", "offline")
RESERVED = ("pope", "dean", "operator", "conclave", "watch", "all", "us")


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def all_(cfg: Config) -> dict:
    return registry.read(cfg, "peers")


def names(cfg: Config) -> list[str]:
    return list(all_(cfg).get("peers", {}))


def _peer(d: dict, name: str) -> dict:
    p = d.get("peers", {}).get(name)
    if not p:
        raise ConfigError(f"no peer {name!r} (have: {', '.join(d.get('peers', {})) or 'none'}; add one with "
                          "`conclave peer add <name>`)")
    return p


def add(cfg: Config, name: str, github: str | None, issues: list[int], login: str | None, post: bool,
        note: str | None) -> dict:
    if not NAME_RE.match(name) or name in RESERVED or name in [c.name for c in cfg.cardinals]:
        raise ConfigError(f"peer name {name!r}: lowercase letters, digits and dashes, and not a Cardinal's or a role's name")
    if github and github.count("/") != 1:
        raise ConfigError(f"--github {github!r}: give it as owner/repo")

    def fn(d: dict) -> dict:
        if name in d.setdefault("peers", {}):
            raise ConfigError(f"peer {name!r} exists; change it with `conclave peer set {name} ...`")
        d["peers"][name] = {"github": github, "issues": issues, "login": login, "post": post, "status": "active",
                            "until": None, "quiet_until": None, "note": note, "last_heard": None,
                            "since": _iso(time.time()), "seen": [], "added": utcnow()}
        return d["peers"][name]
    return registry.change(cfg, "peers", fn)


def update(cfg: Config, name: str, **kw) -> dict:
    def fn(d: dict) -> dict:
        p = _peer(d, name)
        for k, v in kw.items():
            if v is not None:
                p[k] = v
        if kw.get("status") in ("active",) and "until" not in {k for k, v in kw.items() if v is not None}:
            p["until"] = None
        return p
    return registry.change(cfg, "peers", fn)


def remove(cfg: Config, name: str) -> None:
    def fn(d: dict) -> None:
        _peer(d, name)
        del d["peers"][name]
    registry.change(cfg, "peers", fn)


def presence(p: dict) -> str:
    """One phrase: "limited until 2026-12-09T22:00Z (usage limit)", "active", "offline"."""
    now = time.time()
    s = p["status"]
    if p.get("until"):
        s += f" until {waits.stamp(p['until'])}" + (" (that time has passed: check on them)" if p["until"] < now else "")
    if p.get("quiet_until") and p["quiet_until"] > now:
        s += f"; do not contact until {waits.stamp(p['quiet_until'])}"
    if p.get("note"):
        s += f" ({p['note']})"
    return s


# ---------------------------------------------------------------- GitHub, through the gh CLI

def gh(*args: str, stdin: str | None = None) -> str:
    if not shutil.which("gh"):
        raise ConfigError("the GitHub bridge needs the `gh` CLI, installed and logged in (`gh auth login`) on this machine")
    r = subprocess.run(["gh", *args], capture_output=True, text=True, input=stdin, timeout=60)
    if r.returncode != 0:
        raise ConfigError(f"gh {' '.join(args[:3])}...: {' '.join((r.stderr or r.stdout).split())[:300]}")
    return r.stdout


def sync(cfg: Config, only: str | None = None) -> list[tuple[str, int, str]]:
    """Copies each peer's new issue comments onto the board (section Peers), under the peer's name.
    Returns (peer, issue, first words) for what it added."""
    added = []
    for name, p in all_(cfg).get("peers", {}).items():
        if (only and name != only) or not p.get("github") or not p.get("issues"):
            continue
        started = _iso(time.time() - 60)  # a minute of overlap; `seen` drops the repeats
        fresh = []
        for n in p["issues"]:
            out = gh("api", f"repos/{p['github']}/issues/{n}/comments?per_page=100&since={p['since']}")
            for c in json.loads(out or "[]"):
                who = (c.get("user") or {}).get("login", "")
                if c["id"] in p["seen"] or (p.get("login") and who != p["login"]):
                    continue
                fresh.append((n, c, who))
        fresh.sort(key=lambda x: x[1].get("created_at", ""))
        for n, c, who in fresh:
            by = "" if p.get("login") else f" by @{who}"
            board_post(cfg, "Peers", name, f"[{p['github']}#{n}{by}, written {c.get('created_at', '?')}] {c.get('body') or ''}")
            added.append((name, n, " ".join((c.get("body") or "").split())[:80]))

        def fn(d: dict, name=name, fresh=fresh, started=started) -> None:
            q = _peer(d, name)
            q["seen"] = (q["seen"] + [c["id"] for _, c, _ in fresh])[-2000:]
            q["since"] = started
            if fresh:
                q["last_heard"] = fresh[-1][1].get("created_at") or utcnow()
        registry.change(cfg, "peers", fn)
    return added


def queue(cfg: Config, to: str, sender: str, text: str, issue: int | None) -> dict | None:
    """A message for a peer. With a GitHub bridge that may post, it waits in the outbox for approval;
    returns the outbox entry, or None when there is no bridge (someone relays it by hand)."""
    def fn(d: dict) -> dict | None:
        p = _peer(d, to)
        if not (p.get("github") and p.get("issues") and p.get("post")):
            return None
        if issue and issue not in p["issues"]:
            raise ConfigError(f"issue #{issue} is not one of {to}'s ({', '.join(map(str, p['issues']))})")
        box = d.setdefault("outbox", [])
        e = {"id": max([o["id"] for o in box], default=0) + 1, "to": to, "from": sender, "text": text.strip(),
             "issue": issue or p["issues"][0], "repo": p["github"], "at": utcnow(), "state": "pending", "url": None}
        box.append(e)
        return e
    return registry.change(cfg, "peers", fn)


def outbox(cfg: Config, pending_only: bool = True) -> list[dict]:
    return [o for o in all_(cfg).get("outbox", []) if o["state"] == "pending" or not pending_only]


def send(cfg: Config, id_: int, by: str, force: bool = False) -> dict:
    """Posts one approved outbox message as an issue comment. This is the only code path that writes to GitHub."""
    d = all_(cfg)
    e = next((o for o in d.get("outbox", []) if o["id"] == id_), None)
    if not e or e["state"] != "pending":
        raise ConfigError(f"no pending outbox message #{id_} (see `conclave peer outbox`)")
    p = d.get("peers", {}).get(e["to"], {})
    if p.get("quiet_until") and p["quiet_until"] > time.time() and not force:
        raise ConfigError(f"{e['to']} is not to be contacted until {waits.stamp(p['quiet_until'])}. "
                          "It stays in the outbox; --force sends it anyway.")
    url = gh("issue", "comment", str(e["issue"]), "--repo", e["repo"], "--body-file", "-",
             stdin=f"{e['text']}\n\n_From {e['from']}, sent through Conclave by {by}._\n").strip()

    def fn(d: dict) -> dict:
        o = next(o for o in d["outbox"] if o["id"] == id_)
        o.update(state="sent", url=url, sent_by=by, sent_at=utcnow())
        return o
    return registry.change(cfg, "peers", fn)


def drop(cfg: Config, id_: int) -> None:
    def fn(d: dict) -> None:
        o = next((o for o in d.get("outbox", []) if o["id"] == id_ and o["state"] == "pending"), None)
        if not o:
            raise ConfigError(f"no pending outbox message #{id_}")
        o["state"] = "dropped"
    registry.change(cfg, "peers", fn)


# ---------------------------------------------------------------- owed results

def owe(cfg: Config, who: str, what: str, by_ts: float, by: str, else_text: str | None, else_tell: str | None,
        else_run: str | None) -> dict:
    if else_run and not cfg.pope.else_run:
        raise ConfigError("--else-run starts a command with nobody watching. The Pope allows that with "
                          "`else_run = true` under [pope] in conclave.toml; until then use --else (a board line and a ping).")
    if by_ts <= time.time():
        raise ConfigError("--by is in the past")

    def fn(d: dict) -> dict:
        box = d.setdefault("owes", [])
        e = {"id": max([o["id"] for o in box], default=0) + 1, "who": who, "what": " ".join(what.split()),
             "by_ts": by_ts, "by": waits.stamp(by_ts), "else_text": else_text, "else_tell": else_tell,
             "else_run": else_run, "state": "open", "fired_at": None, "at": utcnow(), "set_by": by, "note": ""}
        box.append(e)
        return e
    return registry.change(cfg, "peers", fn)


def owes(cfg: Config, open_only: bool = True) -> list[dict]:
    out = [o for o in all_(cfg).get("owes", []) if o["state"] == "open" or not open_only]
    for o in out:
        late = o["state"] == "open" and time.time() > o["by_ts"]
        o["overdue_s"] = max(1, round(time.time() - o["by_ts"])) if late else 0
    return out


def settle(cfg: Config, id_: int, state: str, note: str = "") -> dict:
    def fn(d: dict) -> dict:
        o = next((o for o in d.get("owes", []) if o["id"] == id_), None)
        if not o:
            raise ConfigError(f"nothing owed under #{id_} (see `conclave owe`)")
        o.update(state=state, note=" ".join(note.split()), settled_at=utcnow())
        return o
    return registry.change(cfg, "peers", fn)


def fire_due(cfg: Config) -> list[dict]:
    """Acts on every owed result whose time has passed, once each: a board line and a ping to the Pope, then
    the fallback (a message to a lane, and a command if the Pope allowed those). Safe to call from every
    loop and from `watch`: the claim is made under the lock, so only one caller acts."""
    def claim(d: dict) -> list[dict]:
        due = [o for o in d.get("owes", []) if o["state"] == "open" and not o["fired_at"] and time.time() > o["by_ts"]]
        for o in due:
            o["fired_at"] = utcnow()
        return [dict(o) for o in due]
    if not any(o["state"] == "open" and not o["fired_at"] and time.time() > o["by_ts"] for o in all_(cfg).get("owes", [])):
        return []
    fired = registry.change(cfg, "peers", claim)
    for o in fired:
        text = (f"overdue (owed #{o['id']}): {o['who']} owes \"{o['what']}\", due {o['by']}. "
                + (f"Fallback: {o['else_text']}" if o["else_text"] else "No fallback was set.")
                + f" When it arrives: conclave owe done {o['id']}.")
        board_post(cfg, "Requests", "conclave", text)
        notify.ping(cfg, text, "conclave", log=False)
        if o["else_tell"]:
            messages.add(cfg, "tell", "conclave", o["else_tell"],
                         f"{o['who']} did not deliver \"{o['what']}\" by {o['by']}. {o['else_text'] or 'Take it over.'}")
        if o["else_run"] and cfg.pope.else_run:
            log = cfg.workdir / "logs" / f"owe-{o['id']}.log"
            subprocess.Popen(o["else_run"], shell=True, cwd=cfg.root, stdin=subprocess.DEVNULL,
                             stdout=open(log, "ab"), stderr=subprocess.STDOUT, start_new_session=True)
            board_post(cfg, "Requests", "conclave", f"owed #{o['id']}: fallback command started, log {log}")
    return fired
