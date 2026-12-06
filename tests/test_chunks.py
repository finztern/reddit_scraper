import asyncio
import os
import time

from reddit.chunks import ChunkPlan, last_t1, page_url, parse_subs
from reddit.runtime import RuntimeConfig
from reddit.scheduler import POPULAR_URL, TargetPicker


CLK = [1000.0]


def _plan(tmp_path, subs, size=250):
    f = tmp_path / "subs_priority.txt"
    f.write_text("\n".join(subs))
    rt = RuntimeConfig(tmp_path / "none.yaml", 0, 5, chunk_size=size)
    CLK[0] = 1000.0
    return ChunkPlan(f, rt, now=lambda: CLK[0]), f, rt


def _next(p):
    CLK[0] += 5.0
    return p.next_url()


def test_parse_subs():
    assert parse_subs("# c\nr/AskReddit\nnews, Funny # x\naskreddit\nbad!name\n") == ["AskReddit", "news", "Funny"]


def test_balanced_rotation(tmp_path):
    subs = [f"sub{i:03d}" for i in range(300)]
    p, _, _ = _plan(tmp_path, subs)
    assert p.active() and p.chunk_count() == 2
    urls = [_next(p) for _ in range(4)]
    assert urls[0] == urls[2] and urls[1] == urls[3] and urls[0] != urls[1]
    got = [x for u in urls[:2] for x in u.split("/r/")[1].split("/")[0].split("+")]
    assert got == subs and urls[0].endswith("/comments/?limit=100")


def test_chunk_size_hot(tmp_path):
    p, _, rt = _plan(tmp_path, [f"s{i:03d}" for i in range(10)], size=4)
    assert p.active() and p.chunk_count() == 3
    rt.chunk_size = 100
    assert p.chunk_count() == 1 and len(_next(p).split("/r/")[1].split("/")[0].split("+")) == 10


def test_file_hot_reload(tmp_path):
    p, f, _ = _plan(tmp_path, ["aaa"])
    assert p.active() and p.subs == ["aaa"]
    f.write_text("bbb\nccc\n")
    os.utime(f, ns=(time.time_ns() + 10**9,) * 2)
    CLK[0] += 5
    assert p.active() and p.subs == ["bbb", "ccc"]
    f.write_text("# empty\n")
    os.utime(f, ns=(time.time_ns() + 2 * 10**9,) * 2)
    CLK[0] += 5
    assert not p.active()


def test_cursor_helpers():
    pg = 'x data-fullname="t1_aaa" y data-fullname="t1_bbb1" z'
    assert last_t1(pg) == "t1_bbb1" and last_t1("none") is None
    assert page_url("u?limit=100", "t1_b") == "u?limit=100&after=t1_b" and page_url("u", None) == "u"


def test_picker_modes(tmp_path):
    p, _, rt = _plan(tmp_path, ["aaa", "bbb"])
    rt.popular_share = 0.0
    pk = TargetPicker(["old"], 3)
    pk.rt, pk.chunks = rt, p
    u = pk.pick_share(0.9)                       # runtime popular_share overrides the argument
    assert "/r/aaa+bbb/" in u and pk.paginate(u) and not pk.paginate(POPULAR_URL) and not pk.paginate(u + "&after=t1_x")
    rt.popular_share = 1.0
    assert pk.pick_share(0.0) == POPULAR_URL
    rt.popular_share = None
    assert pk.pages() == 2
    pk.chunks = None
    assert not pk.paginate(u)


def test_runtime_new_keys(tmp_path):
    f = tmp_path / "r.yaml"
    f.write_text("chunk_size: 300\npages_per_chunk: 3\npopular_share: null\n")
    rt = RuntimeConfig(f, 0, 5)
    assert (rt.chunk_size, rt.pages_per_chunk, rt.popular_share) == (300, 3, None)
    f.write_text("chunk_size: 0\n")
    os.utime(f, ns=(time.time_ns() + 10**9,) * 2)
    assert not rt.reload() and rt.chunk_size == 300


def _members(url):
    return url.split("/r/")[1].split("/")[0].split("+")


def test_yield_prefers_productive_subs(tmp_path):
    p, _, _ = _plan(tmp_path, ["aa1", "aa2", "bb1", "bb2"], size=2)
    counts = {"aa": 0, "bb": 0}
    for _ in range(80):
        url = _next(p)
        mem = _members(url)
        key = "aa" if mem[0].startswith("aa") else "bb"
        counts[key] += 1
        p.note("+".join(mem), {m: 40 for m in mem} if key == "aa" else {})
    assert counts["aa"] > 2 * counts["bb"] and counts["bb"] >= 1
    assert p.rate["aa1"] > p.rate["bb1"]


def test_hot_tier_layout(tmp_path):
    p, _, rt = _plan(tmp_path, [f"s{i}" for i in range(8)], size=8)
    rt.hot_chunk_size = 2
    p.rate = {"s3": 1.0, "s5": 0.5, "s1": 0.001}
    assert p.active()
    p.relayout()
    assert p.chunk_count() == 2 and p._chunks[0] == ["s3", "s5"] and len(p._chunks[1]) == 6
    assert "s3" not in p._chunks[1] and "s1" in p._chunks[1]
    rt.hot_chunk_size = 1
    assert p.chunk_count() == 3


def test_state_roundtrip(tmp_path):
    p, f, rt = _plan(tmp_path, ["aaa", "bbb"])
    p.state_path = tmp_path / "chunk_state.json"
    assert p.active()
    p.rate = {"aaa": 0.3, "gone": 9.0}
    p.save_state()
    q = ChunkPlan(f, rt, now=lambda: CLK[0], state_path=p.state_path)
    assert q.rate == {"aaa": 0.3}                         # subs no longer listed are pruned


def test_seen_cache_persist(tmp_path):
    from reddit.seen_cache import SeenCache
    c = SeenCache(100)
    c.claim("a"); c.confirm("a"); c.claim("b")             # b stays an unconfirmed claim
    path = str(tmp_path / "seen.json")
    SeenCache.write(path, c.snapshot())
    d = SeenCache(100)
    assert d.load(path) == 1 and d.has("a") and not d.has("b")
    assert SeenCache(100).load(str(tmp_path / "none.json")) == 0


def test_hot_subs_cap_and_gate(tmp_path):
    from reddit.chunks import worth_next
    from reddit.pipeline import PageResult
    p, _, rt = _plan(tmp_path, [f"s{i}" for i in range(6)], size=6)
    rt.hot_chunk_size, rt.hot_subs = 5, 2
    p.rate = {"s0": 0.5, "s1": 0.4, "s2": 0.3, "s3": 0.0001}
    assert p.active() and p.chunk_count() == 2 and p._chunks[0] == ["s0", "s1"] and p._hot == 2
    r = PageResult(100)
    r.new = 60
    assert worth_next(r) and worth_next(100) and not worth_next(_res(100, 10))


def _res(n, new):
    from reddit.pipeline import PageResult
    r = PageResult(n)
    r.new = new
    return r
