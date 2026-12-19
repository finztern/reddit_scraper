import asyncio

from reddit.accounts import AccountBook
from reddit.metrics import Metrics
from reddit.resolver import ParentResolver, Slot
from reddit import session_store as ss
from tests.test_resolver import ITEM, FakeClient, tag


def test_account_slot_disabled_after_403s_and_skipped(tmp_path):
    async def go():
        ss.atomic_write(ss.cookie_path(tmp_path, "a1"), [{"name": "reddit_session", "value": "v", "domain": ".reddit.com"}])
        book = AccountBook(tmp_path)
        s = Slot(FakeClient([(403, "x")]), 0.0, "a1", "a1", book)
        s.warmed = True
        r = ParentResolver([s], Metrics(), tries=1)
        for _ in range(8):
            s.at = s.cool_until = 0.0
            await asyncio.wait_for(r.resolve(ITEM), 2)
        assert book.active() == []                         # 8 x 403 in a row -> account off
        assert await asyncio.wait_for(r.resolve(ITEM), 3) == ("err", None) and not s.usable()
    asyncio.run(go())


def test_ok_resets_streak(tmp_path):
    async def go():
        book = AccountBook(tmp_path)
        s = Slot(FakeClient([(200, tag("c2"))]), 0.0, "a", "a", book)
        s.streak = 5
        assert await ParentResolver([s], Metrics()).resolve(ITEM) == ("ok", "t3_p1") and s.streak == 0
    asyncio.run(go())
