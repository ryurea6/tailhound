import datetime as dt

from tailhound.hunts import _age_hours, pool_to_candidate

POOL = {
    "attributes": {
        "address": "PoolAddr", "name": "TEST / SOL",
        "reserve_in_usd": "42000.5", "fdv_usd": "123456", "base_token_price_usd": "0.0042",
        "pool_created_at": "2026-12-04T10:00:00Z",
        "volume_usd": {"h24": "90000"}, "price_change_percentage": {"h24": "14.5"},
        "transactions": {"h24": {"buys": 10, "sells": 12}},
    },
    "relationships": {
        "base_token": {"data": {"id": "solana_So11111111111111111111111111111111111111112"}},
        "dex": {"data": {"id": "raydium"}},
    },
}


def test_wrapped_sol_is_skipped():
    # base token == wrapped SOL -> not a long-tail candidate
    assert pool_to_candidate(POOL) is None


def test_pool_is_normalised():
    import copy
    p = copy.deepcopy(POOL)
    p["relationships"]["base_token"]["data"]["id"] = "solana_TestMint1111"
    c = pool_to_candidate(p)
    assert c["mint"] == "TestMint1111"
    assert c["symbol"] == "TEST"
    assert c["liquidity_usd"] == 42000.5
    assert c["volume_24h_usd"] == 90000.0
    assert c["pool_age_hours"] is not None


def test_age_hours_handles_bad_input():
    assert _age_hours(None) is None
    assert _age_hours("not-a-date") is None
    assert _age_hours("2026-01-01T00:00:00Z") > 0
