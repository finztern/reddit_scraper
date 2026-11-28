#!/usr/bin/env bash
# Probe candidate Reddit comment sources (hosts, geo_filter, pagination, threads, users, search, posts).
# Per URL: status, size, comments/posts on page, age of newest item, novelty vs r/popular, churn (new ids/s between 2 fetches).
# Usage: scripts/test_sources.sh                 # home IP, ~5 min
#        VIA=node scripts/test_sources.sh        # through the fastest alive hub node (/hub/nodes.json)
#        FAST=1 PACE=1 scripts/test_sources.sh   # one fetch per URL, no churn
set -euo pipefail
cd "$(dirname "$0")/.."
docker compose run --rm -T -e VIA="${VIA:-direct}" -e PACE="${PACE:-2}" -e GAP="${GAP:-4}" -e FAST="${FAST:-0}" \
  parser python - <<'PY'
import asyncio, json, os, re, sys, time
from collections import Counter
from datetime import datetime, timezone

sys.path.insert(0, "/app")
from reddit.http_client import HttpClient, NodeClient
from reddit.parser import parse

VIA, PACE, GAP, FAST = os.environ["VIA"], float(os.environ["PACE"]), float(os.environ["GAP"]), os.environ["FAST"] == "1"
IDS = re.compile(r'data-fullname="(t[13]_[a-z0-9]+)"')
TIME = re.compile(r'<time[^>]*datetime="([^"]+)"')
POP = "https://www.reddit.com/r/popular/comments/?limit=100"
R = "https://www.reddit.com"


async def make():
    if VIA == "node":
        d = json.load(open("/hub/nodes.json"))
        alive = sorted((n for n in d["nodes"] if n.get("alive")), key=lambda n: n.get("latency_ms") or 1e9)
        print(f"via hub node port {alive[0]['port']}")
        return NodeClient(alive[0]["port"], ["safari", "chrome"])
    print("via home IP (direct)")
    return HttpClient()


def stats(text):
    nc, nl = text.count('data-type="comment"'), text.count('data-type="link"')
    ids = set(IDS.findall(text))
    ids = {i for i in ids if i.startswith("t1_")} if nc else {i for i in ids if i.startswith("t3_")}
    ts = []
    for x in TIME.findall(text):
        try:
            ts.append(datetime.fromisoformat(x).astimezone(timezone.utc).timestamp())
        except ValueError:
            pass
    return nc, nl, ids, (time.time() - max(ts) if ts else None)


