"""Priority subs (hot-reloaded file) -> multireddit chunks, plus cursor pagination helpers."""
from __future__ import annotations

import json
from datetime import datetime
import logging
import math
import os
import re
import time
from pathlib import Path

log = logging.getLogger("chunks")

PAGE_CAP = 100.0      # comments per page
SUB_PRIOR = 0.02      # comments/s assumed for a sub nobody measured yet (explore)
RATE_FLOOR = 0.0005   # dead subs are still re-checked eventually
HOT_MIN = 0.01        # comments/s (~36/h): minimum activity to count as hot; the best rt.hot_subs of those go to small chunks
PAGINATE_MIN_NEW = 0.5  # next page is fetched only if >= this share of the previous page was new to us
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


def _epoch(iso: str) -> float:
    return datetime.fromisoformat(iso).timestamp()


def page_activity(raws, collected: str) -> tuple[dict[str, int], float]:
    """Comments per sub on a listing page and the time window the page covers (collected - oldest comment).
    Independent of Exorde and of how often we poll: page 1 holds ALL comments of the chunk newer than its oldest one."""
    counts: dict[str, int] = {}
    for r in raws:
        counts[r.subreddit] = counts.get(r.subreddit, 0) + 1
    try:
        window = _epoch(collected) - _epoch(min(r.created_at for r in raws))
    except (ValueError, TypeError):
        return counts, 0.0
    return counts, max(window, 0.0)


def _split(lst: list[str], size: int) -> list[list[str]]:
    n = len(lst)
    k = math.ceil(n / max(1, size)) if n else 0
    per = math.ceil(n / k) if k else 0
    return [lst[i * per:(i + 1) * per] for i in range(k)]


class ChunkPlan:
    """Priority list -> multireddit chunks, built from MEASURED per-sub activity (comments/s seen on listing pages).

    Subs with act >= HOT_MIN (best rt.hot_subs) go to small chunks (rt.hot_chunk_size), the rest to big ones
    (rt.chunk_size). Next chunk = max of min(cap, sum(act * min(age, rt.fresh_window))) where age = seconds since
    the sub was polled and fresh_window ~ how long a new comment stays unknown to other Exorde miners;
    cap = 100 * pages_per_chunk. So active subs are re-polled about every fresh_window seconds, dead ones rarely.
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
        self.act: dict[str, float] = {}
        self._last: dict[str, float] = {}
        self._keys: set[str] = set()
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
            self.act = {str(k): float(v) for k, v in d.get("act", {}).items()}
            log.info("chunk state: %d sub activities restored", len(self.act))
        except Exception:  # noqa: BLE001
            log.warning("chunk state unreadable, ignoring")

    def save_state(self) -> None:
        if not self.state_path:
            return
        have = set(self.subs)
        keep = {k: round(v, 5) for k, v in self.act.items() if k in have}
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"v": 2, "act": keep}))
        os.replace(tmp, self.state_path)

    # ---- learning ----
    def observe(self, key: str, counts: dict[str, int], window: float) -> None:
        """Page 1 of chunk `key` held `counts` comments per sub over `window` seconds -> update sub activities."""
        w = max(window, 60.0)
        wt = min(1.0, window / 300.0)           # short windows are noisy: small weight
        for s in key.split("+"):
            v = max(RATE_FLOOR, counts.get(s, 0) / w)
            old = self.act.get(s)
            self.act[s] = v if old is None else (1 - 0.3 * wt) * old + 0.3 * wt * v

    def owns(self, key: str) -> bool:
        return key in self._keys

    # ---- layout ----
    def relayout(self) -> None:
        self._layout_key = None

    def _layout(self) -> None:
        size, hsize = max(1, int(self.rt.chunk_size)), max(1, int(getattr(self.rt, "hot_chunk_size", 25)))
        nhot = max(0, int(getattr(self.rt, "hot_subs", 1500)))
        epoch = int((self._now() - self._t0) // RELAYOUT_EVERY)
        cov = int(10 * len(self.act) / max(1, len(self.subs)))   # relayout again as measured coverage grows
        key = (self._ver, size, hsize, nhot, epoch, cov)
        if key == self._layout_key:
            return
        self._layout_key = key
        hot = sorted((s for s in self.subs if self.act.get(s, 0.0) >= HOT_MIN), key=lambda s: -self.act[s])[:nhot]
        hs = set(hot)
        rest = [s for s in self.subs if s not in hs]
        hc, cc = _split(hot, hsize), _split(rest, size)
        self._chunks, self._hot = hc + cc, len(hot)
        self._keys = {self.key_of(c) for c in self._chunks}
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
    def next_url(self) -> str:
        self._reload()
        self._layout()
        now = self._now()
        cap = PAGE_CAP * max(1, int(getattr(self.rt, "pages_per_chunk", 1)))
        win = max(1.0, float(getattr(self.rt, "fresh_window", 180.0)))
        act, last, t0 = self.act, self._last, self._t0
        best, bkey = self._chunks[0], (-1.0, -1.0)
        for part in self._chunks:
            tot, oldest = 0.0, 0.0
            for s in part:
                age = now - last.get(s, t0)
                tot += act.get(s, SUB_PRIOR) * (age if age < win else win)
                if age > oldest:
                    oldest = age
            sc = (min(cap, tot), oldest)
            if sc > bkey:
                best, bkey = part, sc
        for s in best:
            last[s] = now
        return f"https://www.reddit.com/r/{self.key_of(best)}/comments/?limit=100"

    def top_rates(self, n: int = 3) -> str:
        best = sorted(self.act.items(), key=lambda kv: kv[1], reverse=True)[:n]
        return f"{self._hot}hot/{len(self.act)}known:" + ",".join(f"{k}:{v:.2f}" for k, v in best)
