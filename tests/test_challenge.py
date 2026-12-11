from reddit.challenge import is_challenge, solve

PAGE = ('<html><head><script nonce="n">document.addEventListener("DOMContentLoaded",async function(){var e=document.forms[0],'
        'n=(e.onsubmit=function(t){return!0},await(async e=>e+e)("633f0ac502ce3cfe"));e.requestSubmit()},{once:!0});</script></head>'
        '<body><form hidden method="GET" action="/r/AskReddit/comments/1yh5obp/"><input type="hidden" name="solution" />'
        '<input type="hidden" name="js_challenge" value="1"/><input type="hidden" name="jsc_token" value="abc123"/></form></body></html>')


def test_solve():
    u = solve(PAGE, "https://www.reddit.com/r/AskReddit/comments/1yh5obp/?sort=new&limit=500")
    assert u == ("https://www.reddit.com/r/AskReddit/comments/1yh5obp/?solution=633f0ac502ce3cfe633f0ac502ce3cfe"
                 "&js_challenge=1&jsc_token=abc123&sort=new&limit=500")
    assert is_challenge(PAGE)


def test_not_challenge_or_unknown_pattern():
    assert solve("<html>" + "x" * 30000 + "</html>", "https://www.reddit.com/") is None
    assert solve(PAGE.replace("e+e", "e+1"), "https://www.reddit.com/x/") is None
