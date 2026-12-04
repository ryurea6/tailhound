"""The hunt pipeline: the long tail in, ranked candidates out."""
from __future__ import annotations

import datetime as dt
import json
import os
from typing import Any, Iterable

from .agent import Agent, Policy
from .chain import SolanaClient
from .gecko import GeckoClient
from .jupiter import Jupiter
from .score import score_token

SOL_MINT = "So11111111111111111111111111111111111111112"
STABLE_MINTS = {"EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"}


def _age_hours(iso_ts: str | None) -> float | None:
    if not iso_ts:
        return None
    try:
        t = dt.datetime.fromisoformat(iso_ts.replace("Z", "+00:00"))
        return round((dt.datetime.now(dt.timezone.utc) - t).total_seconds() / 3600, 2)
    except ValueError:
        return None


def _num(x: Any) -> float | None:
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def pool_to_candidate(pool: dict) -> dict | None:
    """Normalise a GeckoTerminal pool into a candidate row."""
    a = pool.get("attributes") or {}
    rel = pool.get("relationships") or {}
    base_id = (((rel.get("base_token") or {}).get("data") or {}).get("id") or "")
    base_mint = base_id.split("_")[-1] if "_" in base_id else None
    if not base_mint or base_mint in (SOL_MINT, *STABLE_MINTS):
        return None
    return {
        "mint": base_mint,
        "symbol": a.get("name", "?").split(" / ")[0],
        "pool_address": a.get("address"),
        "pool_name": a.get("name"),
        "dex": ((rel.get("dex") or {}).get("data") or {}).get("id"),
        "liquidity_usd": _num(a.get("reserve_in_usd")),
        "fdv_usd": _num(a.get("fdv_usd")),
        "volume_24h_usd": _num((a.get("volume_usd") or {}).get("h24")),
        "price_change_24h_pct": _num((a.get("price_change_percentage") or {}).get("h24")),
        "price_usd": _num(a.get("base_token_price_usd")),
        "txns_24h": (a.get("transactions") or {}).get("h24"),
        "pool_age_hours": _age_hours(a.get("pool_created_at")),
        "source": "geckoterminal/new_pools",
    }


def enrich(cand: dict, agent: Agent, jup: Jupiter, chain: SolanaClient,
           probe_usd: float = 100.0) -> dict:
    """Add live exit-depth + on-chain facts to a candidate."""
    onchain = agent.tool_onchain(cand["mint"])
    mint = onchain.get("mint") or {}
    conc = onchain.get("concentration") or {}

    depth: dict = {}
    try:
        depth = jup.depth(cand["mint"], size_usd=probe_usd,
                          price_usd=cand.get("price_usd"), decimals=mint.get("decimals"))
    except Exception as e:                                   # noqa: BLE001
        depth = {"ok": False, "error": str(e)}
    cand["depth"] = depth
    cand["onchain"] = {"mint_authority": mint.get("mint_authority"),
                       "freeze_authority": mint.get("freeze_authority"),
                       "decimals": mint.get("decimals"),
                       "transfer_fee": bool(mint.get("transfer_fee")),
                       "extensions": mint.get("extensions"),
                       "holder_concentration": conc}
    return cand


def verdict_for(cand: dict) -> dict:
    d = cand.get("depth") or {}
    oc = cand.get("onchain") or {}
    conc = oc.get("holder_concentration") or {}
    v = score_token(
        liquidity_usd=cand.get("liquidity_usd"),
        fdv_usd=cand.get("fdv_usd"),
        volume_24h_usd=cand.get("volume_24h_usd"),
        price_change_24h_pct=cand.get("price_change_24h_pct"),
        pool_age_hours=cand.get("pool_age_hours"),
        price_impact_pct=d.get("price_impact_pct") if d.get("ok") else None,
        top10_pct=conc.get("top10_pct"),
        whales_above_1pct=conc.get("whales_above_1pct"),
        mint_authority=oc.get("mint_authority"),
        freeze_authority=oc.get("freeze_authority"),
        transfer_fee=bool(oc.get("transfer_fee")),
        holders_unknown=conc.get("top10_pct") is None,
        exit_unknown=not (d.get("ok") and d.get("price_impact_pct") is not None),
    )
    return v.to_dict()


def hunt(*, pages: int = 1, limit: int = 12, probe_usd: float = 100.0,
         network: str = "solana", min_liquidity: float = 0.0, source: str = "new",
         jup: Jupiter | None = None, chain: SolanaClient | None = None,
         agent: Agent | None = None, gecko: GeckoClient | None = None,
         verbose: bool = True) -> list[dict]:
    """Discover new Solana pools, enrich them, score them, let the agent decide."""
    gecko = gecko or GeckoClient()
    chain = chain or SolanaClient()
    jup = jup or Jupiter()
    agent = agent or Agent(chain=chain, jupiter=jup)

    if source == "trending":
        pools = gecko.trending_pools(network=network, duration="1h")
    else:
        pools = gecko.new_pools(network=network, pages=pages)

    rows: list[dict] = []
    seen: set[str] = set()
    for p in pools:
        c = pool_to_candidate(p)
        if not c or c["mint"] in seen:
            continue
        if (c.get("liquidity_usd") or 0) < min_liquidity:
            continue
        seen.add(c["mint"])
        rows.append(c)

    # pick the most liquid candidates BEFORE truncating to `limit`
    rows.sort(key=lambda c: c.get("liquidity_usd") or 0, reverse=True)
    rows = rows[:limit]
    out: list[dict] = []
    for i, c in enumerate(rows, 1):
        try:
            enrich(c, agent, jup, chain, probe_usd=probe_usd)
            c["verdict"] = verdict_for(c)
            c["decision"] = agent.decide(_VerdictShim(c["verdict"]), c).to_dict()
        except Exception as e:                               # noqa: BLE001
            c["error"] = str(e)
        out.append(c)
        if verbose:
            v = c.get("verdict") or {}
            d = c.get("decision") or {}
            print(f"[{i:>2}/{len(rows)}] {c['symbol']:<10} score={v.get('score'):>5} "
                  f"{v.get('band'):<9} -> {d.get('action'):<10} liq=${c.get('liquidity_usd') or 0:,.0f}")
    out.sort(key=lambda c: (c.get("verdict") or {}).get("score") or 0, reverse=True)
    return out


class _VerdictShim:
    """Adapter so the agent can consume a plain dict verdict."""

    def __init__(self, d: dict) -> None:
        self.score = d.get("score", 0) or 0
        self.band = d.get("band", "AVOID")
        self.reasons = d.get("reasons", [])
        self.metrics = d.get("metrics", {})

    def to_dict(self) -> dict:
        return {"score": self.score, "band": self.band,
                "reasons": self.reasons, "metrics": self.metrics}
