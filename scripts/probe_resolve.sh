#!/usr/bin/env bash
# Measure parent resolution: take fresh comments from the popular feed, fetch each post's svc thread page ONCE,
# report how many feed comments are found on it WITH a derivable parent. Usage: scripts/probe_resolve.sh  (N=8 posts, VIA=node)
set -euo pipefail
cd "$(dirname "$0")/.."
docker compose run --rm -T -e VIA="${VIA:-direct}" -e PACE="${PACE:-2}" -e N="${N:-8}" parser python - <<'PY'
import asyncio, json, os, sys, time
from collections import defaultdict
sys.path.insert(0, "/app")
from reddit.http_client import HttpClient, NodeClient
from reddit.challenge import solve, is_challenge
from reddit.parser import parse
from reddit.thread import parse_parents, parse_tags, svc_url

VIA, PACE, N = os.environ["VIA"], float(os.environ["PACE"]), int(os.environ["N"])


async def make():
    if VIA == "node":
        d = json.load(open("/hub/nodes.json"))
        a = sorted((n for n in d["nodes"] if n.get("alive")), key=lambda n: n.get("latency_ms") or 1e9)
        return NodeClient(a[0]["port"], ["safari", "chrome"])
    return HttpClient()


async def main():
    c = await make()

    async def get(u):
        r = await asyncio.wait_for(c.fetch(u), 40)
        st, h = r[0], r[1]
        if is_challenge(h):
            u2 = solve(h, u)
            if not u2:
                return "CHALLENGE?", h
            await asyncio.sleep(1)
            r = await asyncio.wait_for(c.fetch(u2), 40)
            st, h = r[0], r[1]
        return st, h

    st, t = await get("https://www.reddit.com/r/popular/comments/?limit=100")
    raws = parse(t)
    if not raws:
        print("feed empty", st); return
    by_post = defaultdict(list)
    for r in raws:
        if r.post_id:
            by_post[(r.subreddit, r.post_id)].append(r)
    posts = sorted(by_post.items(), key=lambda kv: -len(kv[1]))[:N]
    print(f"feed: {len(raws)} comments, {len(by_post)} posts; probing top {len(posts)} posts")
    print(f"{'post':<9}{'st':>5}{'KB':>5}{'sec':>5}{'page':>5}{'feed':>5}{'found':>6}{'withparent':>11}{'mismatch':>9}")
    tf = tw = tp = 0
    ex = None
    for (sub, post), rs in posts:
        t0 = time.monotonic()
        try:
            s, h = await get(svc_url(sub, post))
        except Exception as e:  # noqa: BLE001
            print(f"{post:<9} ERR {type(e).__name__}"); continue
        dt = time.monotonic() - t0
        tags = parse_parents(h)
        par, bad = tags
        ids = {a.get("thingId") for a in parse_tags(h)}
        found = sum(1 for r in rs if r.fullname in ids)
        wp = sum(1 for r in rs if r.fullname in par)
        tf += len(rs); tw += found; tp += wp
        print(f"{post:<9}{str(s):>5}{len(h)//1024:>5}{dt:>5.1f}{len(ids):>5}{len(rs):>5}{found:>6}{wp:>11}{bad:>9}", flush=True)
        if ex is None:
            for a in parse_tags(h):
                if a.get("depth", "0") != "0":
                    ex = {k: a.get(k) for k in ("thingId", "depth", "comment-position", "comment-parent-positions", "parent-permalink")}
                    break
        await asyncio.sleep(PACE)
    print(f"\nTOTAL feed={tf} found_on_page={tw} ({100*tw/max(tf,1):.0f}%) with_parent={tp} ({100*tp/max(tf,1):.0f}%)")
    print("depth>0 example:", ex)
    await c.close()


asyncio.run(main())
PY
