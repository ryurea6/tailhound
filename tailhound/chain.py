"""Solana on-chain checks over plain JSON-RPC (no SDK required).

Everything a long-tail screener needs to decide whether a token can actually be
traded safely: mint/freeze authority, supply, holder concentration, transfer-fee
extension and recent activity.
"""
from __future__ import annotations

import os
from typing import Any

import requests

DEFAULT_RPC = os.getenv("SOLANA_RPC", "https://api.mainnet-beta.solana.com")
SOL_MINT = "So11111111111111111111111111111111111111112"


class SolanaClient:
    def __init__(self, rpc_url: str | None = None, timeout: int = 20) -> None:
        self.rpc_url = rpc_url or DEFAULT_RPC
        self.timeout = timeout
        self.session = requests.Session()

    def call(self, method: str, params: list[Any] | None = None) -> Any:
        payload = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or []}
        r = self.session.post(self.rpc_url, json=payload, timeout=self.timeout)
        r.raise_for_status()
        body = r.json()
        if "error" in body:
            raise RuntimeError(f"{method}: {body['error']}")
        return body.get("result")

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
    def holder_concentration(self, mint: str) -> dict:
        """Top-10 share of supply + count of whales above 1%."""
        supply = self.token_supply(mint)
        total = float(supply.get("ui_amount") or 0) or 0.0
        accts = self.largest_accounts(mint)
        amts = [a["amount"] for a in accts]
        top10 = sum(amts[:10])
        whales = sum(1 for a in amts if total and a / total >= 0.01)
        return {
            "supply": total,
            "top1_pct": round(100 * amts[0] / total, 2) if total and amts else None,
            "top10_pct": round(100 * top10 / total, 2) if total else None,
            "whales_above_1pct": whales,
            "sampled_accounts": len(accts),
        }

    def has_transfer_fee(self, mint: str) -> bool:
        info = self.mint_info(mint)
        return bool(info.get("transfer_fee"))
