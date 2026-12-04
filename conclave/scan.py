"""Looks for secrets in session logs before they are published (`conclave logs --scan [--redact]`)."""

from __future__ import annotations

import os
import re
from pathlib import Path

from conclave.config import Config

SECRET_NAME = re.compile(r"KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|AUTH", re.I)
SHAPES = [
    ("GitHub token", r"gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}"),
    ("API key (sk-...)", r"sk-[A-Za-z0-9_-]{20,}"),
    ("AWS access key id", r"AKIA[0-9A-Z]{16}"),
    ("Slack token", r"xox[abprs]-[A-Za-z0-9-]{10,}"),
    ("Google API key", r"AIza[0-9A-Za-z_-]{30,}"),
    ("Hugging Face token", r"hf_[A-Za-z0-9]{30,}"),
    ("bearer token", r"Bearer\s+[A-Za-z0-9._~+/-]{20,}=*"),
    ("private key", r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
]


def needles(cfg: Config) -> list[tuple[str, str]]:
    """(label, text to look for): the project's secret values, and the two ends of the long ones, since a
    truncated process listing leaks only a fragment."""
    vals: dict[str, str] = {}
    for k, v in cfg.file_env().items():
        if SECRET_NAME.search(k) or (len(v) >= 20 and "/" not in v and " " not in v):
            vals[k] = v
    for p in cfg.providers.values():
        if p.api_key_env and p.api_key:
            vals[p.api_key_env] = p.api_key
    for k, v in os.environ.items():
        if SECRET_NAME.search(k) and not k.endswith(("_FILE", "_PATH", "_SOCK", "_ENV")):
            vals.setdefault(k, v)
    out = []
    for k, v in vals.items():
        if len(v) >= 8:
            out.append((f"value of ${k}", v))
        if len(v) >= 24:
            out += [(f"start of ${k}", v[:12]), (f"end of ${k}", v[-12:])]
    return sorted(out, key=lambda kv: -len(kv[1]))  # whole values before their fragments


def scan(cfg: Config, redact: bool = False) -> list[tuple[Path, int, str]]:
    """Returns (file, line number, what) for each hit; never the secret itself. With redact, rewrites the files."""
    need = needles(cfg)
    shapes = [(label, re.compile(rx)) for label, rx in SHAPES]
    hits: list[tuple[Path, int, str]] = []
    for f in sorted((cfg.workdir / "logs").glob("*")):
        if not f.is_file():
            continue
        text = f.read_text(encoding="utf-8", errors="surrogateescape")
        if not any(v in text for _, v in need) and not any(rx.search(text) for _, rx in shapes):
            continue
        lines = text.split("\n")
        for i, ln in enumerate(lines):
            for label, v in need:
                if v in ln:
                    hits.append((f, i + 1, label))
                    ln = ln.replace(v, f"[REDACTED {label}]")
            for label, rx in shapes:
                if rx.search(ln):
                    hits.append((f, i + 1, label))
                    ln = rx.sub(f"[REDACTED {label}]", ln)
            lines[i] = ln
        if redact:
            f.write_text("\n".join(lines), encoding="utf-8", errors="surrogateescape")
    return hits
