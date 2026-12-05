"""Priority subs (hot-reloaded file) -> multireddit chunks, plus cursor pagination helpers."""
from __future__ import annotations

import logging
import math
import re
import time
from pathlib import Path

log = logging.getLogger("chunks")

_SUB = re.compile(r"^[A-Za-z0-9_]{2,21}$")
_LAST_T1 = re.compile(r'data-fullname="(t1_[a-z0-9]+)"')


def last_t1(page: str) -> str | None:
    """Fullname of the last comment on a listing page (cursor for `after=`)."""
    ids = _LAST_T1.findall(page)
    return ids[-1] if ids else None


def page_url(base: str, after: str | None) -> str:
    return f"{base}&after={after}" if after else base


def parse_subs(text: str) -> list[str]:
    seen: dict[str, str] = {}
    for ln in text.splitlines():
        ln = ln.split("#", 1)[0].strip()
        for tok in re.split(r"[\s,+]+", ln):
            tok = re.sub(r"^/?r/", "", tok)
            if _SUB.match(tok):
                seen.setdefault(tok.lower(), tok)
    return list(seen.values())


class ChunkPlan:
    """Splits the priority list into balanced chunks of <= rt.chunk_size subs and rotates through them."""

    def __init__(self, path: str | Path, rt, now=time.monotonic) -> None:
        self.path, self.rt, self._now = Path(path), rt, now
        self.subs: list[str] = []
        self._mtime = -1
        self._chk = -1e9
        self._i = 0

    def _reload(self) -> None:
        t = self._now()
        if t - self._chk < 2.0:
            return
        self._chk = t
        try:
            mt = self.path.stat().st_mtime_ns
        except OSError:
            if self.subs:
                log.warning("priority subs file gone: chunk mode off")
            self.subs, self._mtime = [], -1
            return
        if mt == self._mtime:
            return
        self._mtime = mt
        try:
            subs = parse_subs(self.path.read_text(encoding="utf-8"))
        except OSError:
            return
        if subs != self.subs:
            self.subs, self._i = subs, 0
            log.info("priority subs: %d loaded", len(subs))

    def active(self) -> bool:
        self._reload()
        return bool(self.subs)

    def chunk_count(self) -> int:
        n, size = len(self.subs), max(1, int(self.rt.chunk_size))
        return math.ceil(n / size) if n else 0

    def next_url(self) -> str:
        self._reload()
        n = len(self.subs)
        k = max(1, self.chunk_count())
        per = math.ceil(n / k)
        idx = self._i % k
        self._i = idx + 1
        part = self.subs[idx * per:(idx + 1) * per] or self.subs[:per]
        return f"https://www.reddit.com/r/{'+'.join(part)}/comments/?limit=100"
