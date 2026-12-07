from conftest import HOUR, NOW

from simplefin_mcp.models import parse_account_set
from simplefin_mcp.report import accounts_list, assign_errors, balances, health, is_stale

SRC = {"used_cache": False}


def _health(payload, request_error=None, stale=36):
    aset = parse_account_set(payload) if payload is not None else None
    return health(aset, now=NOW, stale_after_hours=stale, request_error=request_error, source=SRC)


def _conn(report, cid):
    return next(c for c in report["connections"] if c["conn_id"] == cid)


# -- staleness ---------------------------------------------------------------


def test_staleness_threshold_boundary(v2_payload):
    aset = parse_account_set(v2_payload)
    a = aset.accounts[0]  # 2h old
    assert not is_stale(a, NOW, 2.0)  # exactly at the threshold is not stale
    assert is_stale(a, NOW, 1.9)


def test_missing_balance_date_is_stale(v2_payload):
    del v2_payload["accounts"][0]["balance-date"]
    a = parse_account_set(v2_payload).accounts[0]
    assert is_stale(a, NOW, 1000)


def test_future_balance_date_is_not_negative(v2_payload):
    v2_payload["accounts"][0]["balance-date"] = int(NOW + HOUR)
    rows = balances(parse_account_set(v2_payload), NOW, 36)
    assert rows[0]["balance_age_hours"] == 0.0 and rows[0]["stale"] is False


# -- health statuses ----------------------------------------------------------


def test_all_ok(v2_payload):
    r = _health(v2_payload)
    assert r["overall"] == "ok"
    assert r["access_url"] == {"authenticates": "ok", "request_ok": True, "error": None}
    assert {c["status"] for c in r["connections"]} == {"ok"}
    assert r["summary"] == {"ok": 2, "stale": 0, "error": 0}
    assert r["data_source"] == SRC


def test_one_stale_connection(v2_payload):
    v2_payload["accounts"][2]["balance-date"] = int(NOW - 50 * HOUR)  # Sample Bank card
    r = _health(v2_payload)
    assert _conn(r, "CON-BBB")["status"] == "stale"
    assert _conn(r, "CON-AAA")["status"] == "ok"
    assert r["overall"] == "stale"
    assert _conn(r, "CON-BBB")["accounts"][0]["age_hours"] == 50.0


def test_configurable_threshold(v2_payload):
    r = _health(v2_payload, stale=2.5)
    assert _conn(r, "CON-AAA")["status"] == "stale"  # savings is 3h old
    assert _conn(r, "CON-BBB")["status"] == "ok"


def test_con_auth_error_maps_to_connection(v2_payload):
    v2_payload["errlist"] = [{"code": "con.auth", "msg": "Re-authenticate with Sample Bank", "conn_id": "CON-BBB"}]
    r = _health(v2_payload)
    bbb = _conn(r, "CON-BBB")
    assert bbb["status"] == "error"
    assert bbb["errors"] == [{"code": "con.auth", "message": "Re-authenticate with Sample Bank", "conn_id": "CON-BBB"}]
    assert _conn(r, "CON-AAA")["status"] == "ok"
    assert r["overall"] == "error"
    assert r["general_errors"] == []


def test_error_outranks_stale(v2_payload):
    v2_payload["accounts"][2]["balance-date"] = int(NOW - 99 * HOUR)
    v2_payload["errlist"] = [{"code": "con.auth", "msg": "x", "conn_id": "CON-BBB"}]
    assert _conn(_health(v2_payload), "CON-BBB")["status"] == "error"


def test_account_error_maps_via_owner(v2_payload):
    v2_payload["errlist"] = [{"code": "act.failed", "msg": "Try again later", "account_id": "ACT-2"}]
    aset = parse_account_set(v2_payload)
    by_conn, general = assign_errors(aset)
    assert by_conn["CON-AAA"][0]["account_id"] == "ACT-2"
    assert general == []
    rows = {r["account_id"]: r for r in balances(aset, NOW, 36)}
    assert rows["ACT-2"]["errors"] and not rows["ACT-1"]["errors"]


