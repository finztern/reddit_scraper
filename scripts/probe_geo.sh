#!/usr/bin/env bash
# 1) how many seconds one popular page (100 comments) covers: new ids in a 2nd fetch after gap g
# 2) does geo_filter give a DIFFERENT comment stream: geo page is sandwiched between two plain popular fetches;
#    unique = ids of the geo page found in neither plain page (new stream if close to 100)
# Usage: scripts/probe_geo.sh      # home IP, ~2 min.  VIA=node uses the fastest hub node
set -euo pipefail
cd "$(dirname "$0")/.."
docker compose run --rm -T -e VIA="${VIA:-direct}" parser python - <<'PY'
import asyncio, json, os, re, sys, time
sys.path.insert(0, "/app")
from reddit.http_client import HttpClient, NodeClient
from reddit.parser import parse

POP = "https://www.reddit.com/r/popular/comments/?limit=100"
GEOS = ["US", "GB", "DE", "FR", "BR", "IN", "JP", "MX", "AU", "CA"]


async def make():
    if os.environ["VIA"] == "node":
        d = json.load(open("/hub/nodes.json"))
        a = sorted((n for n in d["nodes"] if n.get("alive")), key=lambda n: n.get("latency_ms") or 1e9)
        return NodeClient(a[0]["port"], ["safari", "chrome"])
    return HttpClient()


async def main():
    c = await make()

    async def get(url):
        for _ in range(3):
            try:
                r = await asyncio.wait_for(c.fetch(url), 30)
                rs = parse(r[1])
                if r[0] == 200 and len(rs) >= 50:
                    return {x.fullname: x.subreddit for x in rs}, time.monotonic()
            except Exception:  # noqa: BLE001
                pass
            await asyncio.sleep(2)
        return {}, time.monotonic()

    print("gap_s  new_ids_of_100   (page window = gap where new reaches ~100)")
    for g in (0, 2, 5, 10, 20):
        a, ta = await get(POP)
        await asyncio.sleep(g)
        b, tb = await get(POP)
        print(f"{g:>5}  {len(set(b) - set(a)):>8}   real gap {tb - ta:.1f}s", flush=True)
        await asyncio.sleep(3)
    print("\ngeo   ids  in_plain  unique  subs_geo  subs_plain  sub_overlap")
    tot = 0
    for g in GEOS:
        d1, _ = await get(POP)
        x, _ = await get(f"{POP}&geo_filter={g}")
        d2, _ = await get(POP)
        plain = set(d1) | set(d2)
        u = len(set(x) - plain)
        sg, sp = set(x.values()), set(list(d1.values()) + list(d2.values()))
        tot += u
        print(f"{g:<5}{len(x):>4}{len(set(x) & plain):>10}{u:>8}{len(sg):>10}{len(sp):>12}{len(sg & sp) / max(1, len(sg)):>12.0%}", flush=True)
        await asyncio.sleep(2)
    print(f"\nmean unique per geo page: {tot / len(GEOS):.0f} of ~100 (close to 0 = same stream, close to 100 = new stream)")
    await c.close()


asyncio.run(main())
PY