async def main():
    c = await make()

    async def get(url):
        try:
            r = await asyncio.wait_for(c.fetch(url), 40)
            return r[0], r[1]
        except Exception as e:  # noqa: BLE001
            return f"ERR:{type(e).__name__}", ""

    # ---- baseline + discovery ----
    st, txt = 0, ""
    for _ in range(4):
        st, txt = await get(POP)
        if txt.count('data-type="comment"') >= 20:
            break
        await asyncio.sleep(5)
    raws = parse(txt)
    if not raws:
        print("popular is empty right now -> discovery from r/AskReddit")
        st, txt2 = await get(R + "/r/AskReddit/comments/?limit=100")
        raws = parse(txt2)
    if not raws:
        print("no comments at all, giving up (status %s)" % st)
        return
    pop_ids = {i for i in IDS.findall(txt) if i.startswith("t1_")}
    subs = [s for s, _ in Counter(r.subreddit for r in raws).most_common(3)]
    sub = subs[0]
    post = next(r.post_id for r in raws if r.subreddit == sub and r.post_id)
    user = next((r.author for r in raws if r.author not in ("[deleted]", "AutoModerator")), "spez")
    last = raws[-1].fullname
    print(f"discovered: sub={sub} post={post} user={user} after={last} popular_ids={len(pop_ids)}\n")

    cand = [("popular www (baseline)", POP),
            ("popular reddit.com", "https://reddit.com/r/popular/comments/?limit=100"),
            ("popular np.", "https://np.reddit.com/r/popular/comments/?limit=100"),
            ("popular i.", "https://i.reddit.com/r/popular/comments/?limit=100"),
            ("popular m.", "https://m.reddit.com/r/popular/comments/?limit=100"),
            ("popular old.", "https://old.reddit.com/r/popular/comments/?limit=100"),
            ("popular sort=new", POP + "&sort=new"),
            ("popular after=last", f"{POP}&count=100&after={last}")]
    cand += [(f"popular geo={g}", f"{POP}&geo_filter={g}") for g in ("US", "GB", "DE", "FR", "CA", "AU", "BR", "IN", "MX", "JP")]
    cand += [("r/all/comments", R + "/r/all/comments/?limit=100"),
             ("/comments (site)", R + "/comments/?limit=100"),
             ("popular .json", R + "/r/popular/comments/.json?limit=100"),
             ("popular .rss", R + "/r/popular/comments/.rss?limit=100"),
             (f"sub {sub}", f"{R}/r/{sub}/comments/?limit=100"),
             (f"sub {sub} after=last", f"{R}/r/{sub}/comments/?limit=100&count=100&after={last}"),
             (f"multi {subs[0]}+{subs[-1]}", f"{R}/r/{subs[0]}+{subs[-1]}/comments/?limit=100"),
             ("thread (with sub)", f"{R}/r/{sub}/comments/{post}/?sort=new&limit=500"),
             ("thread (no sub)", f"{R}/comments/{post}/?sort=new&limit=500"),
             ("user comments", f"{R}/user/{user}/comments/?limit=100&sort=new"),
             ("search type=comment", R + "/search/?q=the&type=comment&sort=new&limit=100"),
             ("sub search new", f"{R}/r/{sub}/search/?q=a&restrict_sr=on&sort=new&limit=100"),
             ("POSTS popular/new", R + "/r/popular/new/?limit=100"),
             ("POSTS all/new", R + "/r/all/new/?limit=100"),
             (f"POSTS {sub}/new", f"{R}/r/{sub}/new/?limit=100")]

    print(f"{'source':<26}{'status':>7}{'KB':>6}{'cmt':>5}{'post':>5}{'age_s':>7}{'novel%':>7}{'churn/s':>8}{'est_new/s':>10}")
    rows = []
    for label, url in cand:
        s1, t1 = await get(url)
        nc, nl, ids1, age = stats(t1)
        n = len(ids1)
        novel = 100.0 * len(ids1 - pop_ids) / n if n and ids1 and next(iter(ids1)).startswith("t1_") else (100.0 if n else 0.0)
        churn = est = None
        if not FAST and s1 == 200 and n:
            await asyncio.sleep(GAP)
            t0 = time.monotonic()
            s2, t2 = await get(url)
            _, _, ids2, _ = stats(t2)
            if s2 == 200:
                churn = len(ids2 - ids1) / (time.monotonic() - t0 + GAP)
                est = churn * novel / 100.0
        f = lambda v, p=1: "-" if v is None else f"{v:.{p}f}"  # noqa: E731
        print(f"{label:<26}{str(s1):>7}{len(t1) // 1024:>6}{nc:>5}{nl:>5}{f(age, 0):>7}{novel:>7.0f}{f(churn):>8}{f(est):>10}", flush=True)
        rows.append((est or 0.0, label))
        await asyncio.sleep(PACE)
    print("\nTOP by est_new/s (churn x novelty vs popular):")
    for e, l in sorted(rows, reverse=True)[:8]:
        print(f"  {e:6.1f}  {l}")
    print("\nlegend: age_s = age of newest item; novel% = share of ids NOT on the popular baseline; churn/s = ids new between 2 fetches")
    print("        POSTS rows are t3 posts, not comments (cmt=0); 36 KB / 0 cmt = soft-empty")
    await c.close()


asyncio.run(main())
PY
