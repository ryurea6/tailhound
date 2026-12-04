"""Regression tests for bugs found in the self-review (2026-12-04)."""
import json

from tailhound.agent import Policy
from tailhound.hunts import hunt, verdict_for
from tailhound.paper import open_mints, record_decisions
from tailhound.score import score_token


def _cand(mint, liq, price=0.000001):
    return {"mint": mint, "symbol": mint[:4], "price_usd": price, "liquidity_usd": liq}


def test_paper_ledger_does_not_duplicate_positions(tmp_path):
    ledger = str(tmp_path / "pnl.jsonl")
    cand = {"mint": "M1", "symbol": "AAA", "price_usd": 0.001, "liquidity_usd": 50000,
            "verdict": {"score": 90, "band": "WATCH"}, "decision": {"action": "PAPER_BUY", "size_usd": 90}}
    assert record_decisions([cand], ledger=ledger) == 1
    assert record_decisions([cand], ledger=ledger) == 0      # second run: no duplicate
    buys = [json.loads(l) for l in open(ledger)]
    assert len(buys) == 1
    assert open_mints(ledger=ledger) == {"M1"}


def test_hunt_picks_most_liquid_before_truncating():
    class FakeGecko:
        def new_pools(self, network="solana", pages=1):
            # the most liquid pool is LAST in the feed
            return [{"attributes": {"name": f"T{i} / SOL", "address": f"P{i}",
                                    "reserve_in_usd": str(liq), "fdv_usd": "1000",
                                    "base_token_price_usd": "0.001", "pool_created_at": None},
                     "relationships": {"base_token": {"data": {"id": f"solana_Mint{i}"}}}}
                    for i, liq in enumerate([100, 200, 900_000])]

    rows = hunt(limit=1, gecko=FakeGecko(), verbose=False)
    assert rows[0]["mint"] == "Mint2", rows          # the 900k pool, not the first feed row
    assert rows[0]["liquidity_usd"] == 900_000


def test_unmeasurable_exit_is_blocked_not_bought():
    v = score_token(liquidity_usd=50_000, price_impact_pct=None, exit_unknown=True,
                    pool_age_hours=48, top10_pct=20)
    d = Policy(min_score=60).decide(type("V", (), {"score": v.score, "band": v.band,
                                                   "reasons": v.reasons, "metrics": v.metrics})())
    assert d.action == "BLOCKED", d
    assert "not measurable" in d.rationale
    assert d.blockers == ["unmeasurable exit"]


def test_zero_liquidity_cannot_score_high():
    v = score_token(liquidity_usd=0, price_impact_pct=0.1, pool_age_hours=72, top10_pct=10)
    assert v.score <= 60, v


def test_verdict_marks_exit_unmeasurable():
    cand = {"mint": "M9", "symbol": "ZZZ", "liquidity_usd": 40000, "fdv_usd": 1e6,
            "volume_24h_usd": 5000, "pool_age_hours": 30, "price_usd": 0.001,
            "depth": {"ok": False, "error": "No routes found"},
            "onchain": {"mint_authority": None, "freeze_authority": None, "transfer_fee": False,
                        "holder_concentration": {"top10_pct": 22}}}
    v = verdict_for(cand)
    assert v["metrics"]["exit_measurable"] is False
    assert any("unmeasurable" in r for r in v["reasons"])
