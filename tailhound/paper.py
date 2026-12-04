"""Paper-trading ledger.

The agent's decisions are only trustworthy if they are recorded before the outcome
is known, so every PAPER_BUY opens a virtual position at the observed price and
every later run marks it to market. Storage is a JSONL file (append-only, easy to
audit) plus a derived portfolio view.
"""
from __future__ import annotations

import json
import os
import time
from typing import Any

LEDGER = os.getenv("TAILHOUND_LEDGER", os.path.expanduser("~/.tailhound/pnl.jsonl"))


def _append(rec: dict) -> None:
    os.makedirs(os.path.dirname(LEDGER), exist_ok=True)
    with open(LEDGER, "a") as fh:
        fh.write(json.dumps(rec) + "\n")


def load() -> list[dict]:
    if not os.path.exists(LEDGER):
        return []
    out = []
    with open(LEDGER) as fh:
        for line in fh:
            line = line.strip()
            if line:
                out.append(json.loads(line))
    return out


def record_decisions(candidates: list[dict]) -> int:
    """Persist every decision (and open a paper position for PAPER_BUY)."""
    n = 0
    for c in candidates:
        dec = c.get("decision") or {}
        v = c.get("verdict") or {}
        rec = {"ts": time.time(), "mint": c.get("mint"), "symbol": c.get("symbol"),
               "action": dec.get("action"), "size_usd": dec.get("size_usd") or 0,
               "score": v.get("score"), "band": v.get("band"),
               "price_usd": c.get("price_usd"), "liquidity_usd": c.get("liquidity_usd"),
               "rationale": dec.get("rationale")}
        _append(rec)
        n += 1
    return n


def mark_to_market(prices: dict[str, float]) -> dict[str, Any]:
    """Re-price open paper positions with a {mint: price} map."""
    recs = load()
    opened: dict[str, dict] = {}
    realised = 0.0
    for r in recs:
        if r["action"] == "PAPER_BUY" and r.get("price_usd"):
            opened[r["mint"]] = r
        elif r["action"] == "CLOSE" and r["mint"] in opened and r.get("price_usd"):
            e = opened.pop(r["mint"])
            qty = e["size_usd"] / e["price_usd"]
            realised += qty * r["price_usd"] - e["size_usd"]
    rows, unrealised, cost = [], 0.0, 0.0
    for mint, e in opened.items():
        px = prices.get(mint)
        qty = e["size_usd"] / e["price_usd"]
        value = qty * px if px else e["size_usd"]
        cost += e["size_usd"]
        unrealised += value - e["size_usd"]
        rows.append({"mint": mint, "symbol": e["symbol"], "entry": e["price_usd"],
                     "mark": px, "size_usd": e["size_usd"],
                     "pnl_usd": round(value - e["size_usd"], 4),
                     "pnl_pct": round(100 * (value / e["size_usd"] - 1), 2) if px else None})
    return {"open_positions": rows, "realised_usd": round(realised, 4),
            "unrealised_usd": round(unrealised, 4), "cost_basis_usd": round(cost, 2),
            "decisions": len(recs)}
