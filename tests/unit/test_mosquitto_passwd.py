from pathlib import Path

import pytest

from sdio_federated_iot.common.mosquitto_passwd import hash_line, verify, write_password_file


def test_line_format_and_verification() -> None:
    line = hash_line("peer-b", "s3cret")
    user, _, rest = line.rstrip("\n").partition(":")
    assert user == "peer-b"
    assert rest.startswith("$7$101$")
    assert verify(line, "s3cret")
    assert not verify(line, "wrong")


def test_salt_differs_per_line() -> None:
    assert hash_line("u", "p") != hash_line("u", "p")


def test_file_has_one_entry_per_user_and_no_plaintext(tmp_path: Path) -> None:
    path = write_password_file(tmp_path / "pw", {"sensor-a": "alpha", "light-a": "beta"})
    lines = path.read_text(encoding="utf-8").splitlines()
    assert [ln.split(":", 1)[0] for ln in lines] == ["sensor-a", "light-a"]
    assert "alpha" not in path.read_text(encoding="utf-8")
    assert verify(lines[1], "beta")


@pytest.mark.parametrize("user", ["", "a:b", "a b"])
def test_rejects_bad_usernames(user: str) -> None:
    with pytest.raises(ValueError):
        hash_line(user, "p")


def test_rejects_empty_input(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        hash_line("u", "")
    with pytest.raises(ValueError):
        write_password_file(tmp_path / "pw", {})
