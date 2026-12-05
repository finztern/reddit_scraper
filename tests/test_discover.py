import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
from discover_subs import extract  # noqa: E402


def test_extract_ignores_sidebar():
    page = ('<a href="/r/AskReddit/">side</a>'
            '<div class="thing" data-fullname="t5_aaa"><a href="https://www.reddit.com/r/Foo_bar/">x</a></div>'
            '<div class="thing" data-fullname="t5_bbb"><a href="/r/popular/">p</a><a href="/r/Baz/">y</a></div>')
    assert extract(page) == (["Foo_bar", "Baz"], "t5_bbb")
    assert extract("<html></html>") == ([], None)
