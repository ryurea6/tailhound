"""Regression tests for bugs found in the 0.2.0 review (2026-12-04).

Every test here corresponds to behaviour that was wrong in 0.1.1 and is now
asserted so it cannot silently regress.
"""
import json
import pathlib

from tailhound.agent import Decision, Policy
from tailhound.hunts import hunt, verdict_for
from tailhound.paper import close_position, mark_to_market, open_mints, record_decisions
from tailhound.score import score_token

ROOT = pathlib.Path(__file__).resolve().parents[1]


# ------------------------------------------------------------------ dedupe pools
class _FakeGecko:
    """Two pools for one mint: the deeper one is second in the feed."""

    def new_pools(self, network="solana", pages=1):
        def pool(addr, name, liq):
            return {"attributes": {"name": name, "address": addr, "reserve_in_usd": liq,
                                   "fdv_usd": "1000000", "base_token_price_usd": "0.001",
                                   "pool_created_at": None},
                    "relationships": {"base_token": {"data": {"id": "solana_SameMint"}},
                                      "dex": {"data": {"id": "raydium"}}}}
        return [pool("PoolSmall", "SAME / SOL", "9000"), pool("PoolBig", "SAME / SOL", "900000")]


class _FakeJup:
    def depth(self, mint, *, size_usd=100.0, price_usd=None, decimals=None, slippage_bps=100):
        return {"ok": True, "price_impact_pct": 0.4, "probe_usd": size_usd}


class _FakeAgent:
    def tool_onchain(self, mint, pool_address=None, holders=True):
        return {"mint": {"decimals": 6, "owner_program": "Tokenkeg", "exists": True,
                         "mint_authority": None, "freeze_authority": None,
                         "transfer_fee": None},
                "concentration": {"top10_pct": 18.0, "top10_pct_by_owner": 18.0}}

    def decide(self, verdict, candidate):
        return Decision("WATCH", 0.0, "test")


def test_duplicate_pools_keep_the_deepest_one():
    """A token trades in many pools; keeping the first feed row ranked a $9k pool
    above the token's real $900k pool."""
    rows = hunt(limit=1, gecko=_FakeGecko(), jup=_FakeJup(), agent=_FakeAgent(), verbose=False)
    assert rows[0]["pool_address"] == "PoolBig", rows[0]
    assert rows[0]["liquidity_usd"] == 900000


# ------------------------------------------------------------------ unknown rows
def test_enrichment_failure_is_unknown_not_zero_risk():
    class Broken(_FakeAgent):
        def tool_onchain(self, mint, pool_address=None, holders=True):
            raise RuntimeError("rpc down")

    rows = hunt(limit=1, gecko=_FakeGecko(), jup=_FakeJup(), agent=Broken(), verbose=False)
    row = rows[0]
    assert row["verdict"]["band"] == "UNKNOWN"
    assert row["verdict"]["score"] is None
    assert row["decision"]["action"] == "SKIPPED"
    assert "rpc down" in row["error"]


# ---------------------------------------------------------------------- policy
def test_live_authority_is_blocked_even_when_the_score_is_low():
    """Used to be reported as IGNORE, which hid the reason it must not be traded."""
    v = score_token(liquidity_usd=3000, price_impact_pct=9.0, pool_age_hours=0.2,
                    top10_pct=80, mint_authority="LiveAuth", freeze_authority=None)
    d = Policy(min_score=60).decide(type("V", (), {
        "score": v.score, "band": v.band, "reasons": v.reasons, "metrics": v.metrics})())
    assert d.action == "BLOCKED", d
    assert "mint authority live" in d.blockers


def test_unknown_authority_is_not_treated_as_revoked():
    known_none = score_token(liquidity_usd=500_000, price_impact_pct=0.5, pool_age_hours=72,
                             top10_pct=18, mint_authority=None, freeze_authority=None)
    unknown = score_token(liquidity_usd=500_000, price_impact_pct=0.5, pool_age_hours=72,
                          top10_pct=18, mint_authority="unknown", freeze_authority="unknown")
    assert unknown.score < known_none.score
    assert any("authority unknown" in r for r in unknown.reasons)


