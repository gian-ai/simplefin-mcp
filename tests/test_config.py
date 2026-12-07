"""Secret files: warn about loose permissions only when the file is ours to fix."""

import os

from simplefin_mcp.config import Config

VALUE = "made-up-token-0123456789abcdef"


def _cfg(tmp_path):
    f = tmp_path / "token"
    f.write_text(VALUE)
    f.chmod(0o440)
    return Config(http_token_file=f)


def test_group_readable_secret_warns(tmp_path, capsys):
    assert _cfg(tmp_path).http_token() == VALUE
    assert "readable by other users" in capsys.readouterr().err


def test_file_owned_by_another_account_does_not_warn(tmp_path, capsys, monkeypatch):
    cfg = _cfg(tmp_path)
    uid = os.getuid()
    monkeypatch.setattr("simplefin_mcp.config.os.getuid", lambda: uid + 1)
    assert cfg.http_token() == VALUE
    assert capsys.readouterr().err == ""
