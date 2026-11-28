#!/usr/bin/env bash
# Measure the POST stream and reveal the markup of pages the comment parser sees as empty
# (posts listings, threads, user pages, site-wide /comments). Raw HTML goes to data/samples/probe_*.html.
# Usage: scripts/probe_posts.sh            # home IP, ~4 min
#        VIA=node scripts/probe_posts.sh   # fastest alive hub node
#        ONLY='m\. all|i\. all|thread|user' scripts/probe_posts.sh   # only matching rows
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p data/samples
docker compose run --rm -T -e VIA="${VIA:-direct}" -e PACE="${PACE:-2}" -e GAP="${GAP:-5}" -e ONLY="${ONLY:-}" parser python - <<'PY'
import asyncio, json, os, re, sys, time
from datetime import datetime, timezone

sys.path.insert(0, "/app")
from reddit.http_client import HttpClient, NodeClient
from reddit.parser import parse

VIA, PACE, GAP = os.environ["VIA"], float(os.environ["PACE"]), float(os.environ["GAP"])
R = "https://www.reddit.com"
ID = re.compile(r"\b(t[13])_([a-z0-9]{5,16})\b")
PERM = re.compile(r"/comments/([a-z0-9]{5,9})/")
ONLY = os.environ.get("ONLY", "")
TS = re.compile(r'(?:datetime|created-timestamp|data-timestamp)="([^"]+)"')
KINDS = {"old_link": 'data-type="link"', "old_cmt": 'data-type="comment"', "shr_post": "<shreddit-post",
         "shr_cmt": "<shreddit-comment", "article": "<article", "time": "<time"}
SNIP = {"shr_post": re.compile(r"<shreddit-post\b[^>]{0,900}"), "shr_cmt": re.compile(r"<shreddit-comment\s[^>]{0,900}"),
        "old_link": re.compile(r'<div class="[^"]*\bthing\b[^"]*"[^>]*data-type="link"[^>]{0,500}'),
        "article": re.compile(r"<article\b[^>]{0,500}")}


async def make():
    if VIA == "node":
        d = json.load(open("/hub/nodes.json"))
        a = sorted((n for n in d["nodes"] if n.get("alive")), key=lambda n: n.get("latency_ms") or 1e9)
        print(f"via hub node port {a[0]['port']}")
        return NodeClient(a[0]["port"], ["safari", "chrome"])
    print("via home IP (direct)")
    return HttpClient()


def ids_of(text, kind):
    s = {m.group(2) for m in ID.finditer(text) if m.group(1) == kind}
    return s | set(PERM.findall(text)) if kind == "t3" else s  # posts: also ids from permalinks


def newest_age(text):
    ts = []
    for x in TS.findall(text):
        try:
            ts.append(datetime.fromisoformat(x.replace("Z", "+00:00")).timestamp())
        except ValueError:
            if x.isdigit() and len(x) >= 10:
                ts.append(int(x[:10]))
    ages = [time.time() - t for t in ts if 0 <= time.time() - t < 30 * 86400]
    return min(ages) if ages else None


async def main():
    c = await make()

    async def get(url):
        try:
            r = await asyncio.wait_for(c.fetch(url), 40)
            return r[0], r[1]
        except Exception as e:  # noqa: BLE001
            return f"ERR:{type(e).__name__}", ""

    _, t = await get(R + "/r/AskReddit/comments/?limit=100")
    raws = parse(t)
    sub = raws[0].subreddit if raws else "AskReddit"
    post = next((r.post_id for r in raws if r.post_id), "1y7r95s")
    user = next((r.author for r in raws if r.author not in ("[deleted]", "AutoModerator")), "spez")
    print(f"discovered sub={sub} post={post} user={user}\n")
    cand = [("posts all/new", R + "/r/all/new/?limit=100"), ("posts all/new (no limit)", R + "/r/all/new/"),
            ("posts popular/new", R + "/r/popular/new/?limit=100"), (f"posts {sub}/new", f"{R}/r/{sub}/new/?limit=100"),
            ("posts front /new", R + "/new/?limit=100"), ("posts all/rising", R + "/r/all/rising/?limit=100"),
            ("posts all/hot", R + "/r/all/hot/?limit=100"), (f"posts {sub}/new .compact", f"{R}/r/{sub}/new/.compact?limit=100"),
            ("posts np. all/new", "https://np.reddit.com/r/all/new/?limit=100"),
            ("posts old. all/new", "https://old.reddit.com/r/all/new/?limit=100"),
            ("posts m. all/new", "https://m.reddit.com/r/all/new/?limit=100"),
            ("posts i. all/new", "https://i.reddit.com/r/all/new/?limit=100"),
            ("cmt site /comments", R + "/comments/?limit=100"), ("cmt old. popular", "https://old.reddit.com/r/popular/comments/?limit=100"),
            ("cmt thread (sub)", f"{R}/r/{sub}/comments/{post}/?sort=new&limit=500"),
            ("cmt thread (no sub)", f"{R}/comments/{post}/?sort=new&limit=500"),
            ("cmt user", f"{R}/user/{user}/comments/?limit=100&sort=new"),
            ("cmt search", R + "/search/?q=the&type=comment&sort=new&limit=100")]
    hdr = f"{'source':<26}{'st':>4}{'KB':>5}{'t3ids':>6}{'t1ids':>6}" + "".join(f"{k:>9}" for k in KINDS) + f"{'age_s':>7}{'t3/s':>6}{'t1/s':>6}"
    print(hdr)
    shown, snips = set(), []
    for label, url in cand:
        if ONLY and not re.search(ONLY, label):
            continue
        s, t = await get(url)
        slug = re.sub(r"\W+", "_", label).strip("_")
        open(f"/app/data/samples/probe_{slug}.html", "w", encoding="utf-8").write(t)
        i3, i1 = ids_of(t, "t3"), ids_of(t, "t1")
        cnt = {k: t.count(v) for k, v in KINDS.items()}
        age = newest_age(t)
        r3 = r1 = None
        if s == 200 and (len(i3) >= 5 or len(i1) >= 5):
            await asyncio.sleep(GAP)
            t0 = time.monotonic()
            s2, t2 = await get(url)
            dt = time.monotonic() - t0 + GAP
            if s2 == 200:
                r3, r1 = len(ids_of(t2, "t3") - i3) / dt, len(ids_of(t2, "t1") - i1) / dt
        f = lambda v, p=1: "-" if v is None else f"{v:.{p}f}"  # noqa: E731
        print(f"{label:<26}{str(s):>4}{len(t) // 1024:>5}{len(i3):>6}{len(i1):>6}" + "".join(f"{cnt[k]:>9}" for k in KINDS)
              + f"{f(age, 0):>7}{f(r3):>6}{f(r1):>6}", flush=True)
        for k, rx in SNIP.items():
            if cnt.get(k if k != "article" else "article") and k not in shown:
                m = rx.search(t)
                if m:
                    shown.add(k)
                    snips.append((k, label, re.sub(r"\s+", " ", m.group(0))[:700]))
        await asyncio.sleep(PACE)
    print("\n--- first tag of each markup kind (for writing a parser) ---")
    for k, label, sn in snips:
        print(f"[{k}] from '{label}':\n{sn}\n")
    print("legend: t3ids/t1ids = distinct post/comment ids found anywhere in the page (sidebar/related included);")
    print("        t3/s, t1/s = ids that appeared between two fetches, per second; samples: data/samples/probe_*.html")
    await c.close()


asyncio.run(main())
PY
