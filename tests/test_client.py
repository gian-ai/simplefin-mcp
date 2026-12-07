import base64
import logging

import httpx
import pytest
import respx
from conftest import FAKE_ACCESS_URL

from simplefin_mcp.client import FetchError, claim_access_url, decode_setup_token, fetch_accounts
from simplefin_mcp.redaction import parse_access_url, redact

BASE = "https://bridge.example.test/simplefin"
CREDS = parse_access_url(FAKE_ACCESS_URL)


def test_parse_access_url_splits_credentials():
    assert CREDS.base_url == BASE
    assert (CREDS.username, CREDS.password) == ("demo-user", "s3cret-pass-XYZ")
    assert "s3cret" not in repr(CREDS)


@pytest.mark.parametrize("bad", ["http://u:p@h.test/x", "https://h.test/x", "nonsense"])
def test_parse_access_url_rejects(bad):
    with pytest.raises(ValueError) as e:
        parse_access_url(bad)
    assert "p@" not in str(e.value)


def test_redact():
    assert redact(f"failed for {FAKE_ACCESS_URL}/accounts") == "failed for https://***@bridge.example.test/simplefin/accounts"


@respx.mock
def test_fetch_sends_basic_auth_and_params(v2_payload, caplog):
    caplog.set_level(logging.DEBUG)
    route = respx.get(f"{BASE}/accounts").mock(return_value=httpx.Response(200, json=v2_payload))
    assert fetch_accounts(CREDS) == v2_payload
    req = route.calls.last.request
    assert req.url.params["version"] == "2"
    assert req.url.params["balances-only"] == "1"
    assert "account" not in req.url.params  # per-account filters have their own quota; filter locally
    assert req.url.userinfo == b""
    expected = "Basic " + base64.b64encode(b"demo-user:s3cret-pass-XYZ").decode()
    assert req.headers["authorization"] == expected
    assert "s3cret" not in caplog.text


@pytest.mark.parametrize(
    "status,kind",
    [(403, "auth"), (402, "payment"), (500, "http"), (429, "http")],
)
@respx.mock
def test_fetch_status_mapping(status, kind):
    respx.get(f"{BASE}/accounts").mock(return_value=httpx.Response(status))
    with pytest.raises(FetchError) as e:
        fetch_accounts(CREDS)
    assert e.value.kind == kind and e.value.status == status
    assert "s3cret" not in str(e.value)


@respx.mock
def test_fetch_network_error_has_no_secret():
    respx.get(f"{BASE}/accounts").mock(side_effect=httpx.ConnectError("boom"))
    with pytest.raises(FetchError) as e:
        fetch_accounts(CREDS)
    assert e.value.kind == "network" and "s3cret" not in str(e.value)


@respx.mock
def test_fetch_timeout():
    respx.get(f"{BASE}/accounts").mock(side_effect=httpx.ReadTimeout("slow"))
    with pytest.raises(FetchError) as e:
        fetch_accounts(CREDS)
    assert e.value.kind == "network" and "timed out" in str(e.value)


@respx.mock
def test_fetch_non_json():
    respx.get(f"{BASE}/accounts").mock(return_value=httpx.Response(200, text="<html>"))
    with pytest.raises(FetchError) as e:
        fetch_accounts(CREDS)
    assert e.value.kind == "parse"


# -- claim ---------------------------------------------------------------------

CLAIM_URL = "https://bridge.example.test/simplefin/claim/DEMO-TOKEN-123"
SETUP_TOKEN = base64.b64encode(CLAIM_URL.encode()).decode()


def test_decode_setup_token():
    assert decode_setup_token(SETUP_TOKEN) == CLAIM_URL
    assert decode_setup_token(f"  {SETUP_TOKEN}\n") == CLAIM_URL
    unpadded = base64.urlsafe_b64encode(CLAIM_URL.encode()).decode().rstrip("=")
    assert decode_setup_token(unpadded) == CLAIM_URL


@pytest.mark.parametrize(
    "bad", ["", "!!!not base64!!!", base64.b64encode(b"http://insecure.test/claim/x").decode()]
)
def test_decode_setup_token_rejects(bad):
    with pytest.raises(ValueError):
        decode_setup_token(bad)


@respx.mock
def test_claim_success():
    route = respx.post(CLAIM_URL).mock(return_value=httpx.Response(200, text=FAKE_ACCESS_URL + "\n"))
    assert claim_access_url(SETUP_TOKEN) == FAKE_ACCESS_URL
    assert route.calls.last.request.content == b""


@respx.mock
def test_claim_already_used():
    respx.post(CLAIM_URL).mock(return_value=httpx.Response(403))
    with pytest.raises(FetchError) as e:
        claim_access_url(SETUP_TOKEN)
    assert e.value.kind == "auth" and "already claimed" in str(e.value)


@respx.mock
def test_claim_bad_response_not_echoed():
    respx.post(CLAIM_URL).mock(return_value=httpx.Response(200, text="http://u:leaky@h.test/x"))
    with pytest.raises(ValueError) as e:
        claim_access_url(SETUP_TOKEN)
    assert "leaky" not in str(e.value)
