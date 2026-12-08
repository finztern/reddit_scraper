"""Yield by source: which comments survived url-check (new to Exorde), per popular / per sub."""
from __future__ import annotations

from .scheduler import _SUB_RE, TargetPicker, geo_of


class YieldTracker:
    CAP = 200000

    def __init__(self, m, picker: TargetPicker) -> None:
        self.m, self.picker = m, picker
        self._src: dict[str, str] = {}   # external_id -> "" (popular) | sub name | chunk key
        self._sub: dict[str, str] = {}   # external_id -> its own subreddit

    def tag(self, external_id: str, url: str, sub: str = "") -> None:
        if len(self._src) > self.CAP:
            self._src.clear()
            self._sub.clear()
        if sub:
            self._sub[external_id] = sub
        if TargetPicker.is_popular(url):
            g = geo_of(url)
            self._src[external_id] = f"~{g}" if g else ""
        else:
            mt = _SUB_RE.search(url)
            if mt:
                self._src[external_id] = mt.group(1)

    def checked(self, items: list[dict], fresh_ids: set[str]) -> None:
        per: dict[str, int] = {}
        bysub: dict[str, dict[str, int]] = {}
        for i in items:
            src = self._src.pop(i["external_id"], None)
            sub = self._sub.pop(i["external_id"], "")
            if src is None or i["external_id"] not in fresh_ids:
                continue
            if src == "" or src.startswith("~"):
                self.m.inc("pop_fresh")
                self.m.inc("gf_" + (src[1:] or "ALL"))
            else:
                self.m.inc("sub_fresh")
                per[src] = per.get(src, 0) + 1
                if sub:
                    d = bysub.setdefault(src, {})
                    d[sub] = d.get(sub, 0) + 1
        for s, k in per.items():
            self.picker.note_sub(s, k)
        for s, d in bysub.items():
            self.picker.note_chunk(s, d)
