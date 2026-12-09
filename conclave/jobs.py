"""Jobs on compute outside the team's own box, through executors the project defines itself.

    [executors.jarvis]
    reach  = "operator"                      # "lane" (default): a Cardinal runs the commands; "operator": it cannot
    submit = "sbatch --parsable {script} {args}"   # must print the job's id as its last line of output
    status = "squeue -h -j {id} -o %T"
    logs   = "tail -n 200 slurm-{id}.out"
    fetch  = "rsync -a jarvis:runs/{id}/ {dest}/"
    note   = "behind the VPN; images must be Apptainer"

Conclave knows no provider: an executor is four shell commands with placeholders. `conclave run --on <name>
<script>` records the job in .conclave/jobs.json. On a `lane` executor it runs `submit` at once. On an
`operator` executor (a cluster behind a VPN, someone else's account) it becomes a request: the Pope is
pinged, the operator runs it by hand and reports back with `conclave job <id> --submitted/--done/--failed`,
and the lane sleeps on `conclave wait --job <id>` meanwhile.
"""

from __future__ import annotations

import shlex
import subprocess
from pathlib import Path

from conclave import registry
from conclave.config import Config, ConfigError, Executor
from conclave.workspace import git, utcnow

OPEN = ("requested", "submitted", "running")
STATES = (*OPEN, "done", "failed", "cancelled")


def executor(cfg: Config, name: str) -> Executor:
    if name not in cfg.executors:
        raise ConfigError(f"no executor {name!r} (have: {', '.join(cfg.executors) or 'none; add [executors.<name>] to conclave.toml'})")
    return cfg.executors[name]


def _fill(template: str, **kw: str) -> str:
    out = template
    for k, v in kw.items():
        out = out.replace("{" + k + "}", v if k == "args" else shlex.quote(v))
    return out


def _sh(cmd: str, cwd: Path | None = None, timeout: int = 600) -> tuple[int, str]:
    r = subprocess.run(cmd, shell=True, cwd=cwd, capture_output=True, text=True, timeout=timeout)
    return r.returncode, (r.stdout + r.stderr).strip()


def all_(cfg: Config) -> list[dict]:
    return registry.read(cfg, "jobs").get("jobs", [])


def get(cfg: Config, id_: int) -> dict:
    j = next((j for j in all_(cfg) if j["id"] == id_), None)
    if not j:
        raise ConfigError(f"no job #{id_} (see `conclave jobs`)")
    return j


def _update(cfg: Config, id_: int, **kw) -> dict:
    def fn(d: dict) -> dict:
        j = next((j for j in d.get("jobs", []) if j["id"] == id_), None)
        if not j:
            raise ConfigError(f"no job #{id_} (see `conclave jobs`)")
        j.update(updated=utcnow(), **{k: v for k, v in kw.items() if v is not None})
        return j
    return registry.change(cfg, "jobs", fn)


def run(cfg: Config, on: str, script: str, args: list[str], by: str, note: str = "") -> dict:
    ex = executor(cfg, on)
    path = Path(script).expanduser().resolve()
    if not path.exists():
        raise ConfigError(f"{script}: no such file")
    here = path.parent
    top = git(here, "rev-parse", "--show-toplevel", check=False)

    def fn(d: dict) -> dict:
        box = d.setdefault("jobs", [])
        j = {"id": max([x["id"] for x in box], default=0) + 1, "on": on, "reach": ex.reach, "script": str(path),
             "repo_path": str(path.relative_to(top)) if top and path.is_relative_to(top) else None,
             "branch": git(here, "branch", "--show-current", check=False) or None,
             "commit": git(here, "rev-parse", "--short", "HEAD", check=False) or None,
             "dirty": bool(git(here, "status", "--porcelain", "--", str(path), check=False)),
             "args": args, "by": by, "at": utcnow(), "updated": utcnow(), "note": " ".join(note.split()),
             "state": "requested", "ext_id": None, "results": None, "detail": ""}
        box.append(j)
        return j
    j = registry.change(cfg, "jobs", fn)
    if ex.reach == "lane":
        if not ex.submit:
            raise ConfigError(f"executor {on!r} has no `submit` command")
        code, out = _sh(_fill(ex.submit, script=str(path), args=shlex.join(args), job=str(j["id"])), cwd=here)
        if code != 0:
            return _update(cfg, j["id"], state="failed", detail=f"submit failed (exit {code}): {out[-400:]}")
        j = _update(cfg, j["id"], state="submitted", ext_id=(out.splitlines() or [""])[-1].strip()[:200],
                    detail=out[-400:])
    return j


def report(cfg: Config, id_: int, state: str, ext_id: str | None = None, results: str | None = None,
           detail: str | None = None) -> dict:
    get(cfg, id_)
    return _update(cfg, id_, state=state, ext_id=ext_id, results=results,
                   detail=" ".join(detail.split()) if detail else None)


def ask(cfg: Config, id_: int, what: str, dest: str | None = None) -> tuple[int, str]:
    """Runs the executor's status / logs / fetch command for a job. Returns (exit code, output)."""
    j = get(cfg, id_)
    ex = executor(cfg, j["on"])
    template = getattr(ex, what)
    if not template:
        raise ConfigError(f"executor {j['on']!r} has no `{what}` command")
    if not j["ext_id"] and "{id}" in template:
        raise ConfigError(f"job #{id_} has no id on {j['on']} yet (state: {j['state']})")
    if what == "fetch":
        dest = str(Path(dest or cfg.root / "results" / f"job-{id_}").expanduser().resolve())
        Path(dest).mkdir(parents=True, exist_ok=True)
    code, out = _sh(_fill(template, id=j["ext_id"] or "", job=str(id_), dest=dest or "", script=j["script"],
                          args=shlex.join(j["args"])), cwd=cfg.root)
    if what == "fetch" and code == 0:
        _update(cfg, id_, results=dest)
        out = f"{out}\nfetched to {dest}".strip()
    return code, out


def describe(j: dict) -> str:
    where = f"{j['repo_path']}@{j['commit']}" if j.get("repo_path") and j.get("commit") else j["script"]
    s = f"#{j['id']} on {j['on']}: {j['state']}"
    if j["ext_id"]:
        s += f" (id {j['ext_id']})"
    s += f", {where}" + (" (uncommitted changes)" if j.get("dirty") else "") + f", by {j['by']} {j['at']}"
    if j["results"]:
        s += f", results: {j['results']}"
    return s
