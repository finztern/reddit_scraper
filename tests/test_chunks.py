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


def test_activity_drives_selection_and_hot_tier(tmp_path):
    p, _, rt = _plan(tmp_path, ["aa1", "aa2", "bb1", "bb2"], size=2)
    rt.hot_chunk_size = 2
    counts = {"aa": 0, "bb": 0}
    for _ in range(60):
        url = _next(p)
        mem = url.split("/r/")[1].split("/")[0].split("+")
        counts["aa" if mem[0].startswith("aa") else "bb"] += 1
        p.observe("+".join(mem), {m: 60 for m in mem if m.startswith("aa")}, 120.0)   # aa: 0.5/s each, bb: dead
    assert p.act["aa1"] > 0.3 and p.act["bb1"] < 0.01
    assert counts["aa"] > 2 * counts["bb"] and counts["bb"] >= 1
    p.relayout()
    assert p.chunk_count() == 2 and sorted(p._chunks[0]) == ["aa1", "aa2"] and p._hot == 2
    assert p.owns("+".join(p._chunks[0])) and p.top_rates().startswith("2hot/4known:")


def test_page_activity_window():
    from reddit.chunks import page_activity
    from reddit.models import RawComment

    def rc(sub, t):
        return RawComment("t1_x", sub, "u", "/r/a/comments/1/s/x/", t, 1, "b")

    raws = [rc("a", "2026-12-06T10:00:50Z"), rc("b", "2026-12-06T10:00:10Z"), rc("a", "2026-12-06T10:00:00Z")]
    counts, window = page_activity(raws, "2026-12-06T10:02:00Z")
    assert counts == {"a": 2, "b": 1} and window == 120.0


def test_hot_subs_cap(tmp_path):
    p, _, rt = _plan(tmp_path, [f"s{i}" for i in range(6)], size=6)
    rt.hot_chunk_size, rt.hot_subs = 5, 2
    p.act = {"s0": 0.5, "s1": 0.4, "s2": 0.3, "s3": 0.0001}
    assert p.active() and p.chunk_count() == 2 and p._chunks[0] == ["s0", "s1"] and p._hot == 2


def test_state_roundtrip(tmp_path):
    p, f, rt = _plan(tmp_path, ["aaa", "bbb"])
    p.state_path = tmp_path / "chunk_state.json"
    assert p.active()
    p.act = {"aaa": 0.3, "gone": 9.0}
    p.save_state()
    q = ChunkPlan(f, rt, now=lambda: CLK[0], state_path=p.state_path)
    assert q.act == {"aaa": 0.3}                           # subs no longer listed are pruned


def test_pagination_gate():
    from reddit.chunks import worth_next
    from reddit.pipeline import PageResult
    r = PageResult(100)
    r.new = 60
    q = PageResult(100)
    q.new = 10
    assert worth_next(r) and worth_next(100) and not worth_next(q)


def test_seen_cache_persist(tmp_path):
    from reddit.seen_cache import SeenCache
    c = SeenCache(100)
    c.claim("a"); c.confirm("a"); c.claim("b")             # b stays an unconfirmed claim
    path = str(tmp_path / "seen.json")
    SeenCache.write(path, c.snapshot())
    d = SeenCache(100)
    assert d.load(path) == 1 and d.has("a") and not d.has("b")
    assert SeenCache(100).load(str(tmp_path / "none.json")) == 0


def test_popular_geo_rotation_and_yield(tmp_path):
    from reddit.metrics import Metrics
    from reddit.scheduler import POPULAR_URL, TargetPicker, geo_of
    from reddit.yield_stats import YieldTracker
    rt = RuntimeConfig(tmp_path / "none.yaml", 0, 5, popular_geos=["gb", "DE"])
    rt.popular_geos = ["GB", "DE"]
    rt.popular_share = 1.0
    pk = TargetPicker(["x"], 3)
    pk.rt = rt
    urls = [pk.pick_share(0.0) for _ in range(6)]
    assert [geo_of(u) for u in urls] == ["GB", "DE", "", "GB", "DE", ""] and all(TargetPicker.is_popular(u) for u in urls)
    assert urls[2] == POPULAR_URL
    m = Metrics()
    yt = YieldTracker(m, pk)
    yt.tag("t1_a", urls[0]); yt.tag("t1_b", urls[2])
    yt.checked([{"external_id": "t1_a"}, {"external_id": "t1_b"}], {"t1_a"})
    assert m.c["gf_GB"] == 1 and m.c["gf_ALL"] == 0 and m.c["pop_fresh"] == 1


def test_runtime_popular_geos(tmp_path):
    f = tmp_path / "r.yaml"
    f.write_text("popular_geos: [gb, De]\n")
    assert RuntimeConfig(f, 0, 5).popular_geos == ["GB", "DE"]
    f.write_text("popular_geos: [USA]\n")
    import os, time
    os.utime(f, ns=(time.time_ns() + 10**9,) * 2)
    rt = RuntimeConfig(tmp_path / "none.yaml", 0, 5, popular_geos=["GB"])
    rt.path = f
    assert not rt.reload() and rt.popular_geos == ["GB"]
