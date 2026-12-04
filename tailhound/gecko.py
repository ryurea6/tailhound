"""CoinGecko API client (CoinGecko + GeckoTerminal endpoints).

Works with the public/demo tiers out of the box; set CG_API_KEY to use a paid
(Pro/Analyst) key — the same code path the hackathon's free Analyst plan unlocks.
"""
from __future__ import annotations

import os
import time
from typing import Any, Iterable

import requests

CG_BASE = "https://api.coingecko.com/api/v3"
PRO_BASE = "https://pro-api.coingecko.com/api/v3"
GT_BASE = "https://api.geckoterminal.com/api/v2"


class GeckoClient:
    def __init__(self, api_key: str | None = None, timeout: int = 20) -> None:
        self.api_key = api_key or os.getenv("CG_API_KEY") or ""
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers["User-Agent"] = "tailhound/0.1 (+https://github.com/)"
        self._last = 0.0
        # public tier is ~30 req/min; keep a polite floor between calls
        self.min_interval = float(os.getenv("CG_MIN_INTERVAL", "0.35" if not self.api_key else "0.05"))

    # ---------------------------------------------------------------- helpers
    def _get(self, url: str, params: dict[str, Any] | None = None) -> Any:
        wait = self.min_interval - (time.time() - self._last)
        if wait > 0:
            time.sleep(wait)
        headers = {"accept": "application/json"}
        if self.api_key:
            headers["x-cg-demo-api-key"] = self.api_key
            headers["x-cg-pro-api-key"] = self.api_key
        for attempt in range(4):
            try:
                r = self.session.get(url, params=params, headers=headers, timeout=self.timeout)
                self._last = time.time()
                if r.status_code == 429:
                    time.sleep(2 * (attempt + 1))
                    continue
                r.raise_for_status()
                return r.json()
            except requests.RequestException:
                if attempt == 3:
                    raise
                time.sleep(1.5 * (attempt + 1))
        raise RuntimeError("unreachable")

    def base(self) -> str:
        return PRO_BASE if (self.api_key and os.getenv("CG_PRO") == "1") else CG_BASE

    # ------------------------------------------------------------- endpoints
    def ping(self) -> dict:
        return self._get(f"{self.base()}/ping")

    def market_chart(self, coin_id: str, days: int = 1) -> dict:
        return self._get(f"{self.base()}/coins/{coin_id}/market_chart",
                         {"vs_currency": "usd", "days": days})

    def coin(self, coin_id: str) -> dict:
        return self._get(f"{self.base()}/coins/{coin_id}",
                         {"localization": "false", "tickers": "false",
                          "market_data": "true", "community_data": "false",
                          "developer_data": "false"})

    def coins_list(self) -> list[dict]:
        """~21k+ coins the hackathon brief talks about."""
        return self._get(f"{self.base()}/coins/list")

    def markets(self, *, page: int = 1, per_page: int = 100, order: str = "market_cap_asc",
                vs_currency: str = "usd") -> list[dict]:
        return self._get(f"{self.base()}/coins/markets",
                         {"vs_currency": vs_currency, "order": order, "per_page": per_page,
                          "page": page, "sparkline": "false", "price_change_percentage": "24h"})

    # -- GeckoTerminal (onchain long tail: new pools, live DEX liquidity) ------
    def new_pools(self, network: str = "solana", pages: int = 1) -> list[dict]:
        out: list[dict] = []
        for p in range(1, pages + 1):
            data = self._get(f"{GT_BASE}/networks/{network}/new_pools", {"page": p})
            out.extend(data.get("data", []))
        return out

    def trending_pools(self, network: str = "solana", duration: str = "1h") -> list[dict]:
        data = self._get(f"{GT_BASE}/networks/{network}/trending_pools", {"duration": duration})
        return data.get("data", [])

    def token_info(self, address: str, network: str = "solana") -> dict:
        return self._get(f"{GT_BASE}/networks/{network}/tokens/{address}")

    def token_pools(self, address: str, network: str = "solana") -> list[dict]:
        data = self._get(f"{GT_BASE}/networks/{network}/tokens/{address}/pools")
        return data.get("data", [])

    def pool_info(self, pool_address: str, network: str = "solana") -> dict:
        return self._get(f"{GT_BASE}/networks/{network}/pools/{pool_address}")

    def ohlcv(self, pool_address: str, timeframe: str = "minute", aggregate: int = 5,
              limit: int = 100, network: str = "solana") -> dict:
        return self._get(f"{GT_BASE}/networks/{network}/pools/{pool_address}/ohlcv/{timeframe}",
                         {"aggregate": aggregate, "limit": limit, "currency": "usd"})
