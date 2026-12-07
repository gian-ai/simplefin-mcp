"""Configuration from one TOML file: ``--config``, or ``~/.config/simplefin-mcp/config.toml``.

A missing config file is fine; every setting has a default.
"""

from __future__ import annotations

import os
import stat
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

APP = "simplefin-mcp"


def default_config_dir() -> Path:
    return Path.home() / ".config" / APP


def default_state_dir() -> Path:
    return Path.home() / ".local" / "state" / APP


@dataclass
class Config:
    access_url_file: Path = field(default_factory=lambda: default_config_dir() / "access_url")
    state_dir: Path = field(default_factory=default_state_dir)
    # How long a successful /accounts response is reused before re-fetching.
    cache_ttl_minutes: float = 360.0
    # Flag an account whose balance-date is older than this.
    stale_after_hours: float = 36.0
    # Hard ceiling on requests to the Bridge per rolling 24h (the Bridge expects <= 24).
    max_requests_per_day: int = 12
    # Even a forced refresh waits at least this long after the previous request.
    min_refresh_interval_minutes: float = 30.0
    request_timeout_seconds: float = 60.0
    # HTTP transport
    http_host: str = "127.0.0.1"
    http_port: int = 8790
    http_path: str = "/mcp"
    http_token_file: Path | None = None
    # Host header values accepted, besides 127.0.0.1/localhost. Behind a reverse proxy this is
    # the public name(s) it forwards, e.g. ["mcp.example.com"]. Listing a non-loopback name
    # makes the bearer token mandatory, since the server is then reachable from the network.
    http_allowed_hosts: list[str] = field(default_factory=list)

    # Resolved secrets (not from TOML directly)
    _access_url: str | None = field(default=None, repr=False)
    _http_token: str | None = field(default=None, repr=False)

    @property
    def cache_file(self) -> Path:
        return self.state_dir / "accounts-cache.json"

    @property
    def lock_file(self) -> Path:
        return self.state_dir / "fetch.lock"

    def access_url(self) -> str:
        """Return the Access URL. Raises RuntimeError with setup advice if missing."""
        if self._access_url:
            return self._access_url
        p = self.access_url_file
        if not p.exists():
            raise RuntimeError(
                f"No Access URL configured. Run `simplefin-mcp claim` (expected file: {p})."
            )
        warn_if_loose_permissions(p)
        value = p.read_text().strip()
        if not value:
            raise RuntimeError(f"Access URL file {p} is empty.")
        return value

    def http_token(self) -> str | None:
        if self._http_token:
            return self._http_token
        if self.http_token_file and self.http_token_file.exists():
            warn_if_loose_permissions(self.http_token_file)
            return self.http_token_file.read_text().strip() or None
        return None


_FLOAT_KEYS = {"cache_ttl_minutes", "stale_after_hours", "min_refresh_interval_minutes", "request_timeout_seconds"}
_INT_KEYS = {"max_requests_per_day", "http_port"}
_PATH_KEYS = {"access_url_file", "state_dir", "http_token_file"}
_STR_KEYS = {"http_host", "http_path"}
_LIST_KEYS = {"http_allowed_hosts"}

def _coerce(key: str, value: object) -> object:
    if key in _FLOAT_KEYS:
        return float(value)  # type: ignore[arg-type]
    if key in _INT_KEYS:
        return int(value)  # type: ignore[arg-type]
    if key in _PATH_KEYS:
        return Path(str(value)).expanduser()
    if key in _STR_KEYS:
        return str(value)
    if key in _LIST_KEYS:
        if isinstance(value, str):
            return [v.strip() for v in value.split(",") if v.strip()]
        return [str(v) for v in value]  # type: ignore[union-attr]
    raise KeyError(key)


def load_config(path: str | Path | None = None) -> Config:
    cfg = Config()
    if path is None:
        path = default_config_dir() / "config.toml"
    path = Path(path).expanduser()
    if path.exists():
        with path.open("rb") as f:
            data = tomllib.load(f)
        for key, value in data.items():
            if key.startswith("_") or not hasattr(cfg, key):
                raise ValueError(f"Unknown config key in {path}: {key!r}")
            setattr(cfg, key, _coerce(key, value))
    if cfg.max_requests_per_day < 1:
        raise ValueError("max_requests_per_day must be >= 1")
    return cfg


def warn_if_loose_permissions(p: Path) -> None:
    import sys

    try:
        st = p.stat()
    except OSError:
        return
    if st.st_uid != os.getuid():
        return  # provided by another account (e.g. a service manager), which decides who may read it
    if st.st_mode & (stat.S_IRWXG | stat.S_IRWXO):
        print(f"warning: {p} is readable by other users; run: chmod 600 {p}", file=sys.stderr)
