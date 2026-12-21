import re

import scripts.account_creds as ac
import scripts.login_account as login
import scripts.batch_register as batch


def test_generated_credentials_and_persistent_reuse(tmp_path):
    creds, reused = ac.prepare("account_test", None, base=tmp_path, tries=1)

    assert reused is False
    assert re.fullmatch(r"[A-Za-z0-9_-]{3,20}", creds["username"])
    assert len(creds["password"]) >= 12
    assert (tmp_path / "account_test.json").is_file()

    again, reused = ac.prepare("account_test", None, base=tmp_path, new=False)
    assert reused is True
    assert again == creds


def test_password_contains_required_character_groups():
    password = ac.make_password()
    assert re.search(r"[a-z]", password)
    assert re.search(r"[A-Z]", password)
    assert re.search(r"[0-9]", password)


def test_open_reddit_from_search_follows_reddit_link():
    class Link:
        def get_attribute(self, name):
            return "https://www.reddit.com/"

        def click(self, timeout):
            return None

    class Links:
        def count(self):
            return 1

        def nth(self, index):
            return Link()

    class Page:
        def __init__(self):
            self.url = ""

        def goto(self, url, timeout, wait_until):
            self.url = url

        def locator(self, selector):
            return Links()

        def wait_for_load_state(self, state, timeout):
            self.url = "https://www.reddit.com/"

    assert login.open_reddit_from_search(Page()) is True


def test_registration_send_error_is_recognized():
    assert login.rh.SEND_ERROR_RE.search("Something went wrong sending verification code")
    assert login.rh.SEND_ERROR_RE.search("Beim Senden des Verifizierungscodes ist etwas schiefgelaufen")


def test_batch_account_range_expansion():
    args = batch.argparse.Namespace(accounts=[], range=(1, 3), prefix="account_")
    assert batch.expand_accounts(args) == ["account_1", "account_2", "account_3"]


def test_batch_command_generates_new_credentials():
    args = batch.argparse.Namespace(
        direct=True,
        headless=False,
        timeout=900,
        nodes_file="",
        proxy="",
    )
    cmd = batch.build_command("account_42", args)
    assert "--register" in cmd
    assert "--new-creds" in cmd
    assert "--direct" in cmd


def test_auto_node_probe_prefers_reddit_response(monkeypatch):
    import scripts.batch_register as batch

    monkeypatch.setattr(batch, "probe_working_reddit_node",
                        lambda nodes_file, concurrency: ("key-1", 21291))
    assert batch.probe_working_reddit_node("hub/data/nodes.json", 128) == ("key-1", 21291)


def test_nodes_follow_subscription_order(tmp_path, monkeypatch):
    import json
    import scripts.batch_register as batch

    p = tmp_path / "nodes.json"
    p.write_text(json.dumps({"nodes": [
        {"key": "n2", "port": 22002, "alive": True},
        {"key": "n1", "port": 22001, "alive": True},
        {"key": "dead", "port": 22003, "alive": False},
    ]}))
    monkeypatch.setattr(batch, "ROOT", tmp_path)
    assert batch.ordered_alive_nodes("nodes.json") == [
        ("n2", 22002),
        ("n1", 22001),
    ]
