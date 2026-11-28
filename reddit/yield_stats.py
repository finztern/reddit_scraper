"""Yield by source: which comments survived url-check (new to Exorde), per popular / per sub."""
from __future__ import annotations

from .scheduler import _SUB_RE, TargetPicker


class YieldTracker:
    CAP = 200000

    def __init__(self, m, picker: TargetPicker) -> None:
        self.m, self.picker = m, picker
        self._src: dict[str, str] = {}   # external_id -> "" (popular) | sub name

    def tag(self, external_id: str, url: str) -> None:
        if len(self._src) > self.CAP:
            self._src.clear()
        if TargetPicker.is_popular(url):
            self._src[external_id] = ""
        else:
            mt = _SUB_RE.search(url)
            if mt:
                self._src[external_id] = mt.group(1)

    def checked(self, items: list[dict], fresh_ids: set[str]) -> None:
        per: dict[str, int] = {}
        for i in items:
            src = self._src.pop(i["external_id"], None)
            if src is None or i["external_id"] not in fresh_ids:
                continue
            if src == "":
                self.m.inc("pop_fresh")
            else:
                self.m.inc("sub_fresh")
                per[src] = per.get(src, 0) + 1
        for s, k in per.items():
            self.picker.note_sub(s, k)
