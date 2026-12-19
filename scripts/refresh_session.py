"""Keep saved sessions alive: reopen data/storage_state/<account>.json headless, check /api/me.json, rewrite cookies.
Run from cron/systemd timer every few hours:  venv/bin/python scripts/refresh_session.py account_1 [account_2 ...]
Exit 1 when an account is logged out -> run scripts/login_account.py for it.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from reddit import session_store as ss  # noqa: E402
from login_account import BASE, logged_in  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("accounts", nargs="+")
    ap.add_argument("--data", default="data")
    a = ap.parse_args()
    from playwright.sync_api import sync_playwright
    bad = 0
    with sync_playwright() as pw:
        for acc in a.accounts:
            sp = ss.state_path(a.data, acc)
            if not sp.is_file():
                print(f"{acc}: no storage_state, run login_account.py")
                bad += 1
                continue
            browser = pw.chromium.launch(headless=True)
            ctx = browser.new_context(storage_state=str(sp), locale="en-US")
            page = ctx.new_page()
            try:
                page.goto(BASE + "/", timeout=45000, wait_until="domcontentloaded")
            except Exception as e:  # noqa: BLE001
                print(f"{acc}: page error {type(e).__name__}")
            name = logged_in(page)
            if name:
                ss.atomic_write(ss.cookie_path(a.data, acc), ss.only_reddit(ctx.cookies()))
                ss.atomic_write(sp, ctx.storage_state())
                print(f"{acc}: ok ({name})")
            else:
                print(f"{acc}: LOGGED OUT, run login_account.py {acc}")
                bad += 1
            browser.close()
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
