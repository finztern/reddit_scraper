"""Log in an EXISTING Reddit account in a visible browser; username/password are filled from config/accounts_creds.yaml.
You only solve captcha / 2FA if Reddit shows them. On success cookies go to data/cookies/<account>.json.

Needs the refresh venv (Playwright is NOT in the parser image):
  python3 -m venv venv && venv/bin/pip install -r requirements-refresh.txt && venv/bin/playwright install --with-deps chromium
Run:  venv/bin/python scripts/login_account.py account_1 [--headless] [--timeout 600]
New account, all by hand: venv/bin/python scripts/login_account.py account_1 --register [--proxy socks5://...]
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from reddit import session_store as ss  # noqa: E402

BASE = "https://www.reddit.com"
USER_SEL = 'input[name="username"], #login-username'
PASS_SEL = 'input[name="password"], #login-password'


def logged_in(page) -> str:
    """Reddit username from /api/me.json, '' when not logged in."""
    try:
        r = page.request.get(f"{BASE}/api/me.json", timeout=15000)
        return ((r.json() or {}).get("data") or {}).get("name") or "" if r.status == 200 else ""
    except Exception:  # noqa: BLE001
        return ""


def prefill(page, creds: dict) -> None:
    try:
        page.goto(f"{BASE}/login", timeout=45000, wait_until="domcontentloaded")
        page.fill(USER_SEL, creds["username"], timeout=15000)
        page.fill(PASS_SEL, creds["password"], timeout=5000)
        page.keyboard.press("Enter")
    except Exception as e:  # noqa: BLE001
        print(f"[!] autofill failed ({type(e).__name__}): finish the login in the window yourself")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("account")
    ap.add_argument("--data", default="data")
    ap.add_argument("--creds", default="config/accounts_creds.yaml")
    ap.add_argument("--register", action="store_true",
                    help="open /register: you create the account entirely by hand, the session is saved once you are in")
    ap.add_argument("--proxy", default="", help="optional proxy for the browser, e.g. socks5://127.0.0.1:21000")
    ap.add_argument("--headless", action="store_true")
    ap.add_argument("--timeout", type=float, default=600.0)
    a = ap.parse_args()
    creds = {"proxy": a.proxy} if a.register else ss.load_creds(a.creds, a.account)
    if a.register and not a.proxy:
        creds = {}
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        kw = {"proxy": {"server": creds["proxy"]}} if creds.get("proxy") else {}
        browser = pw.chromium.launch(headless=a.headless, **kw)
        sp = ss.state_path(a.data, a.account)
        ctx = browser.new_context(storage_state=str(sp) if sp.is_file() else None, locale="en-US")
        page = ctx.new_page()
        if not logged_in(page):
            if a.register:
                page.goto(f"{BASE}/register", timeout=45000, wait_until="domcontentloaded")
                print("register by hand in the window (nothing is filled for you)")
            else:
                prefill(page, creds)
        print("waiting for login (captcha / 2FA by hand if shown)...")
        end, name = time.monotonic() + a.timeout, ""
        while time.monotonic() < end:
            name = logged_in(page)
            if name:
                break
            time.sleep(3)
        if not name:
            print("timeout: not logged in")
            browser.close()
            return 1
        ss.atomic_write(ss.cookie_path(a.data, a.account), ss.only_reddit(ctx.cookies()))
        ss.atomic_write(sp, ctx.storage_state())
        browser.close()
    print(f"ok: {a.account} logged in, cookies saved to {ss.cookie_path(a.data, a.account)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
