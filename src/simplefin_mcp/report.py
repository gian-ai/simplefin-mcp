"""Turn a DataResult into tool output: account list, balances, health check.

Pure functions (no I/O), so the staleness and error-mapping rules are easy to test.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from .models import Account, AccountSet, Connection, SfError

OK, STALE, ERROR = "ok", "stale", "error"
_RANK = {OK: 0, STALE: 1, ERROR: 2}


def iso(ts: float | None) -> str | None:
    if ts is None:
        return None
    return datetime.fromtimestamp(ts, UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def worst(*statuses: str) -> str:
    return max(statuses, key=_RANK.__getitem__, default=OK)


def _matches(needle: str | None, *haystack: str | None) -> bool:
    if not needle:
        return True
    n = needle.casefold()
    return any(h and (n == h.casefold() or n in h.casefold()) for h in haystack)


def filter_accounts(
    aset: AccountSet, account: str | None = None, institution: str | None = None
) -> list[tuple[Account, Connection]]:
    out = []
    for a in aset.accounts:
        conn = aset.connections[a.conn_id]
        if account and not (a.id == account or _matches(account, a.name)):
            continue
        if not _matches(institution, conn.name, conn.conn_id, conn.org_id, conn.org_url):
            continue
        out.append((a, conn))
    return out


def account_age_hours(a: Account, now: float) -> float | None:
    if a.balance_date is None:
        return None
    return round(max(0.0, now - a.balance_date) / 3600, 1)


def is_stale(a: Account, now: float, stale_after_hours: float) -> bool:
    """A missing balance-date counts as stale: we cannot vouch for the number."""
    age = account_age_hours(a, now)
    return age is None or age > stale_after_hours


def _err_dict(e: SfError) -> dict[str, Any]:
    d: dict[str, Any] = {"code": e.code, "message": e.msg}
    if e.conn_id:
        d["conn_id"] = e.conn_id
    if e.account_id:
        d["account_id"] = e.account_id
    return d


def assign_errors(aset: AccountSet) -> tuple[dict[str, list[dict[str, Any]]], list[dict[str, Any]]]:
    """Map errlist entries and deprecated ``errors`` strings to connections.

    - ``conn_id`` present -> that connection.
    - only ``account_id`` -> the connection owning that account.
    - deprecated strings -> a connection whose name appears in the text.
    - anything else -> general (applies to the whole Access URL).
    """
    by_conn: dict[str, list[dict[str, Any]]] = {cid: [] for cid in aset.connections}
    general: list[dict[str, Any]] = []
    owner = {a.id: a.conn_id for a in aset.accounts}
    for e in aset.errlist:
        cid = e.conn_id if e.conn_id in by_conn else owner.get(e.account_id or "")
        (by_conn[cid] if cid else general).append(_err_dict(e))
    for msg in aset.messages:
        hits = [c.conn_id for c in aset.connections.values() if c.name and c.name.casefold() in msg.casefold()]
        if hits:
            for cid in hits:
                by_conn[cid].append({"code": "message", "message": msg})
        else:
            general.append({"code": "message", "message": msg})
    return by_conn, general


# -- tool payloads -----------------------------------------------------------


def accounts_list(aset: AccountSet, institution: str | None = None) -> list[dict[str, Any]]:
    return [
        {
            "institution": conn.name,
            "conn_id": conn.conn_id,
            "org_url": conn.org_url,
            "account_id": a.id,
            "name": a.name,
            "currency": a.currency,
        }
        for a, conn in filter_accounts(aset, institution=institution)
    ]


def balances(
    aset: AccountSet, now: float, stale_after_hours: float, account: str | None = None, institution: str | None = None
) -> list[dict[str, Any]]:
    by_conn, _ = assign_errors(aset)
    rows = []
    for a, conn in filter_accounts(aset, account, institution):
        errs = [e for e in by_conn.get(conn.conn_id, []) if e.get("account_id") in (None, a.id)]
        rows.append(
            {
                "institution": conn.name,
                "conn_id": conn.conn_id,
                "account_id": a.id,
                "name": a.name,
                "currency": a.currency,
                "balance": a.balance,
                "available_balance": a.available_balance,
                "balance_date": iso(a.balance_date),
                "balance_age_hours": account_age_hours(a, now),
                "stale": is_stale(a, now, stale_after_hours),
                "errors": errs,
            }
        )
    return rows


def health(
    aset: AccountSet | None,
    *,
    now: float,
    stale_after_hours: float,
    request_error: dict[str, Any] | None,
    source: dict[str, Any],
) -> dict[str, Any]:
    """Per-connection ok/stale/error plus an overall status.

    Connection status: error if any error is attributed to it; else stale if any
    account's balance-date is older than the threshold (or missing); else ok.

    Overall: error if the latest request failed, there is no data, or there are
    general errors; else the worst connection status.
    """
    auth = "unknown"
    if request_error and request_error.get("kind") == "auth":
        auth = "failed"
    elif aset is not None and not request_error:
        auth = "ok"

    report: dict[str, Any] = {
        "overall": ERROR,
        "checked_at": iso(now),
        "stale_after_hours": stale_after_hours,
        "access_url": {
            "authenticates": auth,
            "request_ok": request_error is None and aset is not None,
            "error": request_error,
        },
        "data_source": {k: v for k, v in source.items() if k != "last_request_error"},
        "general_errors": [],
        "connections": [],
    }
    if aset is None:
        return report

    by_conn, general = assign_errors(aset)
    report["general_errors"] = general
    statuses = []
    for conn in sorted(aset.connections.values(), key=lambda c: c.name.casefold()):
        accts = [a for a in aset.accounts if a.conn_id == conn.conn_id]
        rows = [
            {
                "account_id": a.id,
                "name": a.name,
                "balance_date": iso(a.balance_date),
                "age_hours": account_age_hours(a, now),
                "stale": is_stale(a, now, stale_after_hours),
            }
            for a in accts
        ]
        errs = by_conn[conn.conn_id]
        status = ERROR if errs else STALE if any(r["stale"] for r in rows) else OK
        statuses.append(status)
        entry: dict[str, Any] = {
            "institution": conn.name,
            "conn_id": conn.conn_id,
            "status": status,
            "errors": errs,
            "accounts": rows,
        }
        if not accts:
            entry["note"] = "No accounts returned for this connection."
        report["connections"].append(entry)

    overall = worst(*statuses)
    if request_error or general:
        overall = ERROR
    report["overall"] = overall
    report["summary"] = {s: statuses.count(s) for s in (OK, STALE, ERROR)}
    return report
