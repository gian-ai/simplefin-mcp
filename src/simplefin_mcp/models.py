"""Parse SimpleFIN ``/accounts`` responses (protocol v2, with v1 fallbacks).

v2 (https://www.simplefin.org/protocol.html): top-level ``errlist`` (structured
errors), deprecated ``errors`` (strings), ``connections`` and ``accounts`` with
``conn_id``. v1 responses have no ``connections``; each account carries an
``org`` object instead. Both are accepted so a server-side default change does
not break us.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any

from .redaction import sanitize


class ParseError(ValueError):
    pass


@dataclass(frozen=True)
class Connection:
    conn_id: str
    name: str
    org_id: str | None = None
    org_url: str | None = None


@dataclass(frozen=True)
class Account:
    id: str
    name: str
    conn_id: str
    currency: str
    balance: str
    available_balance: str | None
    balance_date: int | None  # unix epoch seconds


@dataclass(frozen=True)
class SfError:
    code: str
    msg: str
    conn_id: str | None = None
    account_id: str | None = None

    @property
    def prefix(self) -> str:
        """``con.auth`` -> ``con``. Unknown subcodes are treated as the bare prefix."""
        return self.code.split(".", 1)[0] if self.code else "gen"


@dataclass
class AccountSet:
    connections: dict[str, Connection]
    accounts: list[Account]
    errlist: list[SfError] = field(default_factory=list)
    messages: list[str] = field(default_factory=list)  # deprecated `errors` strings


def _str(v: Any) -> str | None:
    if v is None:
        return None
    return sanitize(v, limit=200)


def _decimal_str(v: Any, what: str) -> str:
    try:
        return str(Decimal(str(v).strip()))
    except (InvalidOperation, ValueError) as e:
        raise ParseError(f"{what} is not a number") from e


def _epoch(v: Any) -> int | None:
    if v is None or v == "":
        return None
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return None


def parse_account_set(payload: Any) -> AccountSet:
    if not isinstance(payload, dict):
        raise ParseError("response is not a JSON object")

    connections: dict[str, Connection] = {}
    for c in payload.get("connections") or []:
        if not isinstance(c, dict) or not c.get("conn_id"):
            continue
        cid = str(c["conn_id"])
        connections[cid] = Connection(
            conn_id=cid,
            name=_str(c.get("name")) or cid,
            org_id=_str(c.get("org_id")),
            org_url=_str(c.get("org_url")),
        )

    accounts: list[Account] = []
    parse_errors: list[SfError] = []
    raw_accounts = payload.get("accounts")
    if raw_accounts is None:
        raw_accounts = []
    if not isinstance(raw_accounts, list):
        raise ParseError("'accounts' is not a list")
    for a in raw_accounts:
        if not isinstance(a, dict) or not a.get("id"):
            continue
        conn_id = a.get("conn_id")
        if not conn_id:
            # v1: synthesize a connection from the org object.
            org = a.get("org") or {}
            conn_id = str(org.get("id") or org.get("domain") or org.get("name") or "unknown")
            if conn_id not in connections:
                connections[conn_id] = Connection(
                    conn_id=conn_id,
                    name=_str(org.get("name")) or _str(org.get("domain")) or conn_id,
                    org_id=_str(org.get("id")),
                    org_url=_str(org.get("domain") or org.get("url")),
                )
        conn_id = str(conn_id)
        if conn_id not in connections:
            connections[conn_id] = Connection(conn_id=conn_id, name=conn_id)
        avail = a.get("available-balance")
        try:
            accounts.append(
                Account(
                    id=str(a["id"]),
                    name=_str(a.get("name")) or str(a["id"]),
                    conn_id=conn_id,
                    currency=_str(a.get("currency")) or "",
                    balance=_decimal_str(a.get("balance"), "balance"),
                    available_balance=None if avail in (None, "") else _decimal_str(avail, "available-balance"),
                    balance_date=_epoch(a.get("balance-date")),
                )
            )
        except ParseError as e:
            # One malformed account should not hide the others; surface it as an account error.
            parse_errors.append(SfError(code="act.parse", msg=str(e), conn_id=conn_id, account_id=str(a["id"])))

    errlist: list[SfError] = []
    for e in payload.get("errlist") or []:
        if isinstance(e, dict):
            errlist.append(
                SfError(
                    code=_str(e.get("code")) or "gen.",
                    msg=_str(e.get("msg")) or "",
                    conn_id=_str(e.get("conn_id")),
                    account_id=_str(e.get("account_id")),
                )
            )
        elif isinstance(e, str):
            errlist.append(SfError(code="gen.", msg=sanitize(e)))

    errlist.extend(parse_errors)

    messages = [sanitize(m) for m in (payload.get("errors") or []) if isinstance(m, str) and m.strip()]
    # Avoid reporting the same text twice when a server fills both fields.
    seen = {e.msg for e in errlist}
    messages = [m for m in messages if m not in seen]

    return AccountSet(connections=connections, accounts=accounts, errlist=errlist, messages=messages)
