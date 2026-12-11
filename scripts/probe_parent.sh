#!/usr/bin/env bash
# Can we resolve the REAL parent of a comment? Tries thread / comment-permalink pages, reports status, size,
# number of comments and whether nesting (child blocks inside a comment's div.thing) lets us derive the parent.
# Raw HTML -> data/samples/parent_*.html.   Usage: scripts/probe_parent.sh   (VIA=node = fastest hub node)
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p data/samples
docker compose run --rm -T -e VIA="${VIA:-direct}" -e PACE="${PACE:-2}" -e N="${N:-3}" parser python - <<'PY'
import asyncio, json, os, re, sys
sys.path.insert(0, "/app")
from reddit.http_client import HttpClient, NodeClient
from reddit.parser import parse

VIA, PACE, N = os.environ["VIA"], float(os.environ["PACE"]), int(os.environ["N"])
R = "https://www.reddit.com"
from reddit.challenge import solve, is_challenge
DIV = re.compile(r'<div\b[^>]*>|</div>')
ATTR = re.compile(r'\sdata-([a-z-]+)="([^"]*)"')
PARENT_HINT = re.compile(r'data-parent[a-z-]*|id="parent-')


async def make():
    if VIA == "node":
        d = json.load(open("/hub/nodes.json"))
        a = sorted((n for n in d["nodes"] if n.get("alive")), key=lambda n: n.get("latency_ms") or 1e9)
        print(f"via hub node port {a[0]['port']}")
        return NodeClient(a[0]["port"], ["safari", "chrome"])
    print("via home IP (direct)")
    return HttpClient()


def depth_parents(html):
    """Parent by <div> nesting. -> ({comment: parent comment | None (=top-level, parent is the post)}, attrs seen)."""
    res, attrs, stack, depth = {}, set(), [], 0
    for m in DIV.finditer(html):
        tag = m.group(0)
        if tag == "</div>":
            while stack and stack[-1][1] == depth:
                stack.pop()
            depth -= 1
            continue
        depth += 1
        if 'data-type="comment"' in tag and "thing" in tag:
            d = dict(ATTR.findall(tag))
            attrs |= set(d)
            fn = d.get("fullname", "")
            res[fn] = stack[-1][0] if stack else None
            stack.append((fn, depth))
    return res, attrs


async def main():
    c = await make()

    async def get(url):
        try:
            r = await asyncio.wait_for(c.fetch(url), 40)
            st, h = r[0], r[1]
            if is_challenge(h):                      # JS interstitial: solve once, same session
                u2 = solve(h, url)
                if not u2:
                    return "CHALLENGE?", h
                await asyncio.sleep(1)
                r = await asyncio.wait_for(c.fetch(u2), 40)
                st, h = r[0], r[1]
            return st, h
        except Exception as e:  # noqa: BLE001
            return f"ERR:{type(e).__name__}", ""

    st, t = await get(R + "/r/AskReddit/comments/?limit=100")
    raws = parse(t)
    if not raws:
        print("feed empty, status", st); return
    seen, picks = set(), []
    for r in raws:
        if r.post_id and r.post_id not in seen:
            seen.add(r.post_id); picks.append(r)
        if len(picks) >= N: break
    print(f"{'target':<10}{'st':>5}{'KB':>6}{'cmts':>6}{'has_self':>9}{'parent_hint':>12}{'nested':>8}  url")
    for r in picks:
        sub, post, cid = r.subreddit, r.post_id, r.fullname[3:]
        cand = [("thread", f"{R}/r/{sub}/comments/{post}/?sort=new&limit=500"),
                ("thread ctx", f"{R}/r/{sub}/comments/{post}/slug/{cid}/?context=3"),
                ("permalink", R + r.permalink + "?context=3")]
        for label, url in cand:
            s, h = await get(url)
            open(f"/app/data/samples/parent_{label.replace(' ', '_')}_{post}.html", "w", encoding="utf-8").write(h)
            res, attrs = depth_parents(h)
            nested = sum(1 for v in res.values() if v)
            print(f"{label:<10}{str(s):>5}{len(h) // 1024:>6}{len(res):>6}{str(r.fullname in res):>9}"
                  f"{str(bool(PARENT_HINT.search(h))):>12}{nested:>8}  {url[len(R):][:70]}", flush=True)
            if label == "thread" and attrs:
                print("   data-attrs:", ",".join(sorted(attrs)), "| shreddit-comment:", h.count("<shreddit-comment"))
            if label == "thread" and nested:
                k = next(f for f, p in res.items() if p)
                print(f"   example: {k} parent={res[k]}  top-level={sum(1 for v in res.values() if not v)}")
            await asyncio.sleep(PACE)
    print("\nlegend: cmts = comment blocks on page; has_self = our comment is on the page; nested = comments with a parent derived from nesting")
    print("        ok = 200, KB >> 8, has_self=True, nested>0.  8 KB = stub, 36 KB / 0 cmts = soft-empty. samples: data/samples/parent_*.html")
    await c.close()


asyncio.run(main())
PY
