import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
from check_session import proxy_for  # noqa: E402

from reddit.accounts import AccountBook


def test_proxy_for(tmp_path):
    nf = tmp_path / "nodes.json"
    nf.write_text(json.dumps({"nodes": [{"key": "k1", "port": 21001, "alive": True}]}))
    AccountBook(tmp_path).bind("a1", ["k1"])
    assert proxy_for(str(tmp_path), str(nf), "a1") == "socks5h://127.0.0.1:21001"
    assert proxy_for(str(tmp_path), str(nf), "zz") == ""
    assert proxy_for(str(tmp_path), str(tmp_path / "none.json"), "a1") == ""
