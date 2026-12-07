import json
import stat

import pytest

from simplefin_mcp.cache import AccountsCache
from simplefin_mcp.client import FetchError

MIN = 60


class FakeFetcher:
    def __init__(self, payload):
        self.payload = payload
        self.calls = 0
        self.fail: FetchError | None = None

    def __call__(self, cfg):
        self.calls += 1
        if self.fail:
            raise self.fail
        return self.payload


@pytest.fixture
def fetcher(v2_payload):
    return FakeFetcher(v2_payload)


@pytest.fixture
def cache(cfg, fetcher, clock):
    return AccountsCache(cfg, fetcher=fetcher, clock=clock)


def test_first_call_fetches_then_caches(cache, fetcher, clock):
    r1 = cache.get()
    assert fetcher.calls == 1 and r1.used_cache is False and r1.account_set is not None
    clock.advance(5 * MIN)
    r2 = cache.get()
    assert fetcher.calls == 1 and r2.used_cache is True
    assert r2.source_info()["data_age_minutes"] == 5.0
    assert r2.source_info()["requests_last_24h"] == 1


def test_ttl_expiry_refetches(cache, fetcher, clock):
    cache.get()
    clock.advance(61 * MIN)
    r = cache.get()
    assert fetcher.calls == 2 and r.used_cache is False


def test_force_respects_min_interval(cache, fetcher, clock):
    cache.get()
    clock.advance(5 * MIN)
    r = cache.get(force=True)
    assert fetcher.calls == 1 and r.used_cache is True
    assert "minimum gap" in r.notes[0]
    clock.advance(6 * MIN)
    r = cache.get(force=True)
    assert fetcher.calls == 2 and r.used_cache is False


def test_daily_limit(cache, fetcher, clock, cfg):
    for _ in range(cfg.max_requests_per_day):
        cache.get(force=True)
        clock.advance(11 * MIN)
    assert fetcher.calls == 4
    r = cache.get(force=True)
    assert fetcher.calls == 4 and r.used_cache is True
    assert "configured limit of 4" in r.notes[0]
    clock.advance(24 * 3600)  # window rolls over
    cache.get(force=True)
    assert fetcher.calls == 5


def test_failure_keeps_last_good_data(cache, fetcher, clock):
    cache.get()
    clock.advance(61 * MIN)
    fetcher.fail = FetchError("auth", "Authentication failed (403)", 403)
    r = cache.get()
    assert r.account_set is not None and r.used_cache is True
    assert r.error["kind"] == "auth" and r.error["status"] == 403
    assert any("last good data" in n for n in r.notes)
    # A later call inside the min interval still reports the error (no new request made)
    clock.advance(1 * MIN)
    r = cache.get()
    assert fetcher.calls == 2 and r.error["kind"] == "auth"
    # Success clears it
    fetcher.fail = None
    clock.advance(11 * MIN)
    r = cache.get()
    assert r.error is None and r.used_cache is False


def test_failure_backs_off(cache, fetcher, clock):
    fetcher.fail = FetchError("network", "timed out")
    cache.get()
    clock.advance(1 * MIN)
    r = cache.get()
    assert fetcher.calls == 1  # no hammering after a failure
    assert r.account_set is None and r.error["kind"] == "network"


def test_garbage_does_not_replace_good_data(cache, fetcher, clock):
    cache.get()
    fetcher.payload = ["not", "an", "object"]
    clock.advance(61 * MIN)
    r = cache.get()
    assert r.account_set is not None and r.error["kind"] == "parse"


def test_state_file_private_and_shared(cfg, fetcher, clock):
    AccountsCache(cfg, fetcher=fetcher, clock=clock).get()
    mode = stat.S_IMODE(cfg.cache_file.stat().st_mode)
    assert mode == 0o600
    # A second process/instance sees the same cache and budget.
    other = AccountsCache(cfg, fetcher=fetcher, clock=clock)
    assert other.get().used_cache is True and fetcher.calls == 1


def test_corrupt_state_file_is_ignored(cfg, fetcher, clock):
    cfg.state_dir.mkdir(parents=True)
    cfg.cache_file.write_text("{oops")
    r = AccountsCache(cfg, fetcher=fetcher, clock=clock).get()
    assert r.account_set is not None and fetcher.calls == 1
    assert json.loads(cfg.cache_file.read_text())["fetched_at"] == clock()


def test_missing_access_url_reports_config_error(cfg, clock):
    r = AccountsCache(cfg, clock=clock).get()  # default fetcher, no access_url file
    assert r.account_set is None
    assert r.error["kind"] == "config" and "simplefin-mcp claim" in r.error["message"]
    assert r.used_cache is False
    # No request reached SimpleFIN, so no budget used and no back-off once the URL appears.
    assert r.requests_last_24h == 0
    calls = []
    cache = AccountsCache(cfg, fetcher=lambda c: calls.append(1) or {"accounts": []}, clock=clock)
    clock.advance(1)
    assert cache.get().used_cache is False and calls == [1]
