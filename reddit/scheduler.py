"""Request scheduler (TZ section 7): one request at a time, backoff, empty-page handling."""
from __future__ import annotations

import asyncio
import logging
import random
import re
import time
from typing import Awaitable, Callable

from .chunks import ChunkPlan, last_t1, page_activity, page_url, worth_next
from .http_client import HttpClient
from .demand import NO_TICKET, Ticket
from .metrics import Metrics

log = logging.getLogger("scheduler")


POPULAR_URL = "https://www.reddit.com/r/popular/comments/?limit=100"


PAGE_CAP = 100.0      # a page never holds more than 100 comments
RATE_PRIOR = 1.0      # optimistic start rate (new/s) so every sub gets probed
RATE_FLOOR = 0.01     # dead subs are still re-checked eventually
SETTLE = 10.0        # sec after a poll before 'no fresh comments' is believed (url-check latency)
POP_OK_MIN = 30      # a popular page with fewer comments counts as empty/thin
HOT_DECAY = 0.97     # per popular page
HOT_MIN = 3.0         # min decayed activity to count as hot
_SUB_RE = re.compile(r"/r/([^/]+)/comments/")
_GEO_RE = re.compile(r"geo_filter=([A-Z]{2})")


def geo_of(url: str) -> str:
    m = _GEO_RE.search(url)
    return m.group(1) if m else ""


def sub_url(sub: str) -> str:
    return f"https://www.reddit.com/r/{sub}/comments/?limit=100"


