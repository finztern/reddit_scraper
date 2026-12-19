import json

from reddit import session_store as ss
from reddit.http_client import HttpClient, NodeClient


def test_roundtrip_and_filter(tmp_path):
    rows = [{"name": "reddit_session", "value": "v", "domain": ".reddit.com"}, {"name": "x", "value": "1", "domain": ".other.com"}]
    p = ss.cookie_path(tmp_path, "a1")
    ss.atomic_write(p, ss.only_reddit(rows))
    assert ss.load(p) == {"reddit_session": "v"} and (p.stat().st_mode & 0o777) == 0o600
    assert ss.load(tmp_path / "none.json") == {}
    p.write_text("not json")
    assert ss.load(p) == {}


def test_creds(tmp_path):
    f = tmp_path / "c.yaml"
    f.write_text("accounts:\n  a1: {username: u, password: p}\n")
    assert ss.load_creds(f, "a1")["username"] == "u"
    try:
        ss.load_creds(f, "zz")
        raise AssertionError
    except KeyError:
        pass


def test_clients_accept_cookies():
    import asyncio

    async def go():
        c = HttpClient(cookies={"a": "1"})
        n = NodeClient("http://1.1.1.1:1", ["chrome"], cookies={"a": "1"})
        await c.close(); await n.close()
    asyncio.run(go())
