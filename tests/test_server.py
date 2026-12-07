import json

import pytest
from starlette.testclient import TestClient

from simplefin_mcp.cache import AccountsCache
from simplefin_mcp.server import build_http_app, build_server

TOKEN = "t" * 40


@pytest.fixture
def cache(cfg, v2_payload, clock):
    return AccountsCache(cfg, fetcher=lambda c: v2_payload, clock=clock)


def _structured(result):
    if result.structured_content is not None:
        return result.structured_content.get("result", result.structured_content)
    return json.loads(result.content[0].text)


async def test_tools_registered_read_only(cfg, cache):
    mcp = build_server(cfg, cache)
    tools = {t.name: t for t in await mcp.list_tools()}
    assert set(tools) == {"list_accounts", "get_balances", "healthcheck"}
    assert all(t.annotations.read_only_hint for t in tools.values())


async def test_tool_calls(cfg, cache):
    mcp = build_server(cfg, cache)
    out = _structured(await mcp.call_tool("get_balances", {"institution": "sample"}))
    assert [a["account_id"] for a in out["accounts"]] == ["ACT-3"]
    assert out["data_source"]["used_cache"] is False
    out = _structured(await mcp.call_tool("healthcheck", {}))
    assert out["overall"] == "ok" and out["data_source"]["used_cache"] is True
    out = _structured(await mcp.call_tool("list_accounts", {}))
    assert len(out["accounts"]) == 3


async def test_tool_output_never_contains_access_url(cfg, clock):
    cfg.access_url_file.parent.mkdir(parents=True)
    cfg.access_url_file.write_text("https://demo-user:s3cret-pass-XYZ@bridge.example.test/simplefin")

    def failing(c):
        from simplefin_mcp.client import FetchError

        raise FetchError("network", f"could not reach {c.access_url()}")

    mcp = build_server(cfg, AccountsCache(cfg, fetcher=failing, clock=clock))
    for name in ("healthcheck", "get_balances", "list_accounts"):
        result = await mcp.call_tool(name, {})
        text = json.dumps(result.model_dump(mode="json"))
        assert "s3cret" not in text and "demo-user" not in text


def _rpc(client, headers):
    return client.post(
        "/mcp",
        headers={"accept": "application/json, text/event-stream", **headers},
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}},
        },
    )


def test_http_requires_bearer_token(cfg, cache):
    cfg._http_token = TOKEN
    cfg.http_host = "0.0.0.0"
    app = build_http_app(cfg, cache=cache)
    with TestClient(app) as client:
        assert _rpc(client, {}).status_code == 401
        assert _rpc(client, {"authorization": "Bearer wrong"}).status_code == 401
        r = _rpc(client, {"authorization": f"Bearer {TOKEN}"})
        assert r.status_code == 200, r.text
        assert "serverInfo" in r.text


def test_http_refuses_lan_bind_without_token(cfg, cache):
    cfg.http_host = "0.0.0.0"
    with pytest.raises(SystemExit):
        build_http_app(cfg, cache=cache)
    build_http_app(cfg, cache=cache, allow_no_auth=True)  # explicit opt-out works


def test_http_short_token_rejected(cfg, cache):
    cfg._http_token = "short"
    with pytest.raises(SystemExit):
        build_http_app(cfg, cache=cache)


def _init(client, host, token=TOKEN):
    return client.post(
        "/mcp",
        headers={
            "host": host,
            "accept": "application/json, text/event-stream",
            **({"authorization": f"Bearer {token}"} if token else {}),
        },
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}},
        },
    )


def test_behind_proxy_accepts_forwarded_host(cfg, cache):
    """Loopback bind + a reverse proxy forwarding its public Host."""
    cfg._http_token = TOKEN
    cfg.http_allowed_hosts = ["mcp.example.test", "192.0.2.10"]
    with TestClient(build_http_app(cfg, cache=cache)) as client:
        assert _init(client, "mcp.example.test").status_code == 200
        assert _init(client, "192.0.2.10").status_code == 200
        assert _init(client, "mcp.example.test:443").status_code == 200
        assert _init(client, "127.0.0.1:8790").status_code == 200  # local request
        assert _init(client, "evil.example").status_code == 421  # DNS-rebinding protection
        assert _init(client, "mcp.example.test", token=None).status_code == 401


def test_proxied_names_require_token(cfg, cache):
    cfg.http_allowed_hosts = ["mcp.example.test"]  # loopback bind, but reachable through the proxy
    with pytest.raises(SystemExit):
        build_http_app(cfg, cache=cache)


def test_plain_loopback_needs_no_token(cfg, cache):
    with TestClient(build_http_app(cfg, cache=cache)) as client:
        assert _init(client, "127.0.0.1:8790", token=None).status_code == 200
        assert _init(client, "mcp.example.test", token=None).status_code == 421
