"""Collect subreddit names from /subreddits listings + search (pagination via after=<last t5>) -> data/subs_discovered.txt.

Env: QUERIES (comma list, default a..z,0..9), PAGES=10, PACE=2.0, OUT=data/subs_discovered.txt, VIA=direct|node
Names already in config/subs_priority.txt are skipped. Review the file, then append what you want to subs_priority.txt.
Run:  docker compose build parser && docker compose run --rm parser python scripts/discover_subs.py
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import string
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from reddit.chunks import parse_subs  # noqa: E402
from reddit.http_client import HttpClient, NodeClient  # noqa: E402

R = "https://www.reddit.com"
_T5 = re.compile(r'data-fullname="(t5_[a-z0-9]+)"')
_NAME = re.compile(r'/r/([A-Za-z0-9_]{2,21})/')
_SKIP = {"all", "popular", "random", "friends", "mod", "dashboard"}


def extract(page: str) -> tuple[list[str], str | None]:
    """-> (sub names found inside t5 blocks, last t5 id). Sidebar links are ignored."""
    ms = list(_T5.finditer(page))
    names: list[str] = []
    for i, m in enumerate(ms):
        end = ms[i + 1].start() if i + 1 < len(ms) else min(len(page), m.end() + 4000)
        n = next((x for x in _NAME.findall(page[m.end():end]) if x.lower() not in _SKIP), None)
        if n:
            names.append(n)
    return names, (ms[-1].group(1) if ms else None)


async def make():
    if os.environ.get("VIA", "direct") == "node":
        d = json.load(open("/hub/nodes.json"))
        a = sorted((n for n in d["nodes"] if n.get("alive")), key=lambda n: n.get("latency_ms") or 1e9)
        return NodeClient(a[0]["port"], ["safari", "chrome"])
    return HttpClient()


async def main() -> None:
    queries = [q for q in os.environ.get("QUERIES", ",".join(string.ascii_lowercase + string.digits)).split(",") if q]
    pages, pace = int(os.environ.get("PAGES", "10")), float(os.environ.get("PACE", "2.0"))
    out = Path(os.environ.get("OUT", "data/subs_discovered.txt"))
    pf = Path("config/subs_priority.txt")
    known = {x.lower() for x in parse_subs(pf.read_text())} if pf.is_file() else set()
    found: dict[str, str] = {x.lower(): x for x in parse_subs(out.read_text())} if out.is_file() else {}
    out.parent.mkdir(parents=True, exist_ok=True)
    c = await make()
    sources = [("new", f"{R}/subreddits/new/?limit=100")] + [(f"q={q}", f"{R}/subreddits/search/?q={q}&limit=100") for q in queries]
    try:
        for label, base in sources:
            after, added = None, 0
            for p in range(pages):
                url = base + (f"&after={after}" if after else "")
                try:
                    st, text = (await asyncio.wait_for(c.fetch(url), 40))[:2]
                except Exception as e:  # noqa: BLE001
                    print(f"{label} p{p}: ERR {type(e).__name__}")
                    await asyncio.sleep(10)
                    break
                if st in (403, 429):
                    print(f"{label} p{p}: HTTP {st}, pause 60s")
                    await asyncio.sleep(60)
                    break
                names, after = extract(text) if st == 200 else ([], None)
                fresh = [n for n in names if n.lower() not in found and n.lower() not in known]
                for n in fresh:
                    found[n.lower()] = n
                added += len(fresh)
                if not names or not after:
                    break
                await asyncio.sleep(pace)
            out.write_text("\n".join(found.values()) + "\n")
            print(f"{label}: +{added} (total {len(found)})", flush=True)
    finally:
        await c.close()


if __name__ == "__main__":
    asyncio.run(main())
