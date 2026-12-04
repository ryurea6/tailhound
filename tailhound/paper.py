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


def _path(ledger: str | None = None) -> str:
    return ledger or os.getenv("TAILHOUND_LEDGER", LEDGER)


def _append(rec: dict, ledger: str | None = None) -> None:
    path = _path(ledger)
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "a") as fh:
        fh.write(json.dumps(rec) + "\n")


def load(ledger: str | None = None) -> list[dict]:
    """Read the journal. A half-written line must not take the whole ledger down."""
    path = _path(ledger)
    if not os.path.exists(path):
        return []
    out: list[dict] = []
    with open(path) as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if isinstance(rec, dict):
                out.append(rec)
    return out


def open_mints(ledger: str | None = None) -> set[str]:
    """Mints with an open paper position (PAPER_BUY without a matching CLOSE)."""
    opened: dict[str, bool] = {}
    for r in load(ledger):
        if r.get("action") == "PAPER_BUY":
            opened[r.get("mint")] = True
        elif r.get("action") == "CLOSE":
            opened.pop(r.get("mint"), None)
    return {m for m, is_open in opened.items() if is_open}


def record_decisions(candidates: list[dict], ledger: str | None = None) -> int:
    """Persist decisions; `PAPER_BUY` only opens a position if none is open.

    Re-running the agent on the same token must not multiply the paper position —
    the ledger is the source of truth for what is already held.
    """
    held = open_mints(ledger)
    n = 0
    for c in candidates:
        dec = c.get("decision") or {}
        v = c.get("verdict") or {}
        if not dec.get("action"):
            continue                              # nothing was decided, nothing to log
        rec = {"ts": time.time(), "mint": c.get("mint"), "symbol": c.get("symbol"),
               "action": dec.get("action"), "size_usd": dec.get("size_usd") or 0,
               "score": v.get("score"), "band": v.get("band"),
               "price_usd": c.get("price_usd"), "liquidity_usd": c.get("liquidity_usd"),
               "rationale": dec.get("rationale")}
        if rec["action"] == "PAPER_BUY" and rec["mint"] in held:
            continue                      # already open, do not duplicate the size
        _append(rec, ledger)
        if rec["action"] == "PAPER_BUY":
            held.add(rec["mint"])
        n += 1
    return n


def close_position(mint: str, price_usd: float, ledger: str | None = None,
                   reason: str = "manual") -> dict | None:
    """Close an open paper position at `price_usd` and write the CLOSE record.

    Without this the journal could open positions but never realise a P&L, so the
    `pnl` command always reported 0.00 realised no matter what the market did.
    """
    if not price_usd or price_usd <= 0:
        raise ValueError("price_usd required to close a position")
    entry = None
    for r in load(ledger):
        if r.get("mint") == mint and r.get("action") == "PAPER_BUY":
            entry = r
        elif r.get("mint") == mint and r.get("action") == "CLOSE":
            entry = None
    if entry is None:
        return None
    qty = (entry.get("size_usd") or 0) / entry["price_usd"]
    rec = {"ts": time.time(), "mint": mint, "symbol": entry.get("symbol"),
           "action": "CLOSE", "price_usd": price_usd, "reason": reason,
           "pnl_usd": round(qty * price_usd - (entry.get("size_usd") or 0), 4)}
    _append(rec, ledger)
    return rec


def mark_to_market(prices: dict[str, float], ledger: str | None = None) -> dict[str, Any]:
    """Re-price open paper positions with a {mint: price} map.

    A position with no price is reported as unpriced, never as flat: pretending a
    missing quote means "no change" made the portfolio look calmer than it was.
    """
    recs = load(ledger)
    opened: dict[str, dict] = {}
    realised = 0.0
    for r in recs:
        if r.get("action") == "PAPER_BUY" and r.get("price_usd"):
            opened[r.get("mint")] = r
        elif r.get("action") == "CLOSE" and r.get("mint") in opened and r.get("price_usd"):
            e = opened.pop(r["mint"])
            qty = e["size_usd"] / e["price_usd"]
            realised += qty * r["price_usd"] - e["size_usd"]
    rows, unrealised, cost, unpriced = [], 0.0, 0.0, 0
    for mint, e in opened.items():
        px = prices.get(mint)
        qty = e["size_usd"] / e["price_usd"]
        cost += e["size_usd"]
        if px:
            value = qty * px
            unrealised += value - e["size_usd"]
            pnl, pnl_pct = round(value - e["size_usd"], 4), round(100 * (value / e["size_usd"] - 1), 2)
        else:
            unpriced += 1
            pnl, pnl_pct = None, None
        rows.append({"mint": mint, "symbol": e.get("symbol"), "entry": e["price_usd"],
                     "mark": px, "size_usd": e["size_usd"],
                     "pnl_usd": pnl, "pnl_pct": pnl_pct, "priced": bool(px)})
    return {"open_positions": rows, "realised_usd": round(realised, 4),
            "unrealised_usd": round(unrealised, 4), "cost_basis_usd": round(cost, 2),
            "unpriced_positions": unpriced, "decisions": len(recs)}