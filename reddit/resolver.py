"""ParentResolver (PARENT_MODE=resolve): real parent of one comment via the light svc partial (~20 KB).

Slots = home IP and/or hub nodes, each paced by its own interval. 403/429 cools a slot down (exponential);
a 403 on a fresh session is retried once after a warm-up (thread page solves the JS challenge -> cookies).
resolve() never raises: ("ok", parent) | ("gone", None) no usable data | ("err", None) transient failure.
"""
from __future__ import annotations

import asyncio
import logging
import random
import re
import time

from .challenge import is_challenge, solve
from .thread import parent_from_partial, partial_url

log = logging.getLogger("resolver")

PARTIAL = "text/vnd.reddit.partial+html, text/html;q=0.9"
_URL = re.compile(r"/r/([^/]+)/comments/([0-9a-z]+)/")


class Slot:
    def __init__(self, client, interval: float, name: str, account: str | None = None, book=None) -> None:
        self.client, self.iv, self.name = client, interval, name
        self.account, self.book = account, book   # account slot: same node + cookies as the account's listing worker
        self.streak = 0                            # consecutive 403s
        self.at = 0.0            # next free time (reservation)
        self.cool_until = 0.0
        self.backoff = 30.0
        self.warmed = False

    def hurt(self) -> None:
        self.cool_until = time.monotonic() + self.backoff
        self.backoff = min(self.backoff * 2, 300.0)
        self.warmed = False      # session may have lost its cookies: warm up again after the rest

    def healthy(self) -> None:
        self.backoff = 30.0
        self.streak = 0

    def usable(self) -> bool:
        return self.book is None or self.book.is_active(self.account)

    def note_403(self, limit: int = 8) -> None:
        """Account slot: `limit` 403s in a row = account problem -> switch the account off."""
        self.streak += 1
        if self.account and self.book is not None and self.streak >= limit:
            self.book.disable(self.account, f"resolver HTTP 403 x{limit}")

    async def _fetch(self, url: str, accept: str | None) -> tuple[int, str]:
        r = await self.client.fetch(url, accept)
        st, text = r[0], r[1]
        if is_challenge(text):
            u2 = solve(text, url)
            if u2:
                await asyncio.sleep(0.5)
                r = await self.client.fetch(u2, accept)
                st, text = r[0], r[1]
        return st, text

    async def get(self, url: str, warm_url: str) -> tuple[int, str]:
        st, text = await self._fetch(url, PARTIAL)
        if st == 403 and not self.warmed:
            self.warmed = True
            await self._fetch(warm_url, None)   # thread page: solves the JS challenge, sets cookies
            st, text = await self._fetch(url, PARTIAL)
        return st, text


class ParentResolver:
    def __init__(self, slots: list[Slot], metrics, tries: int = 2) -> None:
        self.slots, self.m, self.tries = slots, metrics, tries

    async def _reserve(self) -> Slot | None:
        live = [s for s in self.slots if s.usable()]
        if not live:
            return None
        now = time.monotonic()
        slot = min(live, key=lambda s: max(s.at, s.cool_until))
        t = max(now, slot.at, slot.cool_until)
        slot.at = t + slot.iv * random.uniform(0.8, 1.2)
        if t > now:
            await asyncio.sleep(t - now)
        return slot

    async def resolve(self, item: dict) -> tuple[str, str | None]:
        m = _URL.search(item.get("url", ""))
        if not m or not self.slots:
            self.m.inc("res_gone")
            return "gone", None
        sub, post = m.groups()
        fn = item["external_id"]
        url, warm = partial_url(fn, sub), f"https://www.reddit.com/r/{sub}/comments/{post}/"
        for _ in range(self.tries):
            slot = await self._reserve()
            if slot is None:  # every slot belongs to a disabled account
                self.m.warn("res_noslot", "resolver: no usable slots (accounts disabled)", 60)
                await asyncio.sleep(1)
                continue
            try:
                st, text = await slot.get(url, warm)
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                self.m.inc("res_err")
                self.m.warn("res_exc", f"resolver fetch error: {type(e).__name__} ({slot.name})", 30)
                slot.hurt()  # dead/slow node: rest (30 s, doubling up to 5 min) instead of burning a request every interval
                continue
            if st == 200:
                slot.healthy()
                p = parent_from_partial(text, fn, post)
                if p:
                    self.m.inc("res_ok")
                    return "ok", p
                self.m.inc("res_gone")
                return "gone", None
            if st in (403, 429):
                self.m.inc("res_403" if st == 403 else "res_429")
                if st == 403:
                    slot.note_403()
                self.m.warn("res_http", f"resolver HTTP {st} ({slot.name}): slot rests {slot.backoff:.0f}s", 30)
                slot.hurt()
            else:
                self.m.inc("res_err")
        return "err", None

    async def close(self) -> None:
        for s in self.slots:
            try:
                await s.client.close()
            except Exception:  # noqa: BLE001
                pass


def build_resolver(s, metrics, vpn, book=None, cookies=None, nodes_src=None) -> ParentResolver:
    from .http_client import HttpClient, NodeClient
    slots: list[Slot] = []
    src = nodes_src if nodes_src is not None else vpn
    if book is not None and src is not None and s.resolve_account_interval > 0 and book.names():
        ports = {k: (name, port) for k, name, port in src.node_ports()}
        book.assign(list(ports))   # same order/idempotent as NodePool: bindings exist before the pool starts
        for acc in book.active():
            hit = ports.get(book.node_of(acc) or "")
            if hit:   # the account's own node, session and cookies: the same identity as its listing worker
                slots.append(Slot(NodeClient(hit[1], s.node_profiles[:1], min(s.connect_timeout, 5.0), s.resolve_timeout,
                                             book.cookies(acc)), s.resolve_account_interval, acc[:20], acc, book))
    if s.resolve_interval > 0 and not slots:   # anonymous home IP only when there are no account slots
        slots.append(Slot(HttpClient(min(s.connect_timeout, 5.0), s.resolve_timeout, cookies), s.resolve_interval, "home"))
    if s.resolve_nodes > 0 and vpn is not None:
        for _, name, port in vpn.node_ports()[: s.resolve_nodes]:
            slots.append(Slot(NodeClient(port, s.node_profiles, min(s.connect_timeout, 5.0), s.resolve_timeout),
                              s.resolve_node_interval, str(name)[:20]))
    if not slots:
        log.warning("resolver has no slots: RESOLVE_INTERVAL=0 and no nodes -> nothing will be sent")
    return ParentResolver(slots, metrics)
