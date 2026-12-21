import re

import scripts.account_creds as ac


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
