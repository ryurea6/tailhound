"""Solana on-chain checks over plain JSON-RPC (no SDK required).

Everything a long-tail screener needs to decide whether a token can actually be
traded safely: mint/freeze authority, supply, holder concentration, transfer-fee
extension and recent activity.
"""
from __future__ import annotations

import json
import os
import time
from typing import Any

import requests

DEFAULT_ENDPOINTS = ["https://api.mainnet-beta.solana.com",
                     "https://solana-rpc.publicnode.com",
                     "https://solana.drpc.org"]
SOL_MINT = "So11111111111111111111111111111111111111112"


class SolanaClient:
    """JSON-RPC client that survives public-endpoint rate limits.

    Public RPC nodes throttle individual methods (getTokenLargestAccounts is the
    usual victim). We rotate across endpoints with backoff instead of silently
    returning an empty holder table.
    """

    def __init__(self, rpc_url: str | None = None, timeout: int = 20) -> None:
        raw = rpc_url or os.getenv("SOLANA_RPC") or ""
        self.endpoints = [e.strip() for e in raw.split(",") if e.strip()] or list(DEFAULT_ENDPOINTS)
        self.rpc_url = self.endpoints[0]
        self.timeout = timeout
        self.session = requests.Session()
        self._rr = 0

    def call(self, method: str, params: list[Any] | None = None, _attempts: int = 6) -> Any:
        payload = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or []}
        last: Exception | None = None
        for attempt in range(_attempts):
            ep = self.endpoints[self._rr % len(self.endpoints)]
            try:
                r = self.session.post(ep, json=payload, timeout=self.timeout)
                if r.status_code == 429:
                    self._rr += 1
                    time.sleep(0.6 * (attempt + 1))
                    continue
                r.raise_for_status()
                body = r.json()
                err = body.get("error")
                if err:
                    msg = json.dumps(err)
                    if "429" in msg or "Too many requests" in msg:
                        self._rr += 1
                        time.sleep(0.6 * (attempt + 1))
                        continue
                    raise RuntimeError(f"{method}: {err}")
                return body.get("result")
            except requests.RequestException as e:            # network / DNS / 5xx
                last = e
                self._rr += 1
                time.sleep(0.5 * (attempt + 1))
        raise RuntimeError(f"{method}: all RPC endpoints failed ({last})")

    # ------------------------------------------------------------- primitives
    def mint_info(self, mint: str) -> dict:
        """Parsed mint account: decimals, supply, mint/freeze authority, extensions."""
        info = self.call("getAccountInfo", [mint, {"encoding": "jsonParsed"}])
        value = (info or {}).get("value") or {}
        parsed = ((value.get("data") or {}).get("parsed") or {}).get("info") or {}
        extensions = parsed.get("extensions") or []
        return {
            "exists": bool(value),
            "owner_program": value.get("owner"),
            "decimals": parsed.get("decimals"),
            "supply": parsed.get("supply"),
            "mint_authority": parsed.get("mintAuthority"),
            "freeze_authority": parsed.get("freezeAuthority"),
            "is_initialized": parsed.get("isInitialized"),
            "extensions": [e.get("extension") for e in extensions],
            "transfer_fee": next((e.get("state") for e in extensions
                                  if e.get("extension") == "transferFeeConfig"), None),
        }

    def largest_accounts(self, mint: str) -> list[dict]:
        res = self.call("getTokenLargestAccounts", [mint]) or {}
        out = []
        for a in res.get("value", []) or []:
            out.append({"address": a.get("address"), "amount": float(a.get("uiAmount") or 0),
                        "pct": a.get("uiAmount")})
        return out

    def token_supply(self, mint: str) -> dict:
        res = self.call("getTokenSupply", [mint]) or {}
        v = res.get("value") or {}
        return {"ui_amount": v.get("uiAmount"), "decimals": v.get("decimals"),
                "amount": v.get("amount")}

    def mint_authority_holder(self, mint: str) -> str | None:
        return self.mint_info(mint).get("mint_authority")

    # ------------------------------------------------------------- aggregates
    def _cache_path(self, mint: str) -> str:
        base = os.path.expanduser("~/.tailhound/cache")
        os.makedirs(base, exist_ok=True)
        return os.path.join(base, f"conc_{mint}.json")

    def holder_concentration(self, mint: str, max_age_s: int = 1800) -> dict:
        """Top-10 share of supply + count of whales above 1%.

        Public RPC nodes throttle `getTokenLargestAccounts` hard, so results are
        cached per mint; when the call is impossible the empty dict is returned and
        the scorer reports "holder distribution unavailable" instead of guessing.
        """
        cache = self._cache_path(mint)
        if os.path.exists(cache) and time.time() - os.path.getmtime(cache) < max_age_s:
            try:
                cached = json.load(open(cache))
                if cached:
                    return cached
            except (OSError, ValueError):
                pass
        supply = self.token_supply(mint)
        total = float(supply.get("ui_amount") or 0) or 0.0
        accts = self.largest_accounts(mint)
        amts = [a["amount"] for a in accts]
        top10 = sum(amts[:10])
        whales = sum(1 for a in amts if total and a / total >= 0.01)
        out = {
            "supply": total,
            "top1_pct": round(100 * amts[0] / total, 2) if total and amts else None,
            "top10_pct": round(100 * top10 / total, 2) if total else None,
            "whales_above_1pct": whales,
            "sampled_accounts": len(accts),
        }
        if out["top10_pct"] is not None:
            try:
                json.dump(out, open(cache, "w"))
            except OSError:
                pass
        return out

    def has_transfer_fee(self, mint: str) -> bool:
        info = self.mint_info(mint)
        return bool(info.get("transfer_fee"))
