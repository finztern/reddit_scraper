"""Thread comments (/svc/shreddit/comments/...) -> {comment fullname: real parent fullname}.

depth 0  -> parent is the post (postId, t3_...)
depth >0 -> parent from `parent-permalink` (/comment/<id>/), cross-checked with comment-parent-positions.
A comment whose parent cannot be derived is simply absent from the result (never guessed).
"""
from __future__ import annotations

import html as _html
import json
import re

_TAG = re.compile(r'<shreddit-comment\b((?:[^>"\']|"[^"]*"|\'[^\']*\')*)>')
_ATTR = re.compile(r'([A-Za-z][\w-]*)="([^"]*)"')
_CID = re.compile(r"/comment/([0-9a-z]+)/")


def svc_url(sub: str, post_id: str, sort: str = "new") -> str:
    return f"https://www.reddit.com/svc/shreddit/comments/r/{sub}/t3_{post_id}?sort={sort}"


def parse_tags(page: str) -> list[dict[str, str]]:
    return [{k: _html.unescape(v) for k, v in _ATTR.findall(m.group(1))} for m in _TAG.finditer(page)]


def _positions(a: dict[str, str]) -> list[int]:
    try:
        v = json.loads(a.get("comment-parent-positions", "[]"))
        return [int(x) for x in v]
    except (ValueError, TypeError):
        return []


def parse_parents(page: str) -> tuple[dict[str, str], int]:
    """-> ({t1_id: parent fullname}, mismatches between permalink- and position-derived parent)."""
    tags = parse_tags(page)
    by_pos = {a["comment-position"]: a["thingId"] for a in tags if a.get("thingId") and a.get("comment-position")}
    out: dict[str, str] = {}
    bad = 0
    for a in tags:
        tid = a.get("thingId", "")
        if not tid.startswith("t1_"):
            continue
        try:
            depth = int(a.get("depth", ""))
        except ValueError:
            continue
        if depth == 0:
            post = a.get("postId", "")
            if post.startswith("t3_"):
                out[tid] = post
            continue
        via_link = None
        m = _CID.search(a.get("parent-permalink", ""))
        if m:
            via_link = "t1_" + m.group(1)
        ps = _positions(a)
        via_pos = by_pos.get(str(ps[-1])) if ps else None
        if via_link and via_pos and via_link != via_pos:
            bad += 1
            continue  # disagreement: do not guess
        p = via_link or via_pos
        if p and p != tid:
            out[tid] = p
    return out, bad


def partial_url(fullname: str, sub: str) -> str:
    """Light single-comment partial (~20 KB; fetch with Accept: text/vnd.reddit.partial+html)."""
    return f"https://www.reddit.com/svc/shreddit/comment/{fullname}?depth=0&subredditName={sub}"


def parent_from_partial(page: str, fullname: str, post_id: str) -> str | None:
    """Real parent of `fullname`: parent-permalink -> t1_<id>, no parent-permalink -> its post (t3_).
    None when the comment tag is missing or belongs to another post (never guessed). `depth` is NOT trusted."""
    for a in parse_tags(page):
        if a.get("thingId") != fullname:
            continue
        post = a.get("postId", "")
        if post != f"t3_{post_id}":
            return None
        pp = a.get("parent-permalink", "")
        if not pp:
            return post
        m = _CID.search(pp)
        if not m or f"/comments/{post_id}/" not in pp or "t1_" + m.group(1) == fullname:
            return None
        return "t1_" + m.group(1)
    return None
