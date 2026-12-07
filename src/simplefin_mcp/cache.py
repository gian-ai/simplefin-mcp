"""Cached, rate-limited access to ``/accounts``.

State lives in one JSON file (mode 600) under ``state_dir``:

    {"fetched_at": <epoch of last success>, "payload": <last good response>,
     "requests": [<epoch of every request attempt in the last 24h>],
     "last_error": {"kind", "status", "message", "at"} | null}

Rules, applied in order on every read:
1. A successful response younger than ``cache_ttl_minutes`` is reused (unless ``force``).
2. No request within ``min_refresh_interval_minutes`` of the previous attempt,
   successful or not. This also backs off after failures.
3. No more than ``max_requests_per_day`` attempts per rolling 24h.
Otherwise make one request. Whenever a request is skipped, the last good data is
returned along with a note that says why.

A file lock serializes fetches across processes (e.g. the HTTP service and a stdio
session over SSH), so they share one cache and one request budget.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .client import FetchError, fetch_accounts
from .config import Config
from .models import AccountSet, ParseError, parse_account_set
from .redaction import parse_access_url

DAY = 86400.0

Fetcher = Callable[[Config], dict[str, Any]]


def _default_fetcher(cfg: Config) -> dict[str, Any]:
    try:
        creds = parse_access_url(cfg.access_url())
    except (RuntimeError, ValueError) as e:
        raise FetchError("config", str(e)) from None
    return fetch_accounts(creds, timeout=cfg.request_timeout_seconds)


@dataclass
class DataResult:
    account_set: AccountSet | None
    used_cache: bool
    fetched_at: float | None  # time of the successful fetch the data came from
    now: float
    error: dict[str, Any] | None = None  # the latest attempt's failure, if it is newer than the data
    notes: list[str] = field(default_factory=list)
    requests_last_24h: int = 0
    max_requests_per_day: int = 0

    @property
    def age_seconds(self) -> float | None:
        return None if self.fetched_at is None else max(0.0, self.now - self.fetched_at)

    def source_info(self) -> dict[str, Any]:
        from .report import iso

        age = self.age_seconds
        return {
            "used_cache": self.used_cache,
            "fetched_at": iso(self.fetched_at),
            "data_age_minutes": None if age is None else round(age / 60, 1),
            "requests_last_24h": self.requests_last_24h,
            "max_requests_per_day": self.max_requests_per_day,
            "last_request_error": self.error,
            "notes": self.notes,
        }


class AccountsCache:
    def __init__(self, cfg: Config, fetcher: Fetcher = _default_fetcher, clock: Callable[[], float] = time.time):
        self.cfg = cfg
        self.fetcher = fetcher
        self.clock = clock
        self._lock = threading.Lock()

    # -- state file ---------------------------------------------------------
    def _load(self) -> dict[str, Any]:
        try:
            with self.cfg.cache_file.open() as f:
                state = json.load(f)
            if isinstance(state, dict):
                return state
        except (OSError, ValueError):
            pass
        return {}

    def _save(self, state: dict[str, Any]) -> None:
        d = self.cfg.cache_file.parent
        d.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd, tmp = tempfile.mkstemp(dir=d, prefix=".cache-", suffix=".tmp")
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w") as f:
                json.dump(state, f)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.cfg.cache_file)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
            raise

    @contextlib.contextmanager
    def _locked(self):
        self.cfg.state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        with self._lock:
            fd = os.open(self.cfg.lock_file, os.O_RDWR | os.O_CREAT, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                yield
            finally:
                fcntl.flock(fd, fcntl.LOCK_UN)
                os.close(fd)

    # -- main entry point ---------------------------------------------------
    def get(self, force: bool = False) -> DataResult:
        with self._locked():
            return self._get_locked(force)

    def _get_locked(self, force: bool) -> DataResult:
        cfg = self.cfg
        now = self.clock()
        state = self._load()
        requests = [t for t in state.get("requests", []) if isinstance(t, (int, float)) and now - t < DAY]
        state["requests"] = requests
        notes: list[str] = []

        fetched_at = state.get("fetched_at")
        payload = state.get("payload")
        age = None if fetched_at is None else now - fetched_at
        ttl = cfg.cache_ttl_minutes * 60
        min_gap = cfg.min_refresh_interval_minutes * 60
        last_request = max(requests) if requests else None

        skip_reason = None
        if payload is not None and age is not None and age < ttl and not force:
            skip_reason = ""  # fresh cache, nothing to explain
        elif last_request is not None and now - last_request < min_gap:
            wait = (min_gap - (now - last_request)) / 60
            skip_reason = (
                f"Did not contact SimpleFIN: the last request was {(now - last_request) / 60:.0f} min ago "
                f"(minimum gap {cfg.min_refresh_interval_minutes:g} min; next allowed in {wait:.0f} min)."
            )
        elif len(requests) >= cfg.max_requests_per_day:
            skip_reason = (
                f"Did not contact SimpleFIN: {len(requests)} requests in the last 24h reached the "
                f"configured limit of {cfg.max_requests_per_day}."
            )

        if skip_reason is not None:
            if skip_reason:
                notes.append(skip_reason)
            return self._result(state, used_cache=True, now=now, notes=notes)

        # Record the attempt before making it, so a crash mid-request still counts against the budget.
        requests.append(now)
        self._save(state)
        try:
            new_payload = self.fetcher(cfg)
            parse_account_set(new_payload)  # reject garbage before it replaces good data
        except FetchError as e:
            state["last_error"] = {**e.as_dict(), "at": now}
            if e.kind == "config":
                # Nothing was sent to SimpleFIN: don't spend budget or start a back-off.
                requests.remove(now)
        except ParseError as e:
            state["last_error"] = {"kind": "parse", "status": 200, "message": str(e), "at": now}
        else:
            state["payload"] = new_payload
            state["fetched_at"] = now
            state["last_error"] = None
            self._save(state)
            return self._result(state, used_cache=False, now=now, notes=notes)

        self._save(state)
        if state.get("payload") is not None:
            notes.append("The request to SimpleFIN failed; showing the last good data instead.")
        return self._result(state, used_cache=True, now=now, notes=notes)

    def _result(self, state: dict[str, Any], *, used_cache: bool, now: float, notes: list[str]) -> DataResult:
        payload = state.get("payload")
        fetched_at = state.get("fetched_at")
        account_set = None
        if payload is not None:
            try:
                account_set = parse_account_set(payload)
            except ParseError:
                notes.append("Cached data could not be parsed and was ignored.")
                fetched_at = None
        err = state.get("last_error")
        if err and fetched_at is not None and err.get("at", 0) < fetched_at:
            err = None
        if err:
            from .report import iso

            err = {k: v for k, v in err.items() if k != "at"} | {"at": iso(err.get("at"))}
        if account_set is None and not err:
            notes.append("No data has been fetched yet.")
        return DataResult(
            account_set=account_set,
            used_cache=used_cache and account_set is not None,
            fetched_at=fetched_at,
            now=now,
            error=err,
            notes=notes,
            requests_last_24h=len(state.get("requests", [])),
            max_requests_per_day=self.cfg.max_requests_per_day,
        )
