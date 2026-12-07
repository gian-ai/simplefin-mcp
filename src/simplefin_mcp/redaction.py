"""Helpers that keep the SimpleFIN Access URL out of logs and tool output."""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urlsplit, urlunsplit, unquote

# scheme://user:pass@host  ->  scheme://***@host
_USERINFO_RE = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)[^/\s@]+@")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def redact(text: str) -> str:
    """Strip credentials embedded in any URL found in ``text``."""
    return _USERINFO_RE.sub(r"\1***@", text)


def sanitize(text: object, limit: int = 500) -> str:
    """Make a server-supplied string safe to show: no creds, no control chars, bounded length."""
    s = _CONTROL_RE.sub(" ", redact(str(text))).strip()
    return s if len(s) <= limit else s[: limit - 1] + "…"


@dataclass(frozen=True)
class AccessCredentials:
    """An Access URL split into a credential-free base URL and basic-auth parts.

    ``repr`` never shows the password, so this is safe to log by accident.
    """

    base_url: str
    username: str
    password: str

    def __repr__(self) -> str:  # pragma: no cover - trivial
        return f"AccessCredentials(base_url={self.base_url!r}, username='***', password='***')"

    __str__ = __repr__


def parse_access_url(access_url: str) -> AccessCredentials:
    access_url = access_url.strip()
    parts = urlsplit(access_url)
    if parts.scheme != "https":
        raise ValueError("Access URL must use https://")
    if not parts.username or parts.password is None or not parts.hostname:
        raise ValueError("Access URL must look like https://user:password@host/path")
    netloc = parts.hostname
    if parts.port:
        netloc = f"{netloc}:{parts.port}"
    base = urlunsplit((parts.scheme, netloc, parts.path.rstrip("/"), "", ""))
    return AccessCredentials(base, unquote(parts.username), unquote(parts.password))
