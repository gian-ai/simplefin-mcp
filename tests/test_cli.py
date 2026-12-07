import base64
import io
import stat

import httpx
import respx
from conftest import FAKE_ACCESS_URL

from simplefin_mcp import cli

CLAIM_URL = "https://bridge.example.test/simplefin/claim/DEMO"
TOKEN = base64.b64encode(CLAIM_URL.encode()).decode()


def _args(tmp_path):
    """Keep every file under tmp_path, so the tests never touch a real install."""
    path = tmp_path / "cfg" / "access_url"
    flags = ["--config", str(tmp_path / "none.toml"), "--access-url-file", str(path), "--state-dir", str(tmp_path / "state")]
    return path, flags


@respx.mock
def test_claim_writes_private_file(monkeypatch, tmp_path, capsys):
    path, flags = _args(tmp_path)
    respx.post(CLAIM_URL).mock(return_value=httpx.Response(200, text=FAKE_ACCESS_URL))
    monkeypatch.setattr("sys.stdin", io.StringIO(TOKEN))
    assert cli.main([*flags, "claim", "--token-stdin"]) == 0
    assert path.read_text().strip() == FAKE_ACCESS_URL
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    out = capsys.readouterr()
    assert "s3cret" not in out.out + out.err

    # second claim refuses to overwrite without --force
    monkeypatch.setattr("sys.stdin", io.StringIO(TOKEN))
    assert cli.main([*flags, "claim", "--token-stdin"]) == 1


@respx.mock
def test_claim_failure_writes_nothing(monkeypatch, tmp_path):
    path, flags = _args(tmp_path)
    respx.post(CLAIM_URL).mock(return_value=httpx.Response(403))
    monkeypatch.setattr("sys.stdin", io.StringIO(TOKEN))
    assert cli.main([*flags, "claim", "--token-stdin"]) == 2
    assert not path.exists()


@respx.mock
def test_check_exit_codes(tmp_path, v2_payload, capsys):
    path, flags = _args(tmp_path)
    assert cli.main([*flags, "check"]) == 2  # no access URL yet
    path.parent.mkdir()
    path.write_text(FAKE_ACCESS_URL)
    path.chmod(0o600)
    for a in v2_payload["accounts"]:
        a["balance-date"] = 2_000_000_000  # in the future relative to "now": fresh
    respx.get("https://bridge.example.test/simplefin/accounts").mock(
        return_value=httpx.Response(200, json=v2_payload)
    )
    assert cli.main([*flags, "check"]) == 0
    assert "s3cret" not in capsys.readouterr().out
