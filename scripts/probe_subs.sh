#!/usr/bin/env bash
# Does Reddit serve lists of subreddits (for auto-discovery)? Per URL: status, size, t5 things, distinct /r/<name>/ links,
# paging with after=<last t5>. Raw HTML -> data/samples/subs_*.html.
# Usage: scripts/probe_subs.sh            # home IP, ~1 min
#        VIA=node scripts/probe_subs.sh   # fastest alive hub node
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p data/samples
docker compose run --rm -T -e VIA="${VIA:-direct}" -e PACE="${PACE:-2}" parser python - <<'PY'
import asyncio, json, os, re, sys
sys.path.insert(0, "/app")
from reddit.http_client import HttpClient, NodeClient

VIA, PACE = os.environ["VIA"], float(os.environ["PACE"])
R = "https://www.reddit.com"
T5 = re.compile(r'data-fullname="(t5_[a-z0-9]+)"')
NAME = re.compile(r'href="(?:https://(?:www|old)\.reddit\.com)?/r/([A-Za-z0-9_]{2,21})/?"')
SKIP = {"all", "popular", "random", "friends", "mod", "dashboard"}


async def make():
    if VIA == "node":
        d = json.load(open("/hub/nodes.json"))
        a = sorted((n for n in d["nodes"] if n.get("alive")), key=lambda n: n.get("latency_ms") or 1e9)
        return NodeClient(a[0]["port"], ["safari", "chrome"])
    return HttpClient()


async def main():
    c = await make()

    async def get(url):
        try:
            r = await asyncio.wait_for(c.fetch(url), 40)
            return r[0], r[1]
        except Exception as e:  # noqa: BLE001
            return f"ERR:{type(e).__name__}", ""

    cand = [("www /subreddits/new", R + "/subreddits/new/?limit=100"),
            ("www /subreddits/popular", R + "/subreddits/popular/?limit=100"),
            ("www /subreddits/", R + "/subreddits/?limit=100"),
            ("www /subreddits/search a", R + "/subreddits/search/?q=a&limit=100"),
            ("www /subreddits/search new", R + "/subreddits/search/?q=a&sort=new&limit=100"),
            ("www /best/communities/1", R + "/best/communities/1/"),
            ("www /best/communities/2", R + "/best/communities/2/"),
            ("old /subreddits/new", "https://old.reddit.com/subreddits/new/?limit=100"),
            ("old /subreddits/popular", "https://old.reddit.com/subreddits/popular/?limit=100"),
            ("np /subreddits/new", "https://np.reddit.com/subreddits/new/?limit=100")]
    print(f"{'source':<28}{'st':>5}{'KB':>6}{'t5':>5}{'names':>6}{'page2_new':>10}  sample")
    for label, url in cand:
        s, t = await get(url)
        slug = re.sub(r"\W+", "_", label)
        open(f"/app/data/samples/subs_{slug}.html", "w", encoding="utf-8").write(t)
        t5 = T5.findall(t)
        names = [n for n in dict.fromkeys(NAME.findall(t)) if n.lower() not in SKIP]
        p2 = "-"
        if s == 200 and t5:
            await asyncio.sleep(PACE)
            s2, t2 = await get(f"{url}&after={t5[-1]}" if "?" in url else f"{url}?after={t5[-1]}")
            if s2 == 200:
                n2 = {x for x in NAME.findall(t2) if x.lower() not in SKIP}
                p2 = str(len(n2 - set(names)))
        print(f"{label:<28}{str(s):>5}{len(t) // 1024:>6}{len(t5):>5}{len(names):>6}{p2:>10}  {','.join(names[:4])}", flush=True)
        await asyncio.sleep(PACE)
    await c.close()


asyncio.run(main())
PY
