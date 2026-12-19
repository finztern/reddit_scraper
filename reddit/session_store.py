"""Reddit session cookies on disk: data/cookies/<account>.json (list of {name,value,...}). No playwright dependency."""
from __future__ import annotations

import json
import os
from pathlib import Path


def cookie_path(data_dir: str | Path, account: str) -> Path:
    return Path(data_dir) / "cookies" / f"{account}.json"


def state_path(data_dir: str | Path, account: str) -> Path:
    return Path(data_dir) / "storage_state" / f"{account}.json"


def only_reddit(rows: list[dict]) -> list[dict]:
    return [r for r in rows if "reddit.com" in (r.get("domain") or "")]


def to_dict(rows: list[dict]) -> dict[str, str]:
    return {r["name"]: r["value"] for r in rows if "name" in r and "value" in r}


def load(path: str | Path) -> dict[str, str]:
    """Cookies as {name: value}; {} when the file is missing or unreadable."""
    try:
        return to_dict(json.loads(Path(path).read_text(encoding="utf-8")))
    except (OSError, ValueError, TypeError):
        return {}


def atomic_write(path: str | Path, data) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f)
    os.replace(tmp, p)


def load_creds(path: str | Path, account: str) -> dict:
    """config/accounts_creds.yaml -> {username, password, proxy?} of one account (secrets stay in that git-ignored file)."""
    import yaml
    d = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    acc = (d.get("accounts") or {}).get(account)
    if not acc or not acc.get("username"):
        raise KeyError(f"account {account!r} not found in {path}")
    return dict(acc)
