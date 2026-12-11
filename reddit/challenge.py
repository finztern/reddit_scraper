"""Reddit JS interstitial (js_challenge): detect the stub page and build the follow-up GET url.

The stub holds a hidden GET form (jsc_token) and a script that fills `solution` from a token in the script.
Only the exact known pattern is solved; anything else returns None (caller treats it as a blocked page).
"""
from __future__ import annotations

import html as _html
import re
from urllib.parse import parse_qsl, urlencode, urlsplit

_FORM = re.compile(r'<form[^>]*\baction="([^"]+)"[^>]*>(.*?)</form>', re.S)
_TOKEN = re.compile(r'<input[^>]*\bname="jsc_token"[^>]*\bvalue="([^"]*)"|<input[^>]*\bvalue="([^"]*)"[^>]*\bname="jsc_token"')
_SOLVE = re.compile(r'\(async\s*\(?\s*(\w+)\s*\)?\s*=>\s*\1\s*\+\s*\1\s*\)\s*\(\s*"([0-9A-Za-z]+)"\s*\)')


def is_challenge(page: str) -> bool:
    return "js_challenge" in page and "jsc_token" in page and len(page) < 20000


def solve(page: str, url: str) -> str | None:
    """-> url of the follow-up GET (solution + js_challenge + jsc_token + original query), or None."""
    if not is_challenge(page):
        return None
    f, s = _FORM.search(page), _SOLVE.search(page)
    t = _TOKEN.search(page)
    if not (f and s and t):
        return None
    token = _html.unescape(t.group(1) or t.group(2) or "")
    if not token:
        return None
    u = urlsplit(url)
    q = [("solution", s.group(2) * 2), ("js_challenge", "1"), ("jsc_token", token)] + parse_qsl(u.query, keep_blank_values=True)
    return f"{u.scheme}://{u.netloc}{_html.unescape(f.group(1))}?{urlencode(q)}"