class TargetPicker:
    """Hands out request targets: popular + SUBS. Sub choice = least recently polled (round-robin by age)."""

    def __init__(self, subs: list[str], popular_weight: int = 3, hot_max: int = 30, static_floor: float = 0.2,
                 pop_probe: float = 60.0, pop_sleep_below: float = 0.25) -> None:
        self.static = list(subs)            # configured SUBS, never dropped
        self.subs = list(subs)              # candidates = static + hot (hot are discovered from popular pages)
        self.hot_max = max(0, hot_max)
        self.floor = min(1.0, max(0.0, static_floor))  # share of sub requests forced onto the longest-unpolled static sub
        self._act: dict[str, float] = {}    # decayed comment counts per sub seen on popular pages
        self._hot: list[str] = []
        self._sacc = 0.0
        self.pop_probe = pop_probe          # while popular is dead: one probe request per this many seconds (0 = never sleep)
        self.pop_sleep_below = pop_sleep_below
        self._pop_ema = 1.0                 # share of recent popular pages that held comments
        self._pop_n = 0
        self._pop_asleep = False
        self._probe_at = 0.0
        self._poll: dict[str, list] = {}    # sub -> [dt of the last poll interval, fresh credited, rate before this poll]
        self.weight = max(1, popular_weight)
        self._last: dict[str, float] = {s: 0.0 for s in self.subs}
        self._rate: dict[str, float] = {}   # EMA of new comments/s per sub (unknown -> RATE_PRIOR)
        self._n = 0
        self._acc = 0.0
        self._gi = 0                            # rotation index over [plain popular] + rt.popular_geos
        self.chunks: ChunkPlan | None = None   # priority list in chunks (set by main); inactive when the file is empty
        self.rt = None                          # RuntimeConfig: popular_share / pages_per_chunk

    def _chunk_mode(self) -> bool:
        return self.chunks is not None and self.chunks.active()

    def paginate(self, url: str) -> bool:
        return self._chunk_mode() and not self.is_popular(url) and "&after=" not in url

    def pages(self) -> int:
        return max(1, int(self.rt.pages_per_chunk)) if self.rt else 1

    def observe(self, subs: list[str]) -> None:
        """Popular page parsed: count comments per sub (decayed) and refresh the hot list (top subs by activity)."""
        if not self.hot_max or not subs:
            return
        a = self._act
        for k in a:
            a[k] *= HOT_DECAY
        for s in subs:
            a[s] = a.get(s, 0.0) + 1.0
        if len(a) > 500:
            for k in [k for k, v in a.items() if v < 0.5]:
                del a[k]
        st = set(self.static)
        ranked = sorted((k for k in a if k not in st and a[k] >= HOT_MIN), key=a.get, reverse=True)
        self._hot = ranked[:self.hot_max]
        cand = self.static + self._hot
        if cand != self.subs:
            for s in cand:
                self._last.setdefault(s, 0.0)
            self.subs = cand

    def pop_result(self, n: int) -> None:
        """Popular page fetched with `n` comments: track health; sleep (probe-only) when it is mostly empty/thin."""
        ok = n >= POP_OK_MIN
        self._pop_n += 1
        self._pop_ema = 0.8 * self._pop_ema + 0.2 * (1.0 if ok else 0.0)
        if self._pop_asleep:
            if ok:
                self._pop_asleep, self._pop_ema, self._pop_n = False, 1.0, 0
                log.info("popular: alive again (%d comments), resuming", n)
        elif self.pop_probe > 0 and self._pop_n >= 8 and self._pop_ema < self.pop_sleep_below:
            self._pop_asleep, self._probe_at = True, time.monotonic()
            log.info("popular: mostly empty (ok=%.0f%%), probing once per %.0fs", self._pop_ema * 100, self.pop_probe)

    def popular_asleep(self) -> bool:
        return self._pop_asleep

    def _probe_due(self) -> bool:
        now = time.monotonic()
        if now - self._probe_at >= self.pop_probe:
            self._probe_at = now
            return True
        return False

    def top_rates(self, n: int = 3) -> str:
        """Diagnostics: learned fresh-comments/s of the best subs and how many subs are worth polling (>=0.1/s)."""
        if self._chunk_mode():
            return self.chunks.top_rates(n)
        r = sorted(self._rate.items(), key=lambda kv: kv[1], reverse=True)
        act = sum(1 for _, v in r if v >= 0.1)
        return f"{act}/{len(self.subs)}:" + ",".join(f"{k}:{v:.2f}" for k, v in r[:n])

    def hot_count(self) -> int:
        return len(self._hot)

    def _sub(self) -> str:
        if self._chunk_mode():
            return self.chunks.next_url()
        if self.static and self._hot:  # floor: separate configured subs are never starved by hot ones
            self._sacc += self.floor
            if self._sacc >= 1.0:
                self._sacc -= 1.0
                return self._take(min(self.static, key=lambda x: self._last[x]))
        return self._pick_best()

    def _take(self, best: str) -> str:
        now = time.monotonic()
        prev = self._last[best]
        self._last[best] = now
        self._poll[best] = [now - prev if prev > 0 else 0.0, 0.0, None]
        return sub_url(best)

    def _pick_best(self) -> str:
        """Pick the sub with the highest expected yield: min(100, rate * age); ties -> longest unpolled."""
        now = time.monotonic()
        best, key = self.subs[0], (-1.0, -1.0)
        for s in self.subs:
            age = now - self._last[s]
            rec = self._poll.get(s)
            if rec and rec[1] == 0 and rec[0] > 1.0 and age > SETTLE:  # last poll gave nothing fresh: decay once
                old = self._rate.get(s)
                rec[1], rec[2] = -1.0, old if old is not None else -1.0
                self._rate[s] = RATE_FLOOR if old is None else 0.7 * old + 0.3 * RATE_FLOOR
            k = (min(PAGE_CAP, self._rate.get(s, RATE_PRIOR) * age), age)
            if k > key:
                best, key = s, k
        return self._take(best)

    def note_sub(self, sub: str, fresh: int) -> None:
        """Credit `fresh` comments (new to us AND unknown to Exorde) to a sub; rate = fresh / seconds since that sub's previous poll (EMA)."""
        if self.chunks is not None and self.chunks.owns(sub):  # chunk key: per-sub credit goes via note_chunk
            return
        rec = self._poll.get(sub)
        if not rec or rec[0] <= 1.0 or fresh <= 0:
            return
        rec[1] = max(rec[1], 0.0) + fresh
        if rec[2] is None:
            rec[2] = self._rate.get(sub, -1.0)
        r = max(RATE_FLOOR, rec[1] / rec[0])
        self._rate[sub] = r if rec[2] < 0 else 0.7 * rec[2] + 0.3 * r

    def note_chunk(self, key: str, by_sub: dict[str, int]) -> None:  # fresh-credit hook (activity is measured from pages)
        return

    def observe_chunk(self, url: str, raws, collected: str) -> None:
        """Page 1 of a chunk listing parsed: feed per-sub comment counts + covered window into the activity model."""
        m = _SUB_RE.search(url)
        if m and self.chunks is not None and raws:
            counts, window = page_activity(raws, collected)
            self.chunks.observe(m.group(1), counts, window)

    def note(self, url: str, new: int) -> None:
        m = _SUB_RE.search(url)
        if m:
            self.note_sub(m.group(1), new)

    def _pop_url(self) -> str:
        """Plain popular, or (rt.popular_geos set) round-robin over plain + geo_filter variants."""
        geos = list(getattr(self.rt, "popular_geos", None) or []) if self.rt is not None else []
        if not geos:
            return POPULAR_URL
        self._gi = (self._gi + 1) % (len(geos) + 1)
        return POPULAR_URL if self._gi == 0 else f"{POPULAR_URL}&geo_filter={geos[self._gi - 1]}"

    def pick(self) -> str:
        """Direct mode: `popular_weight` popular requests per one sub request."""
        if self.rt is not None and self.rt.popular_share is not None:
            return self.pick_share(self.rt.popular_share)
        if not self.subs and not self._chunk_mode():
            return self._pop_url()
        if self._pop_asleep:
            return self._pop_url() if self._probe_due() else self._sub()
        self._n += 1
        return self._sub() if self._n % (self.weight + 1) == 0 else self._pop_url()

    def pick_share(self, share: float) -> str:
        """Nodes mode: fraction `share` of requests goes to popular (deterministic accumulator)."""
        if self.rt is not None and self.rt.popular_share is not None:
            share = self.rt.popular_share
        if not self.subs and not self._chunk_mode():
            return self._pop_url()
        if self._pop_asleep:
            return self._pop_url() if self._probe_due() else self._sub()
        self._acc += max(0.0, min(1.0, share))
        if self._acc >= 1.0:
            self._acc -= 1.0
            return self._pop_url()
        return self._sub()

    @staticmethod
    def is_popular(url: str) -> bool:
        return url.startswith(POPULAR_URL)


