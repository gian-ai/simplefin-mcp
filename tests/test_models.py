import pytest

from simplefin_mcp.models import ParseError, SfError, parse_account_set


def test_parse_v2(v2_payload):
    aset = parse_account_set(v2_payload)
    assert set(aset.connections) == {"CON-AAA", "CON-BBB"}
    assert aset.connections["CON-AAA"].name == "Example Credit Union"
    assert aset.connections["CON-AAA"].org_url == "example-cu.test"
    a1 = next(a for a in aset.accounts if a.id == "ACT-1")
    assert (a1.balance, a1.available_balance, a1.currency, a1.conn_id) == ("1234.56", "1200.00", "USD", "CON-AAA")
    a2 = next(a for a in aset.accounts if a.id == "ACT-2")
    assert a2.available_balance is None  # omitted means "same as balance"
    assert isinstance(a2.balance_date, int)
    assert aset.errlist == [] and aset.messages == []


def test_parse_v1_synthesizes_connections(v1_payload):
    aset = parse_account_set(v1_payload)
    names = {c.name for c in aset.connections.values()}
    assert names == {"Example Credit Union", "Sample Bank"}
    a1 = next(a for a in aset.accounts if a.id == "ACT-1")
    assert a1.available_balance is None  # empty string treated as absent
    assert aset.messages == ["Connection to Sample Bank may need attention"]


def test_balances_keep_precision():
    aset = parse_account_set(
        {"accounts": [{"id": "A", "name": "n", "conn_id": "C", "currency": "USD", "balance": "0.10", "balance-date": 1}]}
    )
    assert aset.accounts[0].balance == "0.10"


def test_errlist_parsing_and_prefix(v2_payload):
    v2_payload["errlist"] = [
        {"code": "con.auth", "msg": "Please re-authenticate", "conn_id": "CON-BBB"},
        {"code": "act.failed", "msg": "Try later", "account_id": "ACT-2"},
        {"code": "gen.weird-new-thing", "msg": "Hmm"},
    ]
    v2_payload["errors"] = ["Please re-authenticate", "A distinct deprecated message"]
    aset = parse_account_set(v2_payload)
    assert [e.prefix for e in aset.errlist] == ["con", "act", "gen"]
    assert aset.errlist[0].conn_id == "CON-BBB"
    # duplicate text in deprecated `errors` is dropped
    assert aset.messages == ["A distinct deprecated message"]


def test_malformed_account_becomes_error_not_crash(v2_payload):
    v2_payload["accounts"][0]["balance"] = "not-a-number"
    aset = parse_account_set(v2_payload)
    assert "ACT-1" not in {a.id for a in aset.accounts}
    assert SfError(code="act.parse", msg="balance is not a number", conn_id="CON-AAA", account_id="ACT-1") in aset.errlist


def test_messages_are_sanitized():
    aset = parse_account_set(
        {"accounts": [], "errors": ["bad\x00thing at https://user:pw@host.test/x", "   "]}
    )
    assert aset.messages == ["bad thing at https://***@host.test/x"]


@pytest.mark.parametrize("payload", [[], "x", {"accounts": "nope"}])
def test_rejects_garbage(payload):
    with pytest.raises(ParseError):
        parse_account_set(payload)


def test_missing_lists_are_empty():
    aset = parse_account_set({})
    assert aset.accounts == [] and aset.connections == {}
