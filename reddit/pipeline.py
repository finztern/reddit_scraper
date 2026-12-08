"""Page handler: parse -> filter -> rate cap -> SeenCache claim -> sender."""
from __future__ import annotations

from . import filters, mapper, parser
from .scheduler import TargetPicker, geo_of


class PageResult(int):
    """Comment count of a page; `.new` = how many were new to us (drives the pagination gate)."""

    new: int = 0


def make_on_page(s, m, seen, sender, parent_mode: str, bucket=None, demand=None, picker=None, tracker=None):
    async def on_page(text: str, url: str = "") -> int:
        raws = parser.parse(text)
        n = len(raws)
        pop = TargetPicker.is_popular(url)
        m.inc("pop_req" if pop else "sub_req")
        if pop:
            m.inc("gr_" + (geo_of(url) or "ALL"))
        m.inc("comments", n)
        if pop and picker:
            picker.pop_result(n)
        if not n:
            return 0
        if pop and picker:
            picker.observe([r.subreddit for r in raws])
        m.inc("pages_cmt")
        collected = mapper.utc_now_str()
        if picker is not None and picker.paginate(url):   # chunk page 1: measure per-sub activity
            picker.observe_chunk(url, raws, collected)
        dups = new = 0
        for raw in raws:
            if seen.has(raw.fullname):  # cheap early exit: most comments repeat between nodes
                dups += 1
                m.inc("dup")
                m.drop("dup")
                continue
            if not raw.body_html.strip():  # skip HTML->text for empty bodies
                m.drop("empty")
                continue
            content = mapper.build_content(raw.body_html)
            reason = filters.reject_reason(raw.author, content, s.min_text_len)
            if reason:
                m.drop(reason)
                continue
            if bucket and not bucket.take():  # before claim: a dropped item stays collectable
                m.drop("rate_cap")
                continue
            if not seen.claim(raw.fullname):
                dups += 1
                m.inc("dup")
                m.drop("dup")
                continue
            m.inc("unique")
            new += 1
            if tracker:
                tracker.tag(raw.fullname, url, raw.subreddit)
            await sender.submit(mapper.to_item(raw, content, collected, parent_mode))
        if demand:
            demand.note_new(new)
        if picker and not tracker:  # no url-check: pre-check count is the best estimate
            picker.note(url, new)
        if not tracker:
            m.inc("pop_fresh" if pop else "sub_fresh", new)
        sat = n >= 90 and dups == 0
        if sat:
            m.inc("pages_sat")
        if not pop:
            m.inc("sub_cmt", n)
            m.inc("sub_dup", dups)
        if pop:
            m.inc("pop_pages")
            m.inc("pop_cmt", n)
            m.inc("pop_dup", dups)
            if sat:
                m.inc("pop_sat")
        res = PageResult(n)
        res.new = new + 0
        return res

    return on_page
