from reddit.thread import parse_parents, svc_url


def _c(tid, depth, pos, ppos="[]", pp="", post="t3_p1"):
    extra = f' parent-permalink="/r/a/comments/p1/comment/{pp}/"' if pp else ""
    return (f'<shreddit-comment author="u" thingId="t1_{tid}" depth="{depth}" comment-position="{pos}" '
            f'comment-parent-positions="{ppos}" permalink="/r/a/comments/p1/comment/{tid}/" postId="{post}"{extra} score="1">')


def test_parents():
    page = (_c("a", 0, 0) + _c("b", 1, 1, "[0]", "a") + _c("c", 2, 2, "[0, 1]", "b") + "</shreddit-comment>" * 2
            + "</shreddit-comment>" + _c("d", 0, 3) + "</shreddit-comment>")
    got, bad = parse_parents(page)
    assert got == {"t1_a": "t3_p1", "t1_b": "t1_a", "t1_c": "t1_b", "t1_d": "t3_p1"} and bad == 0


def test_unresolved_and_mismatch():
    page = _c("x", 1, 5) + _c("y", 1, 6, "[0]", "zzz") + _c("a", 0, 0)       # x: no info; y: permalink != position parent
    got, bad = parse_parents(page)
    assert got == {"t1_a": "t3_p1"} and bad == 1
    assert svc_url("AskReddit", "1yi0ivg") == "https://www.reddit.com/svc/shreddit/comments/r/AskReddit/t3_1yi0ivg?sort=new"
