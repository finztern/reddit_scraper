"""Log in / register a Reddit account in a visible browser through its own node, then save the session.

  --register : opens reddit.com/register (+ mailgenerator.net in a second tab); you do every step by hand, nothing is filled.
  (default)  : existing account, username/password are filled from config/accounts_creds.yaml; you do captcha/2FA.
The session is taken only after you are logged in AND stay on the Reddit main page (`--stable` s); then the script scrolls the
feed a few seconds, saves cookies, and tests them on r/popular/comments with the parser's own client.

Needs the host venv (Playwright is NOT in the parser image):
  python3 -m venv venv && venv/bin/pip install -r requirements-refresh.txt && venv/bin/playwright install chromium
Run:  venv/bin/python scripts/login_account.py account_1 --register
"""
from __future__ import annotations

import argparse
import random
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from reddit import session_store as ss  # noqa: E402
from reddit.accounts import AccountBook  # noqa: E402

BASE = "https://www.reddit.com"
MAIL = "https://mailgenerator.net"
USER_SEL = 'input[name="username"], #login-username'
PASS_SEL = 'input[name="password"], #login-password'


def logged_in(page) -> str:
    """Reddit username from /api/me.json, '' when not logged in (used by refresh_session.py)."""
    try:
        r = page.request.get(f"{BASE}/api/me.json", timeout=15000)
        return ((r.json() or {}).get("data") or {}).get("name") or "" if r.status == 200 else ""
    except Exception:  # noqa: BLE001
        return ""


def has_session(ctx) -> bool:
    """reddit_session cookie exists only for a logged-in user (anonymous visitors do not get it)."""
    return any(c.get("name") == "reddit_session" and "reddit.com" in (c.get("domain") or "") for c in ctx.cookies())


def on_home(url: str) -> bool:
    u = urlparse(url)
    return (u.hostname or "").endswith("reddit.com") and u.path in ("", "/")


def prefill(page, creds: dict) -> None:
    try:
        page.goto(f"{BASE}/login", timeout=45000, wait_until="domcontentloaded")
        page.fill(USER_SEL, creds["username"], timeout=15000)
        page.fill(PASS_SEL, creds["password"], timeout=5000)
        page.keyboard.press("Enter")
    except Exception as e:  # noqa: BLE001
        print(f"[!] autofill failed ({type(e).__name__}): finish the login in the window yourself")


def node_proxy(a) -> str:
    """Bind the account to a free alive hub node (same binding the parser uses) -> its SOCKS url; '' if no hub file."""
    import json
    try:
        nodes = json.loads(Path(a.nodes_file).read_text())["nodes"]
    except (OSError, ValueError, KeyError):
        print(f"[i] {a.nodes_file} not found: browser goes direct; the parser binds a node on its first run")
        return ""
    alive = sorted((n for n in nodes if n.get("alive")), key=lambda n: n.get("latency_ms") or 1e9)
    key = AccountBook(a.data).bind(a.account, [n["key"] for n in alive])
    port = next((n["port"] for n in alive if n["key"] == key), None)
    if not port:
        print("[!] no free alive node: browser goes direct")
        return ""
    print(f"[i] {a.account} bound to node {key} (socks5 127.0.0.1:{port})")
    return f"socks5://127.0.0.1:{port}"


def browse_home(page) -> None:
    """A few seconds of reading the feed before the session is taken (read-only)."""
    try:
        for _ in range(4):
            page.mouse.wheel(0, random.randint(500, 900))
            time.sleep(random.uniform(1.0, 2.0))
        page.mouse.wheel(0, -1500)
        time.sleep(1.0)
    except Exception:  # noqa: BLE001
        pass


def wait_session(ctx, page, timeout: float, stable: float) -> bool:
    """True once logged in and on the main page for `stable` seconds in a row."""
    end, since, hinted = time.monotonic() + timeout, None, False
    while time.monotonic() < end:
        try:
            ok = has_session(ctx)
            if ok and not hinted:
                hinted = True
                print("logged in. Finish onboarding/settings, then stay on the main page reddit.com/ ...")
            ok = ok and on_home(page.url)
        except Exception:  # noqa: BLE001
            print("browser window was closed")
            return False
        since = (since or time.monotonic()) if ok else None
        if since and time.monotonic() - since >= stable:
            return True
        time.sleep(2)
    return False


def check_cookies(account: str) -> None:
    cmd = ["docker", "compose", "run", "--build", "--rm", "-T", "parser", "python", "scripts/check_session.py", account]
    print("testing cookies on r/popular/comments (parser client, same node)...")
    try:
        subprocess.run(cmd, cwd=ROOT, timeout=900)
    except (OSError, subprocess.TimeoutExpired) as e:
        print(f"[!] could not run the check ({type(e).__name__}); run by hand:\n    {' '.join(cmd)}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("account")
    ap.add_argument("--data", default="data")
    ap.add_argument("--creds", default="config/accounts_creds.yaml")
    ap.add_argument("--register", action="store_true",
                    help="open /register + mailgenerator.net tab: you create the account entirely by hand")
    ap.add_argument("--nodes-file", default="hub/data/nodes.json",
                    help="xray-hub nodes.json: the account is bound to its own alive node and the browser uses that node")
    ap.add_argument("--proxy", default="", help="explicit browser proxy (overrides the node binding)")
    ap.add_argument("--headless", action="store_true")
    ap.add_argument("--timeout", type=float, default=1800.0)
    ap.add_argument("--stable", type=float, default=10.0, help="seconds on the main page before the session is taken")
    ap.add_argument("--no-check", action="store_true", help="skip the r/popular test after saving")
    a = ap.parse_args()
    creds = {} if a.register else ss.load_creds(a.creds, a.account)
    proxy = a.proxy or creds.get("proxy") or node_proxy(a)
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        kw = {"proxy": {"server": proxy}} if proxy else {}
        browser = pw.chromium.launch(headless=a.headless, **kw)
        sp = ss.state_path(a.data, a.account)
        ctx = browser.new_context(storage_state=str(sp) if sp.is_file() else None, locale="en-US")
        page = ctx.new_page()
        if not has_session(ctx):
            if a.register:
                try:
                    page.goto(f"{BASE}/register", timeout=45000, wait_until="domcontentloaded")
                except Exception as e:  # noqa: BLE001
                    print(f"[!] register page did not open ({type(e).__name__}): open reddit.com/register yourself")
                try:
                    ctx.new_page().goto(MAIL, timeout=30000, wait_until="domcontentloaded")
                except Exception:  # noqa: BLE001
                    pass  # the tab stays open, load it by hand
                page.bring_to_front()
                print("register by hand in the window (nothing is filled for you); mailgenerator.net is in the second tab")
            else:
                prefill(page, creds)
        else:
            page.goto(BASE + "/", timeout=45000, wait_until="domcontentloaded")
        print("waiting: log in / register, finish onboarding, stay on the main page...")
        if not wait_session(ctx, page, a.timeout, a.stable):
            print("not logged in (timeout or window closed), nothing saved")
            browser.close()
            return 1
        browse_home(page)
        ss.atomic_write(ss.cookie_path(a.data, a.account), ss.only_reddit(ctx.cookies()))
        ss.atomic_write(sp, ctx.storage_state())
        name = logged_in(page)
        browser.close()
    print(f"ok: {a.account}{' (' + name + ')' if name else ''} saved to {ss.cookie_path(a.data, a.account)}")
    if not a.no_check:
        check_cookies(a.account)
    return 0


if __name__ == "__main__":
    sys.exit(main())
