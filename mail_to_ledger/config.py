"""The YAML config (`config/firms.yaml`), re-read only when the file changes."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Optional

import yaml

from . import paths

_CACHE: dict = {}


def load(name: str, config_dir: Optional[Path] = None) -> dict:
    p = Path(config_dir or paths.config_dir()) / name
    try:
        st = p.stat()
    except OSError:
        return {}
    key = (str(p), st.st_mtime_ns, st.st_size)
    hit = _CACHE.get(str(p))
    if hit and hit[0] == key:
        return hit[1]
    val = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    _CACHE[str(p)] = (key, val)
    return val


def firms() -> dict:
    return load("firms.yaml").get("firms") or {}


def firm(key: str) -> dict:
    return firms().get(key) or {}


def processors() -> list:
    return load("firms.yaml").get("processors") or []


def infer_firm(*texts) -> Optional[str]:
    """The firm key whose `match` words appear in any of the texts (subject, body)."""
    hay = " ".join(str(t) for t in texts if t).lower()
    if not hay:
        return None
    best = None
    for k, f in firms().items():
        for w in f.get("match") or []:
            w = str(w).lower()
            if len(w) <= 2:
                # a very short match word only as a whole token, so "q1" is not found inside "aq1x"
                if re.search(rf"(?<![a-z0-9]){re.escape(w)}(?![a-z0-9])", hay):
                    best = best or k
            elif w in hay:
                return k
    return best


def firm_by_domain(domain: str) -> Optional[str]:
    d = (domain or "").lower()
    for k, f in firms().items():
        for dom in f.get("email_domains") or []:
            if d == dom or d.endswith("." + dom):
                return k
    return None


def processor_by_domain(domain: str) -> Optional[dict]:
    d = (domain or "").lower()
    for p in processors():
        if d == p["domain"] or d.endswith("." + p["domain"]):
            return p
    return None


def processor_in_text(text: str, kind: str = "payout") -> Optional[dict]:
    """A processor of `kind` named as the way money moves ("Method: <name>", "via <name>", "<name> wallet")."""
    t = text or ""
    for p in processors():
        if p.get("kind") != kind:
            continue
        for name in p.get("names") or []:
            n = re.escape(str(name))
            if re.search(rf"(?i)(?:method|via|through)\W{{1,3}}{n}\b|\b{n} (?:wallet|account)\b", t):
                return p
    return None
