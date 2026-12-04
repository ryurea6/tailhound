"""The hunt pipeline: the long tail in, ranked candidates out."""
from __future__ import annotations

import datetime as dt
from typing import Any

from .agent import Agent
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


def pool_to_candidate(pool: dict, source: str = "geckoterminal/new_pools") -> dict | None:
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
        "source": source,
    }


def enrich(cand: dict, agent: Agent, jup: Jupiter, chain: SolanaClient,
           probe_usd: float = 100.0, fetch_holders: bool = True) -> dict:
    """Add live exit-depth + on-chain facts to a candidate."""
    onchain = agent.tool_onchain(cand["mint"], pool_address=cand.get("pool_address"),
                                 holders=fetch_holders)
    mint = onchain.get("mint") or {}
    conc = onchain.get("concentration") or {}
    if onchain.get("concentration_deferred"):
        conc = {"unavailable_reason": "deferred — holder-table quota, next scan picks it up"}
    # A failed mint lookup is not "no mint authority". If we could not read the mint
    # account, the authority is unknown and must be scored as unknown.
    confirmed = bool(mint) and "mint_error" not in onchain
    if confirmed and mint.get("exists") is False:
        raise ValueError("mint account not found on chain")

    depth: dict = {}
    try:
        depth = jup.depth(cand["mint"], size_usd=probe_usd,
                          price_usd=cand.get("price_usd"), decimals=mint.get("decimals"))
    except Exception as e:                                   # noqa: BLE001
        depth = {"ok": False, "error": str(e)}
    cand["depth"] = depth
    cand["onchain"] = {"mint_authority": mint.get("mint_authority") if confirmed else "unknown",
                       "freeze_authority": mint.get("freeze_authority") if confirmed else "unknown",
                       "decimals": mint.get("decimals"),
                       "supply": mint.get("supply"),
                       "token_program": mint.get("owner_program"),
                       "transfer_fee": mint.get("transfer_fee"),
                       "extensions": mint.get("extensions"),
                       "holder_concentration": conc,
                       "concentration_error": onchain.get("concentration_error"),
                       "mint_error": onchain.get("mint_error")}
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
        top10_pct=conc.get("top10_pct_by_owner", conc.get("top10_pct")),
        top10_pct_by_owner=conc.get("top10_pct_by_owner"),
        pool_vault_pct=conc.get("pool_vault_pct"),
        whales_above_1pct=conc.get("whales_above_1pct"),
        mint_authority=oc.get("mint_authority"),
        freeze_authority=oc.get("freeze_authority"),
        transfer_fee=bool(oc.get("transfer_fee")),
        holders_unknown=conc.get("top10_pct") is None,
        holders_reason=conc.get("unavailable_reason") or oc.get("concentration_error"),
        exit_unknown=not (d.get("ok") and d.get("price_impact_pct") is not None),
    )
    return v.to_dict()


def error_row(cand: dict, err: Exception | str) -> dict:
    """A row we could not measure is UNKNOWN, never a zero-risk score."""
    cand["error"] = str(err)
    cand["verdict"] = {"score": None, "band": "UNKNOWN",
                       "reasons": [f"enrichment failed: {err}"], "metrics": {}}
    cand["decision"] = {"action": "SKIPPED", "size_usd": 0.0,
                        "rationale": f"data unavailable: {err}",
                        "model_note": None, "blockers": ["enrichment failed"]}
    return cand


def hunt(*, pages: int = 1, limit: int = 12, probe_usd: float = 100.0,
         network: str = "solana", min_liquidity: float = 0.0, source: str = "new",
         holder_budget: int = 6,
         jup: Jupiter | None = None, chain: SolanaClient | None = None,
         agent: Agent | None = None, gecko: GeckoClient | None = None,
         verbose: bool = True) -> list[dict]:
    """Discover new Solana pools, enrich them, score them, let the agent decide."""
    gecko = gecko or GeckoClient()
    chain = chain or SolanaClient()
    jup = jup or Jupiter()
    agent = agent or Agent(chain=chain, jupiter=jup)

    # The free RPC allows only a handful of getProgramAccounts calls per window, so
    # holder reads are budgeted per scan and cached for 30 minutes. Spending the
    # whole quota on 14 tokens meant the last 11 were silently unmeasured; now the
    # first `holder_budget` (most liquid) get the call and the rest say "deferred".
    # Cache hits are free, so only real network fetches count against the budget.
    holder_calls = 0
    exhausted = False

    if source == "trending":
        pools = gecko.trending_pools(network=network, duration="1h")
        pool_source = "geckoterminal/trending_pools"
    else:
        pools = gecko.new_pools(network=network, pages=pages)
        pool_source = "geckoterminal/new_pools"

    # One row per mint, and it must be the *deepest* pool for that mint: a token can
    # trade in five pools, and keeping the first one the feed listed ranked a $10k
    # pool above the token's real $2M pool.
    by_mint: dict[str, dict] = {}
    for p in pools:
        c = pool_to_candidate(p, source=pool_source)
        if not c:
            continue
        if (c.get("liquidity_usd") or 0) < min_liquidity:
            continue
        prev = by_mint.get(c["mint"])
        if prev is None or (c.get("liquidity_usd") or 0) > (prev.get("liquidity_usd") or 0):
            by_mint[c["mint"]] = c
    rows = sorted(by_mint.values(), key=lambda c: c.get("liquidity_usd") or 0, reverse=True)[:limit]

    out: list[dict] = []
    for i, c in enumerate(rows, 1):
        fetch = holder_calls < holder_budget and not exhausted
        if fetch:
            holder_calls += 1
        try:
            enrich(c, agent, jup, chain, probe_usd=probe_usd, fetch_holders=fetch)
            c["verdict"] = verdict_for(c)
            c["decision"] = agent.decide(_VerdictShim(c["verdict"]), c).to_dict()
        except Exception as e:                               # noqa: BLE001
            error_row(c, e)
        if fetch:
            conc = (c.get("onchain") or {}).get("holder_concentration") or {}
            if not conc.get("cached"):
                holder_calls += 1
            if getattr(chain, "throttled", lambda m: False)("getProgramAccounts"):
                exhausted = True
        out.append(c)
        if verbose:
            v = c.get("verdict") or {}
            d = c.get("decision") or {}
            score = v.get("score")
            print(f"[{i:>2}/{len(rows)}] {c['symbol']:<10} "
                  f"score={('  n/a' if score is None else f'{score:>5}')} "
                  f"{str(v.get('band')):<9} -> {str(d.get('action')):<10} "
                  f"liq=${c.get('liquidity_usd') or 0:,.0f}")
    out.sort(key=lambda c: -1.0 if (c.get("verdict") or {}).get("score") is None
             else (c["verdict"]["score"]), reverse=True)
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