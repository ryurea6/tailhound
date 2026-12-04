"""Routing + execution through the Jupiter aggregator.

`quote()` is what the agent uses to measure real exit depth (price impact) before
it ever touches a wallet. `build_swap()` returns an unsigned transaction; nothing
is broadcast unless the caller explicitly asks for it (dry-run by default).
"""
from __future__ import annotations

import os
from typing import Any

import requests

JUP_BASE = os.getenv("JUPITER_BASE", "https://lite-api.jup.ag/swap/v1")
SOL_MINT = "So11111111111111111111111111111111111111112"
USDC_MINT = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"


def exit_probe_amount(size_usd: float, price_usd: float, decimals: int) -> int:
    """Base units of `token` worth `size_usd` at `price_usd`.

    Raises ValueError when the price is unknown: guessing a size produces a
    meaningless price-impact reading, which is worse than reporting "unknown".
    """
    if not price_usd or price_usd <= 0:
        raise ValueError("price_usd required to size an exit probe")
    if decimals is None or decimals < 0:
        raise ValueError("token decimals required to size an exit probe")
    return max(1, int(size_usd / price_usd * (10 ** int(decimals))))


class Jupiter:
    def __init__(self, timeout: int = 25) -> None:
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers["accept"] = "application/json"

    def quote(self, input_mint: str, output_mint: str, amount_lamports: int,
              slippage_bps: int = 100) -> dict:
        r = self.session.get(f"{JUP_BASE}/quote", params={
            "inputMint": input_mint, "outputMint": output_mint,
            "amount": amount_lamports, "slippageBps": slippage_bps,
            "restrictIntermediateTokens": "true"}, timeout=self.timeout)
        if r.status_code != 200:
            return {"error": r.text[:200], "status": r.status_code}
        return r.json()

    def depth(self, token_mint: str, *, size_usd: float = 100.0,
              price_usd: float | None = None, decimals: int | None = None,
              slippage_bps: int = 100) -> dict:
        """Sell `size_usd` worth of the token back to SOL and report real impact.

        This is the cheapest honest way to ask "can I get out?" for a long-tail
        token — it uses live routes instead of trusting reported liquidity. The
        sell is sized from the token's own price and decimals, never from a
        hardcoded SOL price (that bug sold ~$1 instead of $100).
        """
        try:
            amount = exit_probe_amount(size_usd, price_usd, decimals)  # type: ignore[arg-type]
        except ValueError as e:
            return {"ok": False, "error": str(e)}
        q = self.quote(token_mint, SOL_MINT, amount, slippage_bps)
        if "error" in q:
            return {"ok": False, "error": q["error"]}
        impact = q.get("priceImpactPct")
        try:
            impact = float(impact) * 100 if impact is not None else None
        except (TypeError, ValueError):
            impact = None
        return {"ok": True, "price_impact_pct": impact,
                "probe_usd": size_usd, "probe_amount": amount,
                "route": [p["swapInfo"]["label"] for p in q.get("routePlan", [])],
                "out_amount": q.get("outAmount"),
                "slippage_bps": q.get("slippageBps")}

    def build_swap(self, quote: dict, user_public_key: str) -> dict:
        r = self.session.post(f"{JUP_BASE}/swap", json={
            "quoteResponse": quote, "userPublicKey": user_public_key,
            "wrapAndUnwrapSol": True, "dynamicComputeUnitLimit": True}, timeout=self.timeout)
        if r.status_code != 200:
            return {"error": r.text[:300], "status": r.status_code}
        return r.json()