class Scheduler:
    def __init__(self, s, http: HttpClient, metrics: Metrics,
                 on_page: Callable[..., Awaitable[int]], picker: TargetPicker | None = None, demand=None) -> None:
        self.demand = demand
        self.s = s
        self.http = http
        self.m = metrics
        self.on_page = on_page  # returns number of comments parsed from the page
        self.interval = s.req_interval
        self.picker = picker or TargetPicker(s.subs, s.popular_weight)
        self._ban = 60.0
        self._empty_streak = 0
        self._win = [0, 0]  # [pages, bad] for the adaptive mode
        self._win_t = time.monotonic()
        self.stop = asyncio.Event()

    async def _sleep(self, sec: float) -> None:
        try:
            await asyncio.wait_for(self.stop.wait(), timeout=sec)
        except asyncio.TimeoutError:
            pass

    def _adapt(self) -> None:
        if not self.s.adaptive or time.monotonic() - self._win_t < 60 or self._win[0] < 10:
            return
        ratio = self._win[1] / self._win[0]
        if ratio > 0.3:
            self.interval = min(self.interval * 1.15, self.s.interval_max)
        elif ratio < 0.1:
            self.interval = max(self.interval * 0.95, self.s.interval_min)
        log.info("adaptive: bad=%.0f%% interval=%.2fs", ratio * 100, self.interval)
        self._win = [0, 0]
        self._win_t = time.monotonic()

    async def run(self) -> None:
        while not self.stop.is_set():
            url = self.picker.pick()
            tk = await self.demand.acquire(self.stop) if self.demand else NO_TICKET
            t0 = time.monotonic()
            try:
                n = await self._one(url, tk)
            finally:
                tk.done()
            self._adapt()
            if n == -1:  # 403/429 or network error: backoff already slept
                continue
            if n == 0:
                self._empty_streak += 1
                if self._empty_streak % 5 == 0:
                    self.m.warn("profile", f"empty pages x{self._empty_streak}: impersonate -> {self.http.rotate_profile()}", 30)
                await self._sleep(random.uniform(2, 5))
                continue
            self._empty_streak = 0
            gap = self.interval * random.uniform(1 - self.s.jitter, 1 + self.s.jitter)
            await self._sleep(max(0.0, gap - (time.monotonic() - t0)))

    async def _one(self, url: str, tk: Ticket = NO_TICKET) -> int:
        self._win[0] += 1
        try:
            status, text = await self.http.fetch(url)
        except Exception as e:  # noqa: BLE001
            tk.done()
            self.m.inc("fetch_err")
            self._win[1] += 1
            self.m.warn("fetch_exc", f"fetch error: {type(e).__name__}", 30)
            await self._sleep(5)
            return -1
        self.m.inc("pages")
        if status != 200:
            tk.done()
        if status in (403, 429):
            self.m.inc(f"http_{status}")
            self._win[1] += 1
            self.m.warn("ban", f"HTTP {status}: backoff {self._ban:.0f}s", 30)
            await self._sleep(self._ban)
            self._ban = min(self._ban * 2, 300.0)
            return -1
        if status != 200:
            self.m.inc("fetch_err")
            self._win[1] += 1
            await self._sleep(5)
            return -1
        self._ban = 60.0
        n = await self.on_page(text, url)
        tk.done()
        if n == 0:
            self.m.inc("pages_empty")
            self._win[1] += 1
        elif self.picker.paginate(url) and worth_next(n):
            await self._extra_pages(url, text)
        return n

    async def _extra_pages(self, base: str, text: str) -> None:
        """Cursor pagination: pages 2..N via after=<last t1>. Any problem ends the chain."""
        for _ in range(self.picker.pages() - 1):
            after = last_t1(text)
            if not after:
                return
            await self._sleep(random.uniform(1.0, 2.0))
            u = page_url(base, after)
            try:
                status, text = await self.http.fetch(u)
            except Exception:  # noqa: BLE001
                self.m.inc("fetch_err")
                return
            self.m.inc("pages")
            if status != 200:
                self.m.inc(f"http_{status}" if status in (403, 429) else "fetch_err")
                return
            c = await self.on_page(text, u)
            if c == 0:
                self.m.inc("pages_empty")
                return
            if not worth_next(c):
                return
