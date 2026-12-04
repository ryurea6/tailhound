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
              sol_price_usd: float = 200.0, slippage_bps: int = 100) -> dict:
        """Sell `size_usd` worth of the token back to SOL and report real impact.

        This is the cheapest honest way to ask "can I get out?" for a long-tail
        token — it uses live routes instead of trusting reported liquidity.
        """
        lamports = int(size_usd / max(sol_price_usd, 1e-9) * 1e9)
        q = self.quote(token_mint, SOL_MINT, max(lamports, 1), slippage_bps)
        if "error" in q:
            return {"ok": False, "error": q["error"]}
        impact = q.get("priceImpactPct")
        try:
            impact = float(impact) * 100 if impact is not None else None
        except (TypeError, ValueError):
            impact = None
        return {"ok": True, "price_impact_pct": impact,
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
