"""Minimal read-only SimpleFIN HTTP client.

Only two requests exist here: the one-time claim (POST to the claim URL decoded
from a setup token) and ``GET {access_url}/accounts``. Nothing can move money:
the SimpleFIN protocol is read-only.

The Access URL's credentials are split off and sent as HTTP Basic auth, so the
URL that httpx sees, logs or puts in exception messages never contains them.
"""

from __future__ import annotations

import base64
import binascii
import logging
from typing import Any
from urllib.parse import urlsplit

import httpx

from . import __version__
from .redaction import AccessCredentials, parse_access_url, redact

# httpx logs every request URL at INFO. Our URLs carry no credentials, but keep it quiet anyway.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)

USER_AGENT = f"simplefin-mcp/{__version__}"


class FetchError(Exception):
    """A failed request to SimpleFIN. ``kind`` is one of:
    auth (403), payment (402), http (other status), network, parse, config."""

    def __init__(self, kind: str, message: str, status: int | None = None):
        super().__init__(redact(message))
        self.kind = kind
        self.status = status

    def as_dict(self) -> dict[str, Any]:
        return {"kind": self.kind, "status": self.status, "message": str(self)}


def decode_setup_token(token: str) -> str:
    """A setup token is a base64-encoded claim URL."""
    raw = "".join(token.split())
    if not raw:
        raise ValueError("setup token is empty")
    raw += "=" * (-len(raw) % 4)
    try:
        url = base64.b64decode(raw, altchars=b"-_" if ("-" in raw or "_" in raw) else None, validate=True).decode()
    except (binascii.Error, UnicodeDecodeError) as e:
        raise ValueError("setup token is not valid base64") from e
    parts = urlsplit(url.strip())
    if parts.scheme != "https" or not parts.hostname:
        raise ValueError("setup token does not decode to an https:// claim URL")
    return url.strip()


def claim_access_url(setup_token: str, *, timeout: float = 30.0, transport: httpx.BaseTransport | None = None) -> str:
    """Exchange a setup token for an Access URL. Works exactly once per token."""
    claim_url = decode_setup_token(setup_token)
    with httpx.Client(timeout=timeout, transport=transport, headers={"User-Agent": USER_AGENT}) as c:
        try:
            r = c.post(claim_url, headers={"Content-Length": "0"})
        except httpx.HTTPError as e:
            raise FetchError("network", f"claim request failed: {type(e).__name__}") from None
    if r.status_code == 403:
        raise FetchError(
            "auth",
            "Claim refused (403): the setup token is invalid or was already claimed. If you did not "
            "claim it yourself, disable it in SimpleFIN Bridge and create a new one.",
            403,
        )
    if r.status_code != 200:
        raise FetchError("http", f"claim failed with HTTP {r.status_code}", r.status_code)
    access_url = r.text.strip()
    parse_access_url(access_url)  # validate shape; raises ValueError without echoing it
    return access_url


def fetch_accounts(
    creds: AccessCredentials,
    *,
    timeout: float = 60.0,
    transport: httpx.BaseTransport | None = None,
) -> dict[str, Any]:
    """``GET /accounts?version=2&balances-only=1`` for all accounts.

    Always asks for every account in one request: the Bridge keeps a separate
    quota for each ``account=`` filter, so filtering is done locally instead.
    """
    params = {"version": "2", "balances-only": "1"}
    try:
        with httpx.Client(
            timeout=timeout,
            transport=transport,
            auth=httpx.BasicAuth(creds.username, creds.password),
            headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
            follow_redirects=False,
        ) as c:
            r = c.get(f"{creds.base_url}/accounts", params=params)
    except httpx.TimeoutException:
        raise FetchError("network", "request to SimpleFIN timed out") from None
    except httpx.HTTPError as e:
        raise FetchError("network", f"request to SimpleFIN failed: {type(e).__name__}: {e}") from None

    if r.status_code == 403:
        raise FetchError(
            "auth",
            "Authentication failed (403): the Access URL was revoked or is wrong. "
            "Create a new setup token in SimpleFIN Bridge and run `simplefin-mcp claim --force`.",
            403,
        )
    if r.status_code == 402:
        raise FetchError("payment", "SimpleFIN Bridge returned 402 Payment Required (subscription lapsed?)", 402)
    if r.status_code != 200:
        raise FetchError("http", f"SimpleFIN returned HTTP {r.status_code}", r.status_code)
    try:
        return r.json()
    except ValueError:
        raise FetchError("parse", "SimpleFIN returned a response that is not JSON", 200) from None
