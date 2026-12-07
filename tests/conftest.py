"""Shared fixtures. All data here is invented: no real institutions' customer data, balances or credentials."""

from __future__ import annotations

import copy

import pytest

from simplefin_mcp.config import Config

NOW = 1_800_000_000.0  # fixed clock for tests
HOUR = 3600

FAKE_ACCESS_URL = "https://demo-user:s3cret-pass-XYZ@bridge.example.test/simplefin"

V2_PAYLOAD = {
    "errlist": [],
    "connections": [
        {
            "conn_id": "CON-AAA",
            "name": "Example Credit Union",
            "org_id": "ORG-1",
            "org_url": "example-cu.test",
            "sfin_url": "https://bridge.example.test/simplefin",
        },
        {
            "conn_id": "CON-BBB",
            "name": "Sample Bank",
            "org_id": "ORG-2",
            "org_url": "sample-bank.test",
            "sfin_url": "https://bridge.example.test/simplefin",
        },
    ],
    "accounts": [
        {
            "id": "ACT-1",
            "name": "Everyday Checking",
            "conn_id": "CON-AAA",
            "currency": "USD",
            "balance": "1234.56",
            "available-balance": "1200.00",
            "balance-date": int(NOW - 2 * HOUR),
        },
        {
            "id": "ACT-2",
            "name": "Rainy Day Savings",
            "conn_id": "CON-AAA",
            "currency": "USD",
            "balance": "5000.00",
            "balance-date": int(NOW - 3 * HOUR),
        },
        {
            "id": "ACT-3",
            "name": "Rewards Card",
            "conn_id": "CON-BBB",
            "currency": "USD",
            "balance": "-321.09",
            "available-balance": "4678.91",
            "balance-date": int(NOW - 1 * HOUR),
        },
    ],
}

V1_PAYLOAD = {
    "errors": ["Connection to Sample Bank may need attention"],
    "accounts": [
        {
            "org": {"domain": "example-cu.test", "name": "Example Credit Union", "sfin-url": "https://x.test"},
            "id": "ACT-1",
            "name": "Everyday Checking",
            "currency": "USD",
            "balance": "10.00",
            "available-balance": "",
            "balance-date": int(NOW - HOUR),
        },
        {
            "org": {"domain": "sample-bank.test", "name": "Sample Bank", "sfin-url": "https://x.test"},
            "id": "ACT-9",
            "name": "Card",
            "currency": "USD",
            "balance": "-5.5",
            "balance-date": int(NOW - HOUR),
        },
    ],
}


@pytest.fixture
def v2_payload():
    return copy.deepcopy(V2_PAYLOAD)


@pytest.fixture
def v1_payload():
    return copy.deepcopy(V1_PAYLOAD)


@pytest.fixture
def cfg(tmp_path):
    return Config(
        access_url_file=tmp_path / "config" / "access_url",
        state_dir=tmp_path / "state",
        cache_ttl_minutes=60,
        stale_after_hours=36,
        max_requests_per_day=4,
        min_refresh_interval_minutes=10,
    )


class Clock:
    def __init__(self, t: float = NOW):
        self.t = t

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


@pytest.fixture
def clock():
    return Clock()
