"""Gates: acceptance rules pinned before the results are in. Slots: who holds which scarce place.

A gate's rule is stored with its time and author and is never edited: `--amend` adds a new version and the
old ones stay, so a rule that changed after the numbers came in is visible. A gate with a `check` expression
(`dev3 >= 0.80 and min_area >= 0`) is judged by Conclave from the numbers a lane posts; a gate with words
only is judged by a person or the Dean, and that verdict is recorded with their name.

A gate may carry a stage, the rung of the proof ladder it stands for (free: a local correctness check; cheap: the
smallest paid run; full: the judged measurement), so `status` shows which ideas are stuck between rungs. The stage
is a label, not part of the rule: it can be set or changed without an amendment.
"""

from __future__ import annotations

import ast
import operator

from conclave import registry
from conclave.config import Config, ConfigError
from conclave.workspace import utcnow

_BIN = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv}
_CMP = {ast.Lt: operator.lt, ast.LtE: operator.le, ast.Gt: operator.gt, ast.GtE: operator.ge,
        ast.Eq: operator.eq, ast.NotEq: operator.ne}
_FUNCS = {"min": min, "max": max, "abs": abs}
STAGES = ("free", "cheap", "full")


def evaluate(expr: str, values: dict[str, float]):
    """Evaluates a check: numbers, names from `values`, + - * /, comparisons, and/or/not, min/max/abs.
    Nothing else is allowed, so a rule can never run code."""
    def ev(n):
        if isinstance(n, ast.Expression):
            return ev(n.body)
        if isinstance(n, ast.Constant) and isinstance(n.value, (int, float)):
            return n.value
        if isinstance(n, ast.Name):
            if n.id not in values:
                raise ConfigError(f"the rule needs `{n.id}`, which the result does not give "
                                  f"(it has: {', '.join(values) or 'nothing'})")
            return values[n.id]
        if isinstance(n, ast.BoolOp):
            vals = [ev(v) for v in n.values]
            return all(vals) if isinstance(n.op, ast.And) else any(vals)
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, (ast.Not, ast.USub)):
            v = ev(n.operand)
            return (not v) if isinstance(n.op, ast.Not) else -v
        if isinstance(n, ast.BinOp) and type(n.op) in _BIN:
            return _BIN[type(n.op)](ev(n.left), ev(n.right))
        if isinstance(n, ast.Compare):
            left = ev(n.left)
            for op, right in zip(n.ops, n.comparators):
                if type(op) not in _CMP:
                    raise ConfigError("unsupported comparison in the rule")
                r = ev(right)
                if not _CMP[type(op)](left, r):
                    return False
                left = r
            return True
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in _FUNCS and not n.keywords:
            return _FUNCS[n.func.id](*[ev(a) for a in n.args])
        raise ConfigError(f"a check may use numbers, names, + - * /, comparisons, and/or/not, min/max/abs: {expr!r}")
    try:
        tree = ast.parse(expr, mode="eval")
    except SyntaxError as e:
        raise ConfigError(f"not a valid check: {expr!r} ({e.msg})") from e
    try:
        return ev(tree)
    except ZeroDivisionError as e:
        raise ConfigError(f"the check divides by zero for these numbers: {expr!r}") from e


def names_in(expr: str) -> list[str]:
    try:
        tree = ast.parse(expr, mode="eval")
    except SyntaxError as e:
        raise ConfigError(f"not a valid check: {expr!r} ({e.msg})") from e
    names = sorted({n.id for n in ast.walk(tree) if isinstance(n, ast.Name) and n.id not in _FUNCS})
    evaluate(expr, dict.fromkeys(names, 1.0))  # rejects anything a check may not contain
    return names


def _stage(stage: str | None) -> None:
    if stage is not None and stage not in STAGES:
        raise ConfigError(f"a gate's stage is one of {', '.join(STAGES)}, not {stage!r}")


def define(cfg: Config, name: str, rule: str, check: str | None, by: str, amend: bool = False,
           stage: str | None = None) -> dict:
    if check:
        names_in(check)
    _stage(stage)

    def fn(d: dict) -> dict:
        g = d.setdefault("gates", {}).setdefault(name, {"versions": [], "results": []})
        if g["versions"] and not amend:
            v = g["versions"][-1]
            raise ConfigError(f"gate {name!r} was pinned {v['at']} by {v['by']}: \"{v['rule']}\". A rule is never "
                              "edited; --amend records a new version next to it, for everyone to see.")
        g["versions"].append({"rule": " ".join(rule.split()), "check": check, "at": utcnow(), "by": by})
        if stage:
            g["stage"] = stage
        return g
    return registry.change(cfg, "gates", fn)


def set_stage(cfg: Config, name: str, stage: str) -> dict:
    """Moves a gate to another rung of the proof ladder. Only the label changes; the rule stays as pinned."""
    _stage(stage)

    def fn(d: dict) -> dict:
        g = d.get("gates", {}).get(name)
        if not g:
            raise ConfigError(f"no gate {name!r} (have: {', '.join(d.get('gates', {})) or 'none'})")
        g["stage"] = stage
        return g
    return registry.change(cfg, "gates", fn)