# ------------------------------------------------------------------- reporting
def test_penalties_lead_the_reason_list():
    """The dashboard shows the first reason; a clean token used to lead with "+0"."""
    v = score_token(liquidity_usd=1_000_000, volume_24h_usd=400_000, price_impact_pct=0.4,
                    pool_age_hours=100, top10_pct=70, fdv_usd=1_000_000)
    assert v.reasons[0].startswith("-30"), v.reasons
    assert v.reasons[-1].startswith("+0"), v.reasons


def test_holders_reason_is_carried_into_the_verdict():
    cand = {"mint": "M", "symbol": "X", "liquidity_usd": 50_000, "fdv_usd": 1e6,
            "volume_24h_usd": 20_000, "pool_age_hours": 40, "price_usd": 0.001,
            "depth": {"ok": True, "price_impact_pct": 0.5},
            "onchain": {"mint_authority": None, "freeze_authority": None, "transfer_fee": None,
                        "holder_concentration": {},
                        "concentration_error": "getProgramAccounts: 429 too many requests"}}
    v = verdict_for(cand)
    assert any("too many requests" in r for r in v["reasons"]), v["reasons"]


# --------------------------------------------------------------------- ledger
def _cand(mint, price=0.001, action="PAPER_BUY", size=90):
    return {"mint": mint, "symbol": mint[:4], "price_usd": price, "liquidity_usd": 50000,
            "verdict": {"score": 90, "band": "WATCH"},
            "decision": {"action": action, "size_usd": size}}


def test_paper_ledger_does_not_duplicate_positions(tmp_path):
    ledger = str(tmp_path / "pnl.jsonl")
    assert record_decisions([_cand("M1")], ledger=ledger) == 1
    assert record_decisions([_cand("M1")], ledger=ledger) == 0
    assert len([json.loads(l) for l in open(ledger)]) == 1
    assert open_mints(ledger=ledger) == {"M1"}


def test_close_realises_pnl_and_reopens_the_mint(tmp_path):
    ledger = str(tmp_path / "pnl.jsonl")
    record_decisions([_cand("M2", price=0.001)], ledger=ledger)
    rec = close_position("M2", 0.002, ledger=ledger)
    assert rec["pnl_usd"] == 90.0                     # 90 USD at 2x
    assert open_mints(ledger=ledger) == set()
    port = mark_to_market({}, ledger=ledger)
    assert port["realised_usd"] == 90.0
    assert port["open_positions"] == []


def test_unpriced_position_is_not_reported_as_flat(tmp_path):
    ledger = str(tmp_path / "pnl.jsonl")
    record_decisions([_cand("M3")], ledger=ledger)
    port = mark_to_market({}, ledger=ledger)
    row = port["open_positions"][0]
    assert row["priced"] is False
    assert row["pnl_usd"] is None and row["pnl_pct"] is None
    assert port["unpriced_positions"] == 1


def test_corrupt_ledger_line_does_not_kill_the_journal(tmp_path):
    ledger = tmp_path / "pnl.jsonl"
    ledger.write_text('{"action":"PAPER_BUY","mint":"M4","price_usd":0.01,"size_usd":10}\n{trunc')
    assert open_mints(ledger=str(ledger)) == {"M4"}


# ------------------------------------------------------------------ dashboard
def test_dashboard_never_injects_feed_text_as_html():
    """Token symbols come from a public API — anyone can name a token
    `<img src=x onerror=...>`. The UI must build rows with textContent only."""
    html = (ROOT / "dashboard" / "index.html").read_text()
    assert "innerHTML" not in html
    assert "insertAdjacentHTML" not in html
    assert "outerHTML" not in html
    assert "document.createElement" in html