def test_general_error_makes_overall_error(v2_payload):
    v2_payload["errlist"] = [{"code": "gen.api", "msg": "Bad parameter"}]
    r = _health(v2_payload)
    assert r["general_errors"] == [{"code": "gen.api", "message": "Bad parameter"}]
    assert {c["status"] for c in r["connections"]} == {"ok"}
    assert r["overall"] == "error"


def test_unknown_conn_id_falls_back_to_general(v2_payload):
    v2_payload["errlist"] = [{"code": "con.", "msg": "?", "conn_id": "CON-ZZZ"}]
    assert _health(v2_payload)["general_errors"][0]["conn_id"] == "CON-ZZZ"


def test_deprecated_message_attributed_by_name(v1_payload):
    r = _health(v1_payload)
    bank = next(c for c in r["connections"] if c["institution"] == "Sample Bank")
    cu = next(c for c in r["connections"] if c["institution"] == "Example Credit Union")
    assert bank["status"] == "error" and bank["errors"][0]["code"] == "message"
    assert cu["status"] == "ok"


def test_unattributed_message_is_general(v2_payload):
    v2_payload["errors"] = ["You are approaching your daily request quota"]
    r = _health(v2_payload)
    assert r["general_errors"] == [{"code": "message", "message": "You are approaching your daily request quota"}]
    assert r["overall"] == "error"


def test_auth_failure_with_cached_data(v2_payload):
    err = {"kind": "auth", "status": 403, "message": "Authentication failed (403)"}
    r = _health(v2_payload, request_error=err)
    assert r["access_url"]["authenticates"] == "failed"
    assert r["access_url"]["request_ok"] is False
    assert r["overall"] == "error"
    assert len(r["connections"]) == 2  # still shows what the cached data says


def test_network_failure_auth_unknown(v2_payload):
    r = _health(v2_payload, request_error={"kind": "network", "status": None, "message": "timed out"})
    assert r["access_url"]["authenticates"] == "unknown"
    assert r["overall"] == "error"


def test_no_data_at_all():
    r = _health(None, request_error={"kind": "config", "status": None, "message": "No Access URL configured"})
    assert r["overall"] == "error"
    assert r["connections"] == []
    assert r["access_url"]["authenticates"] == "unknown"


def test_connection_without_accounts(v2_payload):
    v2_payload["accounts"] = [a for a in v2_payload["accounts"] if a["conn_id"] != "CON-BBB"]
    c = _conn(_health(v2_payload), "CON-BBB")
    assert c["status"] == "ok" and "note" in c


# -- list / balances filters --------------------------------------------------


def test_accounts_list_fields_and_filter(v2_payload):
    aset = parse_account_set(v2_payload)
    rows = accounts_list(aset)
    assert rows[0] == {
        "institution": "Example Credit Union",
        "conn_id": "CON-AAA",
        "org_url": "example-cu.test",
        "account_id": "ACT-1",
        "name": "Everyday Checking",
        "currency": "USD",
    }
    assert "balance" not in rows[0]
    assert [r["account_id"] for r in accounts_list(aset, "sample")] == ["ACT-3"]
    assert [r["account_id"] for r in accounts_list(aset, "CON-AAA")] == ["ACT-1", "ACT-2"]


def test_balances_filters(v2_payload):
    aset = parse_account_set(v2_payload)
    assert [r["account_id"] for r in balances(aset, NOW, 36, account="ACT-3")] == ["ACT-3"]
    assert [r["account_id"] for r in balances(aset, NOW, 36, account="savings")] == ["ACT-2"]
    assert [r["account_id"] for r in balances(aset, NOW, 36, institution="credit union")] == ["ACT-1", "ACT-2"]
    assert balances(aset, NOW, 36, account="savings", institution="sample") == []
    row = balances(aset, NOW, 36, account="ACT-1")[0]
    assert row["balance"] == "1234.56" and row["available_balance"] == "1200.00"
    assert row["balance_date"].endswith("Z") and row["balance_age_hours"] == 2.0