def post(cfg: Config, name: str, pairs: list[str], by: str) -> dict:
    """Records a result against the gate's current rule and judges it if the rule has a check."""
    values, words = {}, []
    for p in pairs:
        k, sep, v = p.partition("=")
        try:
            if not sep:
                raise ValueError
            values[k.strip()] = float(v)
        except ValueError:
            words.append(p)  # not name=number: kept as words, for a gate that a person judges

    def fn(d: dict) -> dict:
        g = d.get("gates", {}).get(name)
        if not g:
            raise ConfigError(f"no gate {name!r} (have: {', '.join(d.get('gates', {})) or 'none'})")
        v = g["versions"][-1]
        r = {"n": len(g["results"]) + 1, "at": utcnow(), "by": by, "values": values, "text": " ".join(words),
             "version": len(g["versions"]), "verdict": None, "judged_by": None, "why": ""}
        if v["check"]:
            r["verdict"] = "pass" if evaluate(v["check"], values) else "fail"
            r["judged_by"] = "conclave"
            r["why"] = v["check"]
        g["results"].append(r)
        return r
    return registry.change(cfg, "gates", fn)


def judge(cfg: Config, name: str, verdict: str, why: str, by: str, n: int | None = None) -> dict:
    def fn(d: dict) -> dict:
        g = d.get("gates", {}).get(name)
        if not g or not g["results"]:
            raise ConfigError(f"gate {name!r} has no result to judge")
        r = g["results"][(n or len(g["results"])) - 1]
        if r["judged_by"] == "conclave":
            raise ConfigError(f"result {r['n']} of {name!r} was judged by its check ({r['why']}): {r['verdict'].upper()}. "
                              "A checked verdict is not overridden; amend the rule if the rule is wrong.")
        r.update(verdict=verdict, judged_by=by, why=" ".join(why.split()))
        return r
    return registry.change(cfg, "gates", fn)


def numbers(r: dict) -> str:
    return " ".join([f"{k}={v:g}" for k, v in r["values"].items()] + ([r["text"]] if r["text"] else []))


def overview(cfg: Config) -> list[dict]:
    out = []
    for name, g in registry.read(cfg, "gates").get("gates", {}).items():
        v, last = g["versions"][-1], (g["results"][-1] if g["results"] else None)
        state = "no result yet" if not last else last["verdict"].upper() if last["verdict"] else "awaiting judgement"
        out.append({"name": name, "rule": v["rule"], "check": v["check"], "stage": g.get("stage"),
                    "pinned": g["versions"][0]["at"],
                    "pinned_by": g["versions"][0]["by"], "amended": len(g["versions"]) - 1,
                    "last_amended": v["at"] if len(g["versions"]) > 1 else None,
                    "amended_by": v["by"] if len(g["versions"]) > 1 else None,
                    "stale": bool(last and last["version"] != len(g["versions"])),  # judged under an older rule
                    "state": state, "last": last, "results": len(g["results"]), "versions": g["versions"]})
    return out


# ---------------------------------------------------------------- slots

def slots(cfg: Config) -> dict:
    return registry.read(cfg, "slots").get("slots", {})


def slot_set(cfg: Config, name: str, by: str, *, owner: str | None = None, branch: str | None = None,
             status: str | None = None, note: str | None = None, free: bool = False, claim: bool = False,
             force: bool = False, entrants: int | None = None, best: str | None = None) -> dict:
    """`entrants` and `best` describe the place itself (how many have entered it, the best published result), so
    the Dean can see where a result of ours would rank; they are kept when the slot changes hands."""
    if entrants is not None and entrants < 0:
        raise ConfigError("--entrants is a count, 0 or more")
    def fn(d: dict) -> dict:
        s = d.setdefault("slots", {}).get(name)
        new_owner = by if claim else owner
        if s and s.get("owner") and new_owner and s["owner"] != new_owner and not force:
            raise ConfigError(f"slot {name!r} is held by {s['owner']} ({s.get('status') or 'no status'}"
                              f"{', branch ' + s['branch'] if s.get('branch') else ''}, since {s['at']}). "
                              "Pick another slot, or ask the Dean; --force is for whoever decides who gets it.")
        s = d["slots"].setdefault(name, {"owner": None, "branch": None, "status": None, "note": None, "history": []})
        if s.get("at"):
            s["history"].append({k: s.get(k) for k in ("owner", "branch", "status", "note", "entrants", "best", "at", "by")})
        if free:
            s.update(owner=None, branch=None, status="free")
        if new_owner:
            s["owner"] = new_owner
        for k, v in (("branch", branch), ("status", status), ("note", note), ("entrants", entrants), ("best", best)):
            if v is not None:
                s[k] = v
        s.update(at=utcnow(), by=by)
        return s
    return registry.change(cfg, "slots", fn)
