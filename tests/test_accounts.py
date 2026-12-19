import asyncio
import os
import time

from reddit import session_store as ss
from reddit.accounts import AccountBook
from tests.test_nodes import FULL, FakeClient, mk_pool


def _cookie(d, name):
    ss.atomic_write(ss.cookie_path(d, name), [{"name": "reddit_session", "value": name, "domain": ".reddit.com"}])


def test_bind_sticky_distinct_and_disable_reenable(tmp_path):
    _cookie(tmp_path, "a1"); _cookie(tmp_path, "a2")
    b = AccountBook(tmp_path)
    assert b.assign(["n1", "n2", "n3"]) == {"n1": "a1", "n2": "a2"}
    assert AccountBook(tmp_path).assign(["n3", "n2", "n1"]) == {"n1": "a1", "n2": "a2"}   # sticky across restart
    assert AccountBook(tmp_path).assign(["n2", "n3"]) == {"n2": "a2", "n3": "a1"}          # n1 gone -> rebind
    b.disable("a2", "x")
    assert b.active() == ["a1"] and b.names() == ["a1", "a2"]
    t = time.time() + 5
    os.utime(ss.cookie_path(tmp_path, "a2"), (t, t))                                       # fresh login
    assert b.active() == ["a1", "a2"]
    assert AccountBook(tmp_path / "none").names() == []


def test_more_accounts_than_nodes(tmp_path):
    for n in ("a1", "a2", "a3"):
        _cookie(tmp_path, n)
    assert len(AccountBook(tmp_path).assign(["n1", "n2"])) == 2


def test_pool_account_per_node_and_disable(tmp_path):
    async def go():
        _cookie(tmp_path, "a1"); _cookie(tmp_path, "a2")

        class C(FakeClient):
            def set_cookies(self, c):
                self.cookies = c

        good, bad, spare = C([(200, FULL)]), C([(403, "x")]), C([(200, FULL)])
        pool, m, _ = mk_pool({1: good, 2: bad, 3: spare})
        pool.book = AccountBook(tmp_path)
        pool.sync_nodes()
        pool._start_accounts()
        for _ in range(3000):
            await asyncio.sleep(0)
            if "a2" not in pool.book.active():
                break
        assert good.cookies == {"reddit_session": "a1"} and bad.cookies == {"reddit_session": "a2"}
        assert pool.book.active() == ["a1"] and m.c["account_disabled"] == 1
        assert spare.calls == 0                                   # nodes without account are not polled
        assert pool.nodes["k1"].active
        pool.stop.set()
        await asyncio.gather(*(n.task for n in pool.nodes.values() if n.task), return_exceptions=True)
    asyncio.run(go())
