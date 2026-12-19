"""Fetch r/popular/comments with an account's cookies through its bound node, using the parser's own HTTP client.
Run inside the parser image (curl_cffi):  docker compose run --rm -T parser python scripts/check_session.py account_1
Exit 0 = the account gets a normal comments page.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from reddit import session_store as ss  # noqa: E402
from reddit.accounts import AccountBook  # noqa: E402
from reddit.http_client import HttpClient, NodeClient  # noqa: E402
from reddit.parser import parse  # noqa: E402

URL = "https://www.reddit.com/r/popular/comments/?limit=100"


def proxy_for(data: str, nodes_file: str, account: str) -> str:
    """SOCKS url of the node the account is bound to ('' = not bound / hub file missing -> direct)."""
    key = AccountBook(data).node_of(account)
    if not key:
        return ""
    try:
        nodes = json.loads(Path(nodes_file).read_text())["nodes"]
    except (OSError, ValueError, KeyError):
        return ""
    port = next((n["port"] for n in nodes if n.get("key") == key), None)
    return f"socks5h://127.0.0.1:{port}" if port else ""


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("account")
    ap.add_argument("--data", default="data")
    ap.add_argument("--nodes-file", default="/hub/nodes.json")
    ap.add_argument("--tries", type=int, default=3)
    a = ap.parse_args()
    cookies = ss.load(ss.cookie_path(a.data, a.account))
    if not cookies:
        print(f"FAIL {a.account}: no cookies in {ss.cookie_path(a.data, a.account)}")
        return 2
    proxy = proxy_for(a.data, a.nodes_file, a.account)
    c = NodeClient(proxy, ["chrome"], 10, 15, cookies) if proxy else HttpClient(10, 15, cookies)
    print(f"check {a.account}: {len(cookies)} cookies, via {'node ' + proxy.rsplit(':', 1)[-1] if proxy else 'direct (no bound node)'}")
    n = 0
    try:
        for i in range(a.tries):
            try:
                r = await c.fetch(URL)
            except Exception as e:  # noqa: BLE001
                print(f"  try {i + 1}: error {type(e).__name__}")
                await asyncio.sleep(3)
                continue
            n = len(parse(r[1]))
            print(f"  try {i + 1}: HTTP {r[0]}, {len(r[1]) // 1024} KB, {n} comments")
            if n >= 20:
                break
            await asyncio.sleep(3)
    finally:
        await c.close()
    print(f"{'OK' if n >= 20 else 'FAIL'} {a.account}: {n} comments from r/popular")
    return 0 if n >= 20 else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
