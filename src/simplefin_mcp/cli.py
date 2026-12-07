"""Command line: ``simplefin-mcp {serve,claim,check}``."""

from __future__ import annotations

import argparse
import getpass
import json
import logging
import os
import sys
from pathlib import Path

from .config import Config, load_config


def _config(args: argparse.Namespace) -> Config:
    cfg = load_config(args.config)
    for key in ("access_url_file", "http_token_file", "state_dir"):
        if getattr(args, key):
            setattr(cfg, key, Path(getattr(args, key)).expanduser())
    return cfg


def _cmd_serve(args: argparse.Namespace) -> int:
    cfg = _config(args)
    if args.host:
        cfg.http_host = args.host
    if args.port:
        cfg.http_port = args.port
    from .server import run_http, run_stdio

    if args.transport == "stdio":
        run_stdio(cfg)
    else:
        run_http(cfg, allow_no_auth=args.allow_no_auth)
    return 0


def _cmd_claim(args: argparse.Namespace) -> int:
    from .client import FetchError, claim_access_url

    cfg = _config(args)
    path = cfg.access_url_file
    if path.exists() and not args.force:
        print(f"{path} already exists. Use --force to replace it.", file=sys.stderr)
        return 1
    if args.token_stdin:
        token = sys.stdin.read().strip()
    else:
        token = getpass.getpass("Paste the SimpleFIN setup token (input hidden): ").strip()
    try:
        access_url = claim_access_url(token, timeout=cfg.request_timeout_seconds)
    except (ValueError, FetchError) as e:
        print(f"Claim failed: {e}", file=sys.stderr)
        return 2
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(access_url + "\n")
    os.replace(tmp, path)
    os.chmod(path, 0o600)
    print(f"Access URL saved to {path} (mode 600). It is not shown here on purpose.")
    return 0


def _cmd_check(args: argparse.Namespace) -> int:
    from .cache import AccountsCache
    from .report import health

    cfg = _config(args)
    result = AccountsCache(cfg).get(force=args.refresh)
    report = health(
        result.account_set,
        now=result.now,
        stale_after_hours=cfg.stale_after_hours,
        request_error=result.error,
        source=result.source_info(),
    )
    print(json.dumps(report, indent=2))
    return {"ok": 0, "stale": 1}.get(report["overall"], 2)


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s", stream=sys.stderr)
    p = argparse.ArgumentParser(prog="simplefin-mcp", description="Read-only SimpleFIN Bridge MCP server")
    p.add_argument("--config", help="path to config.toml (default ~/.config/simplefin-mcp/config.toml)")
    p.add_argument("--access-url-file", help="file holding the Access URL (overrides config)")
    p.add_argument("--http-token-file", help="file holding the HTTP bearer token (overrides config)")
    p.add_argument("--state-dir", help="directory for the cache (overrides config)")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("serve", help="run the MCP server")
    s.add_argument("--transport", choices=["stdio", "http"], default="stdio")
    s.add_argument("--host", help="HTTP bind address (overrides config)")
    s.add_argument("--port", type=int, help="HTTP port (overrides config)")
    s.add_argument("--allow-no-auth", action="store_true", help="allow a non-loopback bind without a bearer token")
    s.set_defaults(func=_cmd_serve)

    c = sub.add_parser("claim", help="exchange a one-time setup token for an Access URL and store it (mode 600)")
    c.add_argument("--force", action="store_true", help="overwrite an existing Access URL file")
    c.add_argument("--token-stdin", action="store_true", help="read the setup token from stdin instead of a prompt")
    c.set_defaults(func=_cmd_claim)

    k = sub.add_parser("check", help="print the health check as JSON; exit 0 ok, 1 stale, 2 error")
    k.add_argument("--refresh", action="store_true", help="try a fresh request (still rate limited)")
    k.set_defaults(func=_cmd_check)

    args = p.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
