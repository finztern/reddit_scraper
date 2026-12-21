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
import json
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
sys.path.insert(0, str(ROOT / "scripts"))
import account_creds as ac  # noqa: E402
import registration_hook as rh  # noqa: E402

BASE = "https://www.reddit.com"
MAIL = "https://mailgenerator.net"
USER_SEL = 'input[name="username"], #login-username'
PASS_SEL = 'input[name="password"], #login-password'
SEARCH_ENGINES = (
    "https://duckduckgo.com/?q=reddit",
    "https://www.google.com/search?q=reddit",
)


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


def open_reddit_from_search(page) -> bool:
    """Search for Reddit and follow the first reddit.com result. Falls back to the home page."""
    for url in SEARCH_ENGINES:
        try:
            page.goto(url, timeout=45000, wait_until="domcontentloaded")
            links = page.locator('a[href*="reddit.com"]')
            for i in range(min(links.count(), 20)):
                link = links.nth(i)
                href = link.get_attribute("href") or ""
                if "reddit.com" in href:
                    link.click(timeout=5000)
                    page.wait_for_load_state("domcontentloaded", timeout=45000)
                    if "reddit.com" in (page.url or ""):
                        return True
        except Exception:  # noqa: BLE001
            continue
    try:
        page.goto(BASE + "/", timeout=45000, wait_until="domcontentloaded")
    except Exception as e:  # noqa: BLE001
        print(f"[!] Reddit did not open ({type(e).__name__}): open reddit.com yourself")
        return False
    return "reddit.com" in (page.url or "")


_EXIT_NODE_CACHE: dict[tuple[str, str], tuple[str, int] | None] = {}


def find_exit_ip_node(nodes_file: str, exit_ip: str) -> tuple[str, int] | None:
    """Find a hub SOCKS port whose external address equals exit_ip."""
    cache_key = (str(Path(nodes_file).resolve()), exit_ip)
    if cache_key in _EXIT_NODE_CACHE:
        return _EXIT_NODE_CACHE[cache_key]
    try:
        nodes = json.loads(Path(nodes_file).read_text()).get("nodes", [])
    except (OSError, ValueError, AttributeError):
        _EXIT_NODE_CACHE[cache_key] = None
        return None
    for node in sorted(nodes, key=lambda n: n.get("latency_ms") or 1e9):
        if not node.get("alive"):
            continue
        port = node.get("port")
        if not port:
            continue
        try:
            result = subprocess.run(
                ["curl", "-sSf", "--max-time", "8",
                 "--proxy", f"socks5h://127.0.0.1:{port}",
                 "https://api.ipify.org"],
                capture_output=True,
                text=True,
                timeout=12,
            )
            if result.returncode == 0 and result.stdout.strip() == exit_ip:
                hit = (str(node["key"]), int(port))
                _EXIT_NODE_CACHE[cache_key] = hit
                return hit
        except (OSError, subprocess.TimeoutExpired):
            continue
    _EXIT_NODE_CACHE[cache_key] = None
    return None


def node_proxy(a, exit_ip: str = "", node_port: int = 0) -> str:
    """Bind the account to a free alive hub node (same binding the parser uses) -> its SOCKS url; '' if no hub file."""
    try:
        nodes = json.loads(Path(a.nodes_file).read_text())["nodes"]
    except (OSError, ValueError, KeyError):
        print(f"[i] {a.nodes_file} not found: browser goes direct; the parser binds a node on its first run")
        return ""
    alive = sorted((n for n in nodes if n.get("alive")), key=lambda n: n.get("latency_ms") or 1e9)
    key = port = None
    if node_port:
        hit = next((n for n in alive if int(n.get("port") or 0) == node_port), None)
        if hit:
            key, port = hit["key"], hit["port"]
    elif exit_ip:
        hit = find_exit_ip_node(a.nodes_file, exit_ip)
        if hit:
            key, port = hit
    if not key:
        if exit_ip or node_port:
            print(f"[!] requested node not found (IP={exit_ip or '-'}, port={node_port or '-'}): browser goes direct")
            return ""
        key = AccountBook(a.data).bind(a.account, [n["key"] for n in alive])
    else:
        key = AccountBook(a.data).bind_shared(a.account, key, [n["key"] for n in alive])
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


