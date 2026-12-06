"""Priority subs (hot-reloaded file) -> multireddit chunks, plus cursor pagination helpers."""
from __future__ import annotations

import json
import logging
import math
import os
import re
import time
from pathlib import Path

log = logging.getLogger("chunks")

PAGE_CAP = 100.0      # comments per page
SUB_PRIOR = 0.02      # fresh/s assumed for a sub nobody measured yet (explore)
RATE_FLOOR = 0.0005   # dead subs are still re-checked eventually
HOT_MIN = 0.002       # fresh/s (~7/h): minimum to count as hot; the best rt.hot_subs of those go to small chunks
PAGINATE_MIN_NEW = 0.5  # next page is fetched only if >= this share of the previous page was new to us
SETTLE = 30.0         # sec after a poll before per-sub fresh counts are final (url-check latency)
RELAYOUT_EVERY = 600.0  # chunks are rebuilt from learned sub rates this often

_SUB = re.compile(r"^[A-Za-z0-9_]{2,21}$")
_LAST_T1 = re.compile(r'data-fullname="(t1_[a-z0-9]+)"')


def worth_next(cnt) -> bool:
    """Pagination gate: go deeper only while pages are mostly unseen comments (cnt may carry `.new`)."""
    new = getattr(cnt, "new", None)
    return True if new is None else new >= PAGINATE_MIN_NEW * max(int(cnt), 1)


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


def _split(lst: list[str], size: int) -> list[list[str]]:
    n = len(lst)
    k = math.ceil(n / max(1, size)) if n else 0
    per = math.ceil(n / k) if k else 0
    return [lst[i * per:(i + 1) * per] for i in range(k)]


class ChunkPlan:
    """Priority list -> multireddit chunks, built from LEARNED per-sub activity.

    Rate of a sub = EMA of fresh comments/s (new to us and unknown to Exorde) between its polls. Subs with
    rate >= HOT_MIN go to small chunks (rt.hot_chunk_size, polled often), the rest to big ones (rt.chunk_size).
    Next chunk = max of min(cap, sum(sub rate * seconds since that sub was polled)), cap = 100 * pages_per_chunk.
    """

    def __init__(self, path: str | Path, rt, now=time.monotonic, state_path: str | Path | None = None) -> None:
        self.path, self.rt, self._now = Path(path), rt, now
        self.state_path = Path(state_path) if state_path else None
        self.subs: list[str] = []
        self._ver = 0
        self._mtime = -1
        self._chk = -1e9
        self._t0 = now()
        self._layout_key: tuple | None = None
        self._chunks: list[list[str]] = []
        self._hot = 0
        self.rate: dict[str, float] = {}
        self._last: dict[str, float] = {}
        self._pend: dict[str, dict] = {}   # chunk key -> poll record awaiting settle
        self.load_state()

    # ---- file ----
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
                self.subs, self._ver = [], self._ver + 1
            self._mtime = -1
            return
        if mt == self._mtime:
            return
        self._mtime = mt
        try:
            subs = parse_subs(self.path.read_text(encoding="utf-8"))
        except OSError:
            return
        if subs != self.subs:
            self.subs, self._ver = subs, self._ver + 1
            log.info("priority subs: %d loaded", len(subs))

    # ---- state ----
    def load_state(self) -> None:
        if not self.state_path or not self.state_path.is_file():
            return
        try:
            d = json.loads(self.state_path.read_text())
            self.rate = {str(k): float(v) for k, v in d.get("rates", {}).items()}
            log.info("chunk state: %d sub rates restored", len(self.rate))
        except Exception:  # noqa: BLE001
            log.warning("chunk state unreadable, ignoring")

    def save_state(self) -> None:
        if not self.state_path:
            return
        keep = {k: round(v, 5) for k, v in self.rate.items() if k in set(self.subs)} if self.subs else {}
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"v": 1, "rates": keep}))
        os.replace(tmp, self.state_path)

    # ---- layout ----
    def relayout(self) -> None:
        self._layout_key = None

    def _layout(self) -> None:
        size, hsize = max(1, int(self.rt.chunk_size)), max(1, int(getattr(self.rt, "hot_chunk_size", 25)))
        epoch = int((self._now() - self._t0) // RELAYOUT_EVERY)
        key = (self._ver, size, hsize, int(getattr(self.rt, "hot_subs", 1500)), epoch)
        if key == self._layout_key:
            return
        self._layout_key = key
        nhot = max(0, int(getattr(self.rt, "hot_subs", 1500)))
        hot = sorted((s for s in self.subs if self.rate.get(s, 0.0) >= HOT_MIN), key=lambda s: -self.rate[s])[:nhot]
        hs = set(hot)
        rest = [s for s in self.subs if s not in hs]
        hc, cc = _split(hot, hsize), _split(rest, size)
        self._chunks, self._hot = hc + cc, len(hot)
        if hot:
            log.info("chunks: %d hot subs in %d small chunks, %d in %d big", len(hot), len(hc), len(rest), len(cc))

    def active(self) -> bool:
        self._reload()
        return bool(self.subs)

    def chunk_count(self) -> int:
        self._layout()
        return len(self._chunks)

    @staticmethod
    def key_of(part: list[str]) -> str:
        return "+".join(part)

    # ---- selection ----
    def _settle(self, now: float, force_key: str | None = None) -> None:
        for k in [k for k, r in self._pend.items() if k == force_key or now - r["t"] > SETTLE]:
            r = self._pend.pop(k)
            for s in r["subs"]:
                dt = r["t"] - r["prev"][s]
                if dt <= 1.0:   # first poll of this sub = backlog, not a rate
                    continue
                v = max(RATE_FLOOR, r["fresh"].get(s, 0) / dt)
                old = self.rate.get(s)
                self.rate[s] = v if old is None else 0.7 * old + 0.3 * v

    def next_url(self) -> str:
        self._reload()
        self._layout()
        now = self._now()
        self._settle(now)
        cap = PAGE_CAP * max(1, int(getattr(self.rt, "pages_per_chunk", 1)))
        rate, last, t0 = self.rate, self._last, self._t0
        best, bkey = self._chunks[0], (-1.0, -1.0)
        for part in self._chunks:
            tot, oldest = 0.0, 0.0
            for s in part:
                age = now - last.get(s, t0)
                tot += rate.get(s, SUB_PRIOR) * age
                if age > oldest:
                    oldest = age
            sc = (min(cap, tot), oldest)
            if sc > bkey:
                best, bkey = part, sc
        k = self.key_of(best)
        if k in self._pend:
            self._settle(now, force_key=k)
        self._pend[k] = {"t": now, "subs": best, "fresh": {}, "prev": {s: last.get(s, t0) for s in best}}
        for s in best:
            last[s] = now
        return f"https://www.reddit.com/r/{k}/comments/?limit=100"

    def note(self, key: str, by_sub: dict[str, int]) -> None:
        """Credit fresh comments (per sub) of a chunk poll; counts are folded into rates after SETTLE."""
        r = self._pend.get(key)
        if r is None:
            return
        f = r["fresh"]
        for s, n in by_sub.items():
            f[s] = f.get(s, 0) + n

    def owns(self, key: str) -> bool:
        return key in self._pend

    def top_rates(self, n: int = 3) -> str:
        best = sorted(self.rate.items(), key=lambda kv: kv[1], reverse=True)[:n]
        return f"{self._hot}hot/{len(self.rate)}known:" + ",".join(f"{k}:{v:.2f}" for k, v in best)
