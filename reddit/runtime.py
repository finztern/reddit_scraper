"""Hot-reloadable runtime settings: config/runtime.yaml is polled, changes apply without restart."""
from __future__ import annotations

import asyncio
import logging
import re
from pathlib import Path

import yaml

log = logging.getLogger("runtime")


class RuntimeConfig:
    def __init__(self, path: str | Path, target_rate: float = 0.0, buffer_seconds: float = 5.0,
                 chunk_size: int = 250, pages_per_chunk: int = 2, popular_share: float | None = None,
                 hot_chunk_size: int = 25, hot_subs: int = 1500, fresh_window: float = 180.0,
                 popular_geos: list[str] | None = None) -> None:
        self.path = Path(path)
        self.chunk_size = chunk_size          # subs per multireddit URL (priority list is split into such chunks)
        self.pages_per_chunk = pages_per_chunk  # pages per chunk visit: first + (N-1) via after=<last t1>
        self.hot_chunk_size = hot_chunk_size  # subs per chunk for subs with proven fresh yield (polled often)
        self.hot_subs = hot_subs              # max subs in the hot tier (best learned rates); 0 = no hot tier
        self.fresh_window = fresh_window      # sec a new comment stays unknown to other miners = target re-poll period of active subs
        self.popular_geos = list(popular_geos or [])  # extra r/popular variants (geo_filter=XX) rotated with the plain one
        self.popular_share = popular_share    # fixed share of requests to r/popular; None = autotune
        self.target_rate = target_rate        # unique comments/s sent to the collector; 0 = unlimited
        self.buffer_seconds = buffer_seconds  # how many seconds of output are kept pre-fetched
        self._mtime = -1
        self.reload(first=True)

    def reload(self, first: bool = False) -> bool:
        try:
            st = self.path.stat()
        except OSError:
            return False
        if st.st_mtime_ns == self._mtime:
            return False
        self._mtime = st.st_mtime_ns
        try:
            d = yaml.safe_load(self.path.read_text()) or {}
            rate = float(d.get("target_rate", self.target_rate))
            buf = float(d.get("buffer_seconds", self.buffer_seconds))
            cs = int(d.get("chunk_size", self.chunk_size))
            pp = int(d.get("pages_per_chunk", self.pages_per_chunk))
            hs = int(d.get("hot_chunk_size", self.hot_chunk_size))
            hn = int(d.get("hot_subs", self.hot_subs))
            fw = float(d.get("fresh_window", self.fresh_window))
            pg = [str(x).upper() for x in (d.get("popular_geos", self.popular_geos) or [])]
            if not all(re.fullmatch("[A-Z]{2}", x) for x in pg):
                raise ValueError("popular_geos: two-letter country codes")
            ps = d.get("popular_share", self.popular_share)
            ps = None if ps is None else float(ps)
            if not (0 <= rate <= 100000 and 1 <= buf <= 300):
                raise ValueError("target_rate must be 0..100000, buffer_seconds 1..300")
            if not (1 <= cs <= 1000 and 1 <= hs <= 1000 and 0 <= hn <= 100000 and 5 <= fw <= 3600 and 1 <= pp <= 20 and (ps is None or 0 <= ps <= 1)):
                raise ValueError("chunk_size 1..1000, pages_per_chunk 1..20, popular_share 0..1")
        except Exception as e:  # noqa: BLE001
            log.warning("runtime.yaml ignored (%s), keeping target_rate=%g", e, self.target_rate)
            return False
        new = (rate, buf, cs, pp, ps, hs, hn, fw, pg)
        old = (self.target_rate, self.buffer_seconds, self.chunk_size, self.pages_per_chunk, self.popular_share,
               self.hot_chunk_size, self.hot_subs, self.fresh_window, self.popular_geos)
        if first or new != old:
            log.info("runtime: target_rate=%g/s buffer_seconds=%g chunk_size=%d hot_chunk_size=%d hot_subs=%d fresh_window=%g popular_geos=%s pages_per_chunk=%d popular_share=%s%s",
                     rate, buf, cs, hs, hn, fw, ','.join(pg) or '-', pp, ps, "" if first else " (reloaded)")
        changed = new != old
        (self.target_rate, self.buffer_seconds, self.chunk_size, self.pages_per_chunk, self.popular_share,
         self.hot_chunk_size, self.hot_subs, self.fresh_window, self.popular_geos) = new
        return changed

    async def watch(self, every: float = 2.0) -> None:
        while True:
            await asyncio.sleep(every)
            self.reload()
