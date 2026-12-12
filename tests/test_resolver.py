import asyncio

from reddit.metrics import Metrics
from reddit.resolver import ParentResolver, Slot
from reddit.thread import parent_from_partial


def tag(tid, post="t3_p1", pp=""):
    extra = f' parent-permalink="/r/a/comments/p1/comment/{pp}/"' if pp else ""
    return f'<shreddit-comment author="u" thingId="t1_{tid}" depth="0" postId="{post}"{extra} score="1"></shreddit-comment>'


def test_parent_from_partial():
    page = tag("other", pp="zzz") + tag("c1") + tag("c2", pp="c1")
    assert parent_from_partial(page, "t1_c1", "p1") == "t3_p1"        # no parent-permalink -> post
    assert parent_from_partial(page, "t1_c2", "p1") == "t1_c1"        # reply -> parent comment
    assert parent_from_partial(page, "t1_nope", "p1") is None          # tag missing
    assert parent_from_partial(tag("c1", post="t3_x"), "t1_c1", "p1") is None   # foreign post


class FakeClient:
    def __init__(self, script):
        self.script, self.calls = list(script), []

    async def fetch(self, url, accept=None):
        self.calls.append(url)
        r = self.script[min(len(self.calls) - 1, len(self.script) - 1)]
        return r[0], r[1], len(r[1])

    async def close(self):
        pass


ITEM = {"external_id": "t1_c2", "url": "https://www.reddit.com/r/a/comments/p1/slug/c2/"}


def test_resolve_ok_gone_and_warmup():
    async def go():
        m = Metrics()
        c = FakeClient([(200, tag("c2", pp="c1"))])
        r = ParentResolver([Slot(c, 0.0, "t")], m)
        assert await r.resolve(ITEM) == ("ok", "t1_c1")
        assert "Accept" not in c.calls[0] and "svc/shreddit/comment/t1_c2" in c.calls[0]
        c2 = FakeClient([(403, "x"), (200, "warm"), (200, tag("c2"))])   # cold session: 403 -> warm-up -> ok
        r = ParentResolver([Slot(c2, 0.0, "t")], m)
        assert await r.resolve(ITEM) == ("ok", "t3_p1") and len(c2.calls) == 3
        r = ParentResolver([Slot(FakeClient([(200, "<html></html>")]), 0.0, "t")], m)
        assert await r.resolve(ITEM) == ("gone", None)
        assert m.c["res_ok"] == 2 and m.c["res_gone"] == 1
    asyncio.run(go())


def test_403_cools_slot_and_error_state():
    async def go():
        m = Metrics()
        s = Slot(FakeClient([(403, "x")]), 0.0, "t")
        s.warmed = True
        r = ParentResolver([s], m, tries=1)
        s.at = s.cool_until = 0.0
        out = await asyncio.wait_for(r.resolve(ITEM), 2)
        assert out == ("err", None) and m.c["res_403"] == 1 and s.cool_until > 0 and not s.warmed
    asyncio.run(go())


def test_exception_rests_slot_and_retries_other():
    async def go():
        class Boom:
            async def fetch(self, url, accept=None):
                raise TimeoutError("x")

            async def close(self):
                pass

        m = Metrics()
        bad, good = Slot(Boom(), 0.0, "bad"), Slot(FakeClient([(200, tag("c2"))]), 0.0, "good")
        good.at = 1e12 if False else 0.0
        r = ParentResolver([bad, good], m)
        out = await asyncio.wait_for(r.resolve(ITEM), 2)
        assert out == ("ok", "t3_p1") and bad.cool_until > 0 and m.c["res_err"] == 1
    asyncio.run(go())
