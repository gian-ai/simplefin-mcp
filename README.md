# simplefin-mcp

A small MCP server that reads account balances from [SimpleFIN Bridge](https://beta-bridge.simplefin.org) and reports per-connection health. It is read-only. The SimpleFIN protocol has no way to move money, and this server only ever sends `GET /accounts` (plus the one-time claim, which `simplefin-mcp claim` does on its own).

**Tools**

| Tool | What it returns |
|---|---|
| `list_accounts(institution?)` | institution, conn_id, account id, name, currency (no balances) |
| `get_balances(account?, institution?)` | balance, available balance, balance date, age in hours, `stale` flag, errors for that account |
| `healthcheck(refresh=false)` | ok / stale / error per connection and overall: did the Access URL authenticate, did the request succeed, how old each account's `balance-date` is, SimpleFIN `errlist`/`errors` entries, and whether cached data was used |

Filters match a case-insensitive substring of the name, or an exact id.

## How it talks to SimpleFIN

Checked against the [protocol spec](https://www.simplefin.org/protocol.html) (v2.0.0 draft) and the [Bridge developer guide](https://beta-bridge.simplefin.org/info/developers) in December 2026:

- **Claim:** the setup token is a base64-encoded claim URL. `POST` to it with an empty body and the response body is the Access URL (`https://user:pass@host/simplefin`). This works **once**. A second claim returns 403. If you get a 403 on a token you never claimed, someone else did: disable it in the Bridge.
- **Data:** `GET {access_url}/accounts?version=2&balances-only=1`. The server always fetches all accounts in one request and filters locally, because the Bridge gives every `account=` filter its own quota. The `start-date`/`end-date`/`pending` parameters only affect transactions, which this server doesn't request.
- **Errors:** v2 responses carry `errlist` entries `{code, msg, conn_id?, account_id?}` with codes `gen.*`, `con.*` (e.g. `con.auth`: bank needs re-authentication) and `act.*`. The deprecated `errors` string array is also read, because the Bridge puts rate-limit warnings there. HTTP 403 means the Access URL is revoked or wrong, and 402 means payment is required.
- **Rate limits:** the Bridge expects **24 requests a day or fewer** and refreshes bank data about daily. Going past its warning level gets the Access Token disabled.
- **v1 fallback:** v1-shaped responses (an `org` object per account, no `connections`) are parsed as well.

### Caching and request budget

All reads go through one cache file (`~/.local/state/simplefin-mcp/accounts-cache.json`, mode 600):

1. A good response younger than `cache_ttl_minutes` (default **6h**) is reused.
2. No request is made within `min_refresh_interval_minutes` (default **30 min**) of the previous attempt, even with `healthcheck(refresh=true)`. This is also the back-off after a failure.
3. At most `max_requests_per_day` (default **12**) attempts per rolling 24h.
4. If a request fails, or returns something unparseable, the last good data is kept and served. The failure is reported in `data_source.last_request_error` and in the health check.

Every tool response includes `data_source` (`used_cache`, `fetched_at`, `data_age_minutes`, `requests_last_24h`, notes). A file lock makes an HTTP server and any stdio sessions of the same user share one cache and one budget.

### Health status rules

- **connection = error** if any `errlist` entry has its `conn_id`, or an `account_id` belonging to it, or if a deprecated `errors` message names the institution.
- **connection = stale** if any of its accounts has a `balance-date` older than `stale_after_hours` (default 36), or has none.
- **overall = error** if the latest request failed (auth, network, 402, …), if no data exists yet, or if there are general errors (`gen.*` or unattributed messages). Otherwise it is the worst connection status.

`simplefin-mcp check` prints the same report as JSON and exits **0** ok, **1** stale, **2** error, so it works for cron or uptime monitors.

### Connections that fail often

Some banks work only intermittently through SimpleFIN. An error from any one of them makes `overall` `error` (and `simplefin-mcp check` exit 2), so look at which bank is named before acting on it, and check `balance_date` before relying on its balance.

## Install

Needs [uv](https://docs.astral.sh/uv/). In a clone of this repository:

```bash
uv sync --frozen --no-dev
```

### Claim the setup token (once)

Create a setup token in SimpleFIN Bridge (*New connection → app token*). Then:

```bash
uv run --frozen --no-dev simplefin-mcp claim
```

It asks for the token with hidden input, so the token stays out of your shell history. It writes the Access URL to `~/.config/simplefin-mcp/access_url` with mode 600 and never prints it. If the file already exists, pass `--force` to replace it. You can also pipe the token in with `--token-stdin`.

Check that it works (this makes the first real request):

```bash
uv run --frozen --no-dev simplefin-mcp check --refresh
```

## Connect a client

**stdio** (the default) needs no token. For Claude Code:

```bash
claude mcp add simplefin -- /path/to/simplefin-mcp/.venv/bin/simplefin-mcp serve
```

For Claude Desktop, in `claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "simplefin": {
      "command": "/path/to/simplefin-mcp/.venv/bin/simplefin-mcp",
      "args": ["serve"]
    }
  }
}
```

**Streamable HTTP** listens on `http://127.0.0.1:8790/mcp`:

```bash
simplefin-mcp serve --transport http
```

To reach it from other machines, keep it on loopback and put an HTTPS reverse proxy in front. List the proxy's public name in `http_allowed_hosts` and set `http_token_file` to a file holding a random token of 24 or more characters. The server refuses to start without a token once it is reachable from the network. Clients send it as `Authorization: Bearer …`.

## Security notes

- The Access URL is sent as HTTP Basic auth, not embedded in the request URL, so it never appears in httpx logs or exception messages. Every error string passes through a redactor. Tool output never includes it, and the tests check this.
- The HTTP server listens on 127.0.0.1 by default. Don't send the bearer token over plain HTTP across a network: use an HTTPS reverse proxy.
- Files in your home, mode 600 or not, are readable by every program that runs as you. On a shared or busy machine, run the server as its own user.
- `http_allowed_hosts` turns on the SDK's DNS-rebinding protection: any Host header other than the listed names and loopback gets a 421.
- The cache holds balances. It sits in a 700 directory with mode 600.
- To revoke access, delete the app connection in SimpleFIN Bridge. That invalidates the Access URL immediately.

## Configuration reference

Settings come from `~/.config/simplefin-mcp/config.toml`, or the file given with `--config`. See [`config.example.toml`](config.example.toml). `--access-url-file`, `--http-token-file` and `--state-dir` override those three paths; give them before the subcommand.

## Development

```bash
uv sync
uv run pytest -q
```

The tests mock every HTTP call (respx) and use invented institutions and amounts. Nothing touches the real Bridge.

## Troubleshooting

| Symptom | Meaning / fix |
|---|---|
| `access_url.error.kind = "config"` | No Access URL found. Run `simplefin-mcp claim`. |
| `authenticates: "failed"` (403) | Access URL revoked or wrong. Make a new setup token and run `simplefin-mcp claim --force`. |
| `kind = "payment"` (402) | Bridge subscription lapsed. |
| connection `error` with `con.auth` | Log in to SimpleFIN Bridge and re-authenticate that bank. |
| everything `stale` | Bridge hasn't refreshed the bank lately, or the cache is old. `healthcheck(refresh=true)` tries now (rate limits still apply). |
| `421 Invalid Host header` | The name the client used isn't in `http_allowed_hosts`. Add it. |
| note "Did not contact SimpleFIN …" | Rate guard is working. Data shown is the cached copy, with its age. |
