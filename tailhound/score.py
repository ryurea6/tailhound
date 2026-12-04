"""Deterministic risk scoring for long-tail tokens.

Scores are intentionally explainable: every point lost comes with a reason string,
because the agent has to justify a trade to a human (and to the judges).

Reasons are ordered by how much they cost, not by the order the rules were written:
a clean token used to lead with "+0 healthy liquidity" and the operator never saw
the one line that actually mattered.
"""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Any

MAX = 100.0


@dataclass
class Verdict:
    score: float
    band: str
    reasons: list[str] = field(default_factory=list)
    metrics: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return asdict(self)


def _band(score: float) -> str:
    if score >= 75:
        return "WATCH"
    if score >= 55:
        return "CAUTION"
    if score >= 35:
        return "HIGH_RISK"
    return "AVOID"


def score_token(*, liquidity_usd: float | None = None, fdv_usd: float | None = None,
                volume_24h_usd: float | None = None, price_change_24h_pct: float | None = None,
                pool_age_hours: float | None = None, price_impact_pct: float | None = None,
                top10_pct: float | None = None, whales_above_1pct: int | None = None,
                mint_authority: str | None = "unknown", freeze_authority: str | None = "unknown",
                transfer_fee: bool = False, holders_unknown: bool = False,
                exit_unknown: bool = False, holders_reason: str | None = None,
                top10_pct_by_owner: float | None = None,
                pool_vault_pct: float | None = None) -> Verdict:
    """Combine DEX liquidity, market data and on-chain facts into one score."""
    s = MAX
    hits: list[tuple[float, str]] = []          # (delta, text) -> penalties first

    def hit(delta: float, text: str) -> None:
        hits.append((delta, text))

    # --- liquidity depth -----------------------------------------------------
    if liquidity_usd is None or liquidity_usd <= 0:
        hit(-45, "-45 liquidity unknown/zero (no measurable pool)")
    elif liquidity_usd < 5_000:
        hit(-45, f"-45 liquidity ${liquidity_usd:,.0f} (<$5k = exit trap)")
    elif liquidity_usd < 25_000:
        hit(-28, f"-28 thin liquidity ${liquidity_usd:,.0f} (<$25k)")
    elif liquidity_usd < 100_000:
        hit(-12, f"-12 moderate liquidity ${liquidity_usd:,.0f} (<$100k)")
    else:
        hit(0, f"+0 healthy liquidity ${liquidity_usd:,.0f}")

    # --- turnover: volume vs liquidity --------------------------------------
    if liquidity_usd is not None and volume_24h_usd is not None:
        ratio = volume_24h_usd / max(liquidity_usd, 1)
        if ratio < 0.5:
            hit(-10, f"-10 low turnover {ratio:.2f}x (illiquid narrative)")
        elif ratio > 50:
            hit(-15, f"-15 churn {ratio:.1f}x (wash-trade profile)")

    # --- price impact on a real route ---------------------------------------
    if exit_unknown and price_impact_pct is None:
        hit(-20, "-20 exit depth unmeasurable (no route / no price)")
    elif price_impact_pct is not None:
        if price_impact_pct > 5:
            hit(-25, f"-25 price impact {price_impact_pct:.2f}% on small size")
        elif price_impact_pct > 2:
            hit(-12, f"-12 price impact {price_impact_pct:.2f}%")
        else:
            hit(0, f"+0 price impact {price_impact_pct:.2f}%")

    # --- concentration (the LP vault is already excluded upstream) ----------
    if top10_pct is not None:
        if top10_pct > 60:
            hit(-30, f"-30 top-10 hold {top10_pct:.1f}% of supply")
        elif top10_pct > 35:
            hit(-15, f"-15 top-10 hold {top10_pct:.1f}%")
        else:
            hit(0, f"+0 top-10 hold {top10_pct:.1f}%")
    elif holders_unknown:
        why = f" ({holders_reason})" if holders_reason else ""
        hit(-8, f"-8 holder distribution unavailable{why}")

    if whales_above_1pct is not None and whales_above_1pct >= 8:
        hit(-10, f"-10 {whales_above_1pct} wallets above 1%")
    if pool_vault_pct:
        hit(0, f"+0 liquidity vault excluded from top-10 ({pool_vault_pct:.1f}%)")

    # --- authority / honeypot surface ---------------------------------------
    # "unknown" is not "revoked": if the RPC could not confirm the mint state, the
    # only honest answer is a smaller penalty plus a reason that says so. Treating a
    # failed call as "no authority" made an unreachable node look *safer* than a
    # verified token.
    for label, value in (("mint", mint_authority), ("freeze", freeze_authority)):
        if value == "unknown":
            hit(-8, f"-8 {label} authority unknown (RPC could not confirm)")
        elif value is not None:
            hit(-22, f"-22 {label} authority still live ("
                     + ("can inflate)" if label == "mint" else "can lock sellers)"))
    if transfer_fee:
        hit(-12, "-12 transfer-fee extension can charge sellers")

    # --- age ----------------------------------------------------------------
    if pool_age_hours is not None:
        if pool_age_hours < 1:
            hit(-15, f"-15 pool only {pool_age_hours * 60:.0f} min old")
        elif pool_age_hours < 24:
            hit(-8, f"-8 pool {pool_age_hours:.1f}h old")
        else:
            hit(0, f"+0 pool {pool_age_hours / 24:.1f}d old")

    # --- FDV sanity ---------------------------------------------------------
    if fdv_usd is not None and liquidity_usd is not None:
        if fdv_usd > 0 and liquidity_usd / fdv_usd < 0.005:
            hit(-10, f"-10 liquidity only {100 * liquidity_usd / fdv_usd:.2f}% of FDV")

    for delta, _ in hits:
        s += delta
    score = max(0.0, min(MAX, s))
    hits.sort(key=lambda h: (h[0], h[1]))       # biggest penalty first, "+0" last
    return Verdict(score=round(score, 1), band=_band(score),
                   reasons=[text for _, text in hits],
                   metrics={"liquidity_usd": liquidity_usd, "fdv_usd": fdv_usd,
                            "volume_24h_usd": volume_24h_usd,
                            "price_change_24h_pct": price_change_24h_pct,
                            "pool_age_hours": pool_age_hours,
                            "price_impact_pct": price_impact_pct,
                            "exit_measurable": (price_impact_pct is not None),
                            "top10_pct": top10_pct,
                            "top10_pct_by_owner": top10_pct_by_owner,
                            "pool_vault_pct": pool_vault_pct,
                            "holders_reason": holders_reason,
                            "mint_authority": mint_authority,
                            "freeze_authority": freeze_authority,
                            "transfer_fee": transfer_fee})