from tailhound.score import score_token


def test_clean_token_scores_high():
    v = score_token(liquidity_usd=500_000, fdv_usd=2_000_000, volume_24h_usd=900_000,
                    price_change_24h_pct=12, pool_age_hours=72, price_impact_pct=0.3,
                    top10_pct=18, whales_above_1pct=2, mint_authority=None,
                    freeze_authority=None, transfer_fee=False)
    assert v.score >= 90, v
    assert v.band == "WATCH"


def test_live_authority_is_penalised():
    v = score_token(liquidity_usd=500_000, mint_authority="abc", freeze_authority=None)
    assert v.score < 80
    assert any("mint authority" in r for r in v.reasons)


def test_exit_trap_is_avoid():
    v = score_token(liquidity_usd=800, top10_pct=92, pool_age_hours=0.2,
                    price_impact_pct=18, transfer_fee=True)
    assert v.band == "AVOID"
    assert v.score < 35


def test_missing_liquidity_is_penalised():
    v = score_token(liquidity_usd=None)
    assert any("liquidity unknown" in r for r in v.reasons)
