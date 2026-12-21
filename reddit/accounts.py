"""AccountBook: accounts = data/cookies/*.json, each bound to its own node (sticky, persisted), auto-disable on errors.

State file data/accounts_state.json: {account: {"node": key|None, "disabled": reason|None, "disabled_at": wall time}}.
A disabled account comes back by itself when its cookie file is newer than disabled_at (i.e. after a fresh login).
"""
from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path

from . import session_store

log = logging.getLogger("accounts")


class AccountBook:
    def __init__(self, data_dir: str | Path, now=time.time) -> None:
        self.dir = Path(data_dir)
        self._now = now
        self._path = self.dir / "accounts_state.json"
        self._st: dict[str, dict] = self._load()

    # ---- persistence ----
    def _load(self) -> dict[str, dict]:
        try:
            return {str(k): dict(v) for k, v in json.loads(self._path.read_text()).items()}
        except (OSError, ValueError, TypeError):
            return {}

    def _save(self) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._st))
        os.replace(tmp, self._path)

    # ---- discovery ----
    def _cfile(self, name: str) -> Path:
        return session_store.cookie_path(self.dir, name)

    def names(self) -> list[str]:
        """Accounts that have a non-empty cookie file."""
        d = self.dir / "cookies"
        return sorted(p.stem for p in d.glob("*.json") if session_store.load(p)) if d.is_dir() else []

    def cookies(self, name: str) -> dict[str, str]:
        return session_store.load(self._cfile(name))

    def _is_disabled(self, name: str) -> bool:
        st = self._st.get(name) or {}
        if not st.get("disabled"):
            return False
        try:
            if self._cfile(name).stat().st_mtime > float(st.get("disabled_at", 0)):
                st.update(disabled=None)   # fresh login after the failure: back in
                self._save()
                log.info("account %s: new cookies, enabled again", name)
                return False
        except OSError:
            pass
        return True

    def is_active(self, name: str) -> bool:
        """Cheap in-memory check (one stat only for disabled accounts)."""
        return not self._is_disabled(name)

    def active(self) -> list[str]:
        return [n for n in self.names() if not self._is_disabled(n)]

    def disable(self, name: str, reason: str) -> None:
        st = self._st.setdefault(name, {})
        st.update(disabled=reason, disabled_at=self._now())
        self._save()
        log.warning("account %s DISABLED: %s", name, reason)

    # ---- node binding ----
    def node_of(self, name: str) -> str | None:
        return (self._st.get(name) or {}).get("node")

    def _taken(self, skip: str = "") -> set[str]:
        return {st["node"] for n, st in self._st.items()
                if n != skip and st.get("node") and not self._is_disabled(n)}

    def bind(self, name: str, alive: list[str]) -> str | None:
        """Keep the old node while it is alive, else take the first free alive node. None = no free node."""
        cur = self.node_of(name)
        if cur and cur in alive:
            return cur
        taken = self._taken(skip=name)
        key = next((k for k in alive if k not in taken), None)
        self._st.setdefault(name, {})["node"] = key
        self._save()
        if key:
            log.info("account %s bound to node %s", name, key)
        return key

    def bind_shared(self, name: str, key: str, alive: list[str]) -> str | None:
        """Bind an account to an explicitly selected shared node, even if another account uses it."""
        if key not in alive:
            return None
        self._st.setdefault(name, {})["node"] = key
        self._save()
        log.info("account %s bound to shared node %s", name, key)
        return key

    def assign(self, alive: list[str]) -> dict[str, str]:
        """{node key: account} for every active account that got a node (own node each)."""
        out: dict[str, str] = {}
        for name in self.active():
            k = self.bind(name, alive)
            if k:
                out[k] = name
            else:
                log.warning("account %s: no free node (accounts > alive nodes)", name)
        return out

    def assign_shared(self, alive: list[str]) -> dict[str, list[str]]:
        """{node key: [accounts]} for explicitly shared-node bindings."""
        out: dict[str, list[str]] = {}
        for name in self.active():
            key = self.node_of(name)
            if key and key in alive:
                out.setdefault(key, []).append(name)
        return out
