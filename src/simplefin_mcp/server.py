"""MCP server: read-only tools over cached SimpleFIN data."""

from __future__ import annotations

import hmac
import ipaddress
import logging
from typing import Annotated, Any

from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from pydantic import Field

from .cache import AccountsCache
from .config import Config
from .report import accounts_list, balances, health

log = logging.getLogger("simplefin_mcp")

READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=True)

INSTRUCTIONS = """\
Read-only access to bank and card balances aggregated by SimpleFIN Bridge.
Data is cached (normally refreshed a few times a day) because the Bridge allows only
about 24 requests per day; every response says how old the data is. Balances are
strings in the account's currency. Nothing here can move money.
"""


def build_server(cfg: Config, cache: AccountsCache | None = None) -> MCPServer:
    cache = cache or AccountsCache(cfg)
    mcp = MCPServer("simplefin", instructions=INSTRUCTIONS, version=__import__("simplefin_mcp").__version__)

    def _no_data(result) -> dict[str, Any]:
        return {"error": result.error or {"message": "No data available yet."}, "data_source": result.source_info()}

    @mcp.tool(annotations=READ_ONLY)
    def list_accounts(
        institution: Annotated[
            str | None, Field(description="Optional filter: substring of institution/connection name or id")
        ] = None,
    ) -> dict[str, Any]:
        """List accounts: institution, account name, account id and currency (no balances)."""
        result = cache.get()
        if result.account_set is None:
            return _no_data(result)
        return {"accounts": accounts_list(result.account_set, institution), "data_source": result.source_info()}

    @mcp.tool(annotations=READ_ONLY)
    def get_balances(
        account: Annotated[str | None, Field(description="Optional filter: exact account id or name substring")] = None,
        institution: Annotated[
            str | None, Field(description="Optional filter: substring of institution/connection name or id")
        ] = None,
    ) -> dict[str, Any]:
        """Current balance, available balance and balance date for each account.

        Each account has `stale: true` when its balance-date is older than the configured threshold.
        """
        result = cache.get()
        if result.account_set is None:
            return _no_data(result)
        rows = balances(result.account_set, result.now, cfg.stale_after_hours, account, institution)
        return {"accounts": rows, "data_source": result.source_info()}

    @mcp.tool(annotations=READ_ONLY)
    def healthcheck(
        refresh: Annotated[
            bool,
            Field(
                description="Try a fresh request even if the cache is still valid. Still subject to the "
                "minimum refresh interval and daily request limit."
            ),
        ] = False,
    ) -> dict[str, Any]:
        """Health of the SimpleFIN link: does the Access URL authenticate, did the request succeed, how stale
        each account's balance-date is, and any errors SimpleFIN reported (e.g. a bank needing
        re-authentication). Status per connection and overall: ok / stale / error. Says whether cached data was used.
        """
        result = cache.get(force=refresh)
        return health(
            result.account_set,
            now=result.now,
            stale_after_hours=cfg.stale_after_hours,
            request_error=result.error,
            source=result.source_info(),
        )

    return mcp


# -- HTTP transport ------------------------------------------------------------


class BearerAuth:
    """Pure-ASGI middleware requiring ``Authorization: Bearer <token>`` on every HTTP request."""

    def __init__(self, app, token: str):
        self.app = app
        self._token = token.encode()

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        header = dict(scope.get("headers") or []).get(b"authorization", b"")
        scheme, _, value = header.partition(b" ")
        if scheme.lower() == b"bearer" and hmac.compare_digest(value.strip(), self._token):
            return await self.app(scope, receive, send)
        await send(
            {
                "type": "http.response.start",
                "status": 401,
                "headers": [(b"content-type", b"application/json"), (b"www-authenticate", b'Bearer realm="simplefin-mcp"')],
            }
        )
        await send({"type": "http.response.body", "body": b'{"error":"unauthorized"}'})


def _is_loopback(host: str) -> bool:
    if host in ("localhost",):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


LOOPBACK_HOSTS = ["127.0.0.1:*", "localhost:*", "[::1]:*", "127.0.0.1", "localhost"]


def _host_part(h: str) -> str:
    h = h[:-2] if h.endswith(":*") else h
    if h.startswith("["):
        return h[1 : h.index("]")]
    return h.rsplit(":", 1)[0] if h.count(":") == 1 else h


def build_http_app(cfg: Config, *, allow_no_auth: bool = False, cache: AccountsCache | None = None):
    token = cfg.http_token()
    # Reachable from the network if bound off-loopback, or if a reverse proxy forwards a public name.
    exposed = not _is_loopback(cfg.http_host) or any(not _is_loopback(_host_part(h)) for h in cfg.http_allowed_hosts)
    if not token and exposed and not allow_no_auth:
        raise SystemExit(
            "Refusing to serve a network-reachable endpoint without a bearer token. Set "
            "http_token_file (or pass --allow-no-auth if you really mean it)."
        )
    if token and len(token) < 24:
        raise SystemExit("The bearer token is too short; use at least 24 characters (e.g. `openssl rand -hex 32`).")

    if cfg.http_allowed_hosts:
        # A name listed without a port matches it with or without one (mcp.example.com, mcp.example.com:443).
        expanded = [x for h in cfg.http_allowed_hosts for x in ((h,) if ":" in h else (h, f"{h}:*"))]
        hosts = list(dict.fromkeys([*expanded, *LOOPBACK_HOSTS]))
        security = TransportSecuritySettings(enable_dns_rebinding_protection=True, allowed_hosts=hosts)
        log.info("accepting Host headers: %s", ", ".join(hosts))
    elif _is_loopback(cfg.http_host):
        security = None  # SDK default: loopback-only Host/Origin checks
        log.info("accepting only loopback Host headers; set http_allowed_hosts when behind a reverse proxy")
    else:
        security = TransportSecuritySettings(enable_dns_rebinding_protection=False)

    mcp = build_server(cfg, cache)
    app = mcp.streamable_http_app(
        streamable_http_path=cfg.http_path,
        stateless_http=True,
        json_response=True,
        transport_security=security,
        host=cfg.http_host,
    )
    return BearerAuth(app, token) if token else app


def run_http(cfg: Config, *, allow_no_auth: bool = False) -> None:
    import uvicorn

    app = build_http_app(cfg, allow_no_auth=allow_no_auth)
    log.info("listening on http://%s:%s%s", cfg.http_host, cfg.http_port, cfg.http_path)
    # access_log off: request lines carry nothing secret, but there is no need to keep them.
    uvicorn.run(app, host=cfg.http_host, port=cfg.http_port, access_log=False, log_level="info")


def run_stdio(cfg: Config) -> None:
    build_server(cfg).run("stdio")
