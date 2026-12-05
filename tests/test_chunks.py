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


def test_yield_prefers_productive_chunk(tmp_path):
    p, _, _ = _plan(tmp_path, ["aa1", "aa2", "bb1", "bb2"], size=2)
    counts = {"aa1+aa2": 0, "bb1+bb2": 0}
    for i in range(60):
        key = _next(p).split("/r/")[1].split("/")[0]
        counts[key] += 1
        p.note(key, 80 if key == "aa1+aa2" else 0)
    assert counts["aa1+aa2"] > 2 * counts["bb1+bb2"] and counts["bb1+bb2"] >= 1
    assert p.owns("aa1+aa2") and p.top_rates().startswith("1/2:aa1+1:")
