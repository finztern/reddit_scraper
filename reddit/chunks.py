"""Priority subs (hot-reloaded file) -> multireddit chunks, plus cursor pagination helpers."""
from __future__ import annotations

import logging
import math
import re
import time
from pathlib import Path

log = logging.getLogger("chunks")

PAGE_CAP = 100.0   # comments per page
RATE_PRIOR = 1.0   # optimistic start rate (fresh/s) so every chunk gets probed once
RATE_FLOOR = 0.01  # dead chunks are still re-checked eventually
SETTLE = 10.0      # sec after a poll before "nothing fresh" is believed (url-check latency)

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
    """Splits the priority list into balanced chunks of <= rt.chunk_size subs; the next chunk is the one with the
    highest expected yield = min(cap, learned fresh/s * seconds since its last poll), cap = 100 * pages_per_chunk."""

    def __init__(self, path: str | Path, rt, now=time.monotonic) -> None:
        self.path, self.rt, self._now = Path(path), rt, now
        self.subs: list[str] = []
        self._mtime = -1
        self._chk = -1e9
        self._layout_key: tuple | None = None
        self._chunks: list[list[str]] = []
        self._last: dict[str, float] = {}
        self._rate: dict[str, float] = {}
        self._poll: dict[str, list] = {}   # key -> [dt since previous poll, fresh credited, rate before this poll]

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
            self.subs = subs
            log.info("priority subs: %d loaded", len(subs))

    def _layout(self) -> None:
        size = max(1, int(self.rt.chunk_size))
        key = (tuple(self.subs), size)
        if key == self._layout_key:
            return
        self._layout_key = key
        n = len(self.subs)
        k = math.ceil(n / size) if n else 0
        per = math.ceil(n / k) if k else 0
        self._chunks = [self.subs[i * per:(i + 1) * per] for i in range(k)]
        self._last, self._rate, self._poll = {}, {}, {}   # new layout: relearn

    def active(self) -> bool:
        self._reload()
        return bool(self.subs)

    def chunk_count(self) -> int:
        self._layout()
        return len(self._chunks)

    @staticmethod
    def key_of(part: list[str]) -> str:
        return "+".join(part)

    def owns(self, key: str) -> bool:
        return key in self._poll

    def next_url(self) -> str:
        self._reload()
        self._layout()
        now = self._now()
        cap = PAGE_CAP * max(1, int(getattr(self.rt, "pages_per_chunk", 1)))
        best, bkey = self._chunks[0], (-1.0, -1.0)
        for part in self._chunks:
            k = self.key_of(part)
            age = now - self._last.get(k, 0.0)
            rec = self._poll.get(k)
            if rec and rec[1] == 0 and rec[0] > 1.0 and age > SETTLE:   # last poll gave nothing fresh: decay once
                old = self._rate.get(k)
                rec[1], rec[2] = -1.0, old if old is not None else -1.0
                self._rate[k] = RATE_FLOOR if old is None else 0.7 * old + 0.3 * RATE_FLOOR
            score = (min(cap, self._rate.get(k, RATE_PRIOR) * age), age)
            if score > bkey:
                best, bkey = part, score
        k = self.key_of(best)
        prev = self._last.get(k, 0.0)
        self._last[k] = now
        self._poll[k] = [now - prev if prev > 0 else 0.0, 0.0, None]
        return f"https://www.reddit.com/r/{k}/comments/?limit=100"

    def note(self, key: str, fresh: int) -> None:
        """Credit `fresh` comments (new to us AND unknown to Exorde) to a chunk (EMA of fresh/s between its polls)."""
        rec = self._poll.get(key)
        if not rec or rec[0] <= 1.0 or fresh <= 0:
            return
        rec[1] = max(rec[1], 0.0) + fresh
        if rec[2] is None:
            rec[2] = self._rate.get(key, -1.0)
        r = max(RATE_FLOOR, rec[1] / rec[0])
        self._rate[key] = r if rec[2] < 0 else 0.7 * rec[2] + 0.3 * r

    def top_rates(self, n: int = 3) -> str:
        r = sorted(self._rate.items(), key=lambda kv: kv[1], reverse=True)
        act = sum(1 for _, v in r if v >= 0.1)
        return f"{act}/{len(self._chunks)}:" + ",".join(f"{k.split('+')[0]}+{k.count('+')}:{v:.2f}" for k, v in r[:n])