def wait_session(ctx, page, timeout: float, stable: float, hook=None) -> bool:
    """True once logged in and on the main page for `stable` seconds in a row."""
    end, since, hinted = time.monotonic() + timeout, None, False
    while time.monotonic() < end:
        try:
            if hook:
                hook.tick(page)
                if hook.ctx.state.get("email_manual_needed"):
                    print("verification code could not be delivered after 3 attempts; skipping account")
                    return False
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
                    help="generate credentials and automate the Reddit registration form; mail generator opens in a second tab")
    ap.add_argument("--search", action="store_true",
                    help="with --register, search for Reddit and open the reddit.com link before registration")
    ap.add_argument("--nodes-file", default="hub/data/nodes.json",
                    help="xray-hub nodes.json: the account is bound to its own alive node and the browser uses that node")
    ap.add_argument("--proxy", default="", help="explicit browser proxy (overrides the node binding)")
    ap.add_argument("--exit-ip", default="", help="select the alive hub node that exits through this IP")
    ap.add_argument("--node-port", type=int, default=0, help="select an explicit local hub SOCKS port")
    ap.add_argument("--direct", action="store_true",
                    help="open browser directly through the host, bypassing the bound VPN node")
    ap.add_argument("--new-creds", action="store_true",
                    help="with --register, generate a new username and password instead of reusing saved credentials")
    ap.add_argument("--manual-register", action="store_true",
                    help="open a visible browser for manual registration; do not auto-fill or submit the form")
    ap.add_argument("--headless", action="store_true")
    ap.add_argument("--timeout", type=float, default=1800.0)
    ap.add_argument("--stable", type=float, default=10.0, help="seconds on the main page before the session is taken")
    ap.add_argument("--no-check", action="store_true", help="skip the r/popular test after saving")
    a = ap.parse_args()
    creds = {}
    hook = None
    proxy = "" if a.direct else (a.proxy or node_proxy(a, exit_ip=a.exit_ip, node_port=a.node_port))
    if not a.direct and (a.exit_ip or a.node_port) and not proxy:
        print("[!] exact node was not found; refusing direct exit")
        return 1
    if a.direct:
        print(f"[i] {a.account}: direct host mode (VPN node bypassed)")
    if a.manual_register:
        creds = {}
    elif a.register:
        creds, reused = ac.prepare(a.account, proxy or None, new=a.new_creds)
        ctx = rh.RegCtx(
            account=a.account,
            username=creds["username"],
            password=creds["password"],
            base_url=BASE,
            proxy_url=proxy,
            impersonate="chrome",
        )
        hook = rh.HookRunner(ctx)
        print(f"[i] {a.account}: generated credentials "
              f"{'reused' if reused else 'saved'}; username={creds['username']}")
    else:
        creds = ss.load_creds(a.creds, a.account)
        proxy = a.proxy or creds.get("proxy") or proxy
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        kw = {"proxy": {"server": proxy}} if proxy else {}
        browser = pw.chromium.launch(headless=a.headless, **kw)
        sp = ss.state_path(a.data, a.account)
        ctx = browser.new_context(storage_state=str(sp) if sp.is_file() else None, locale="en-US")
        page = ctx.new_page()
        if not has_session(ctx):
            if a.manual_register:
                opened = open_reddit_from_search(page) if a.search else False
                if not opened:
                    try:
                        page.goto(f"{BASE}/register", timeout=45000, wait_until="domcontentloaded")
                    except Exception as e:  # noqa: BLE001
                        print(f"[!] register page did not open ({type(e).__name__}): open reddit.com/register yourself")
                try:
                    ctx.new_page().goto(MAIL, timeout=30000, wait_until="domcontentloaded")
                except Exception as e:  # noqa: BLE001
                    print(f"[!] mailgenerator.net did not open ({type(e).__name__})")
                page.bring_to_front()
                print("MANUAL: register this account yourself, finish onboarding, then stay on reddit.com/")
            elif a.register:
                opened = open_reddit_from_search(page) if a.search else False
                if not opened:
                    try:
                        page.goto(BASE + "/", timeout=45000, wait_until="domcontentloaded")
                    except Exception as e:  # noqa: BLE001
                        print(f"[!] Reddit did not open ({type(e).__name__}): open reddit.com yourself")
                if hook:
                    hook.page_ready(page)
                page.bring_to_front()
                print("registration: credentials are filled automatically; use the window to solve captcha and confirm email")
            else:
                prefill(page, creds)
        else:
            page.goto(BASE + "/", timeout=45000, wait_until="domcontentloaded")
        print("waiting: log in / register, finish onboarding, stay on the main page...")
        if not wait_session(ctx, page, a.timeout, a.stable, hook):
            print("not logged in (timeout or window closed), nothing saved")
            browser.close()
            return 1
        browse_home(page)
        ss.atomic_write(ss.cookie_path(a.data, a.account), ss.only_reddit(ctx.cookies()))
        ss.atomic_write(sp, ctx.storage_state())
        name = logged_in(page)
        if a.register and name:
            ac.mark_logged_in(a.account, name)
        browser.close()
    print(f"ok: {a.account}{' (' + name + ')' if name else ''} saved to {ss.cookie_path(a.data, a.account)}")
    if not a.no_check:
        check_cookies(a.account)
    return 0


if __name__ == "__main__":
    sys.exit(main())
