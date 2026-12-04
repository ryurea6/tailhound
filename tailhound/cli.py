"""TailHound CLI.

    python -m tailhound.cli doctor
    python -m tailhound.cli scan --pages 2 --limit 10 --out candidates.json
    python -m tailhound.cli inspect <mint>
    python -m tailhound.cli serve --port 8787
"""
from __future__ import annotations

import argparse
import json
import os
import sys

from .agent import Agent
from .chain import SolanaClient
from .gecko import GeckoClient
from .hunts import _VerdictShim, enrich, hunt, verdict_for
from .jupiter import Jupiter
from .notify import send


def cmd_doctor(_: argparse.Namespace) -> int:
    ok = True
    g = GeckoClient()
    try:
        print("coingecko ping:", g.ping())
    except Exception as e:                                    # noqa: BLE001
        ok = False
        print("coingecko FAIL:", e)
    try:
        print(f"coingecko coins/list: {len(g.coins_list())} coins")
    except Exception as e:                                    # noqa: BLE001
        ok = False
        print("coins/list FAIL:", e)
    try:
        print(f"geckoterminal new_pools: {len(g.new_pools('solana', 1))} pools")
    except Exception as e:                                    # noqa: BLE001
        ok = False
        print("new_pools FAIL:", e)
    try:
        print("solana rpc:", SolanaClient().call("getHealth"))
    except Exception as e:                                    # noqa: BLE001
        ok = False
        print("solana FAIL:", e)
    try:
        from .jupiter import USDC_MINT
        q = Jupiter().quote(USDC_MINT, "So11111111111111111111111111111111111111112", 1_000_000)
        if "error" in q:
            raise RuntimeError(q["error"])
        route = [p["swapInfo"]["label"] for p in q.get("routePlan", [])]
        impact = float(q.get("priceImpactPct") or 0) * 100
        print(f"jupiter route: ok ({', '.join(route) or 'no route'}, "
              f"$1 → {int(q.get('outAmount', 0)) / 1e9:.6f} SOL, impact {impact:.4f}%)")
    except Exception as e:                                    # noqa: BLE001
        ok = False
        print("jupiter FAIL:", e)
    print("CG_API_KEY:", "set" if os.getenv("CG_API_KEY") else "not set (public tier)")
    return 0 if ok else 1


def cmd_scan(a: argparse.Namespace) -> int:
    rows = hunt(pages=a.pages, limit=a.limit, probe_usd=a.probe_usd,
                min_liquidity=a.min_liquidity, source=a.source,
                holder_budget=a.holder_budget)
    if a.out:
        with open(a.out, "w") as fh:
            json.dump(rows, fh, indent=1)
        print(f"\nwrote {len(rows)} candidates -> {a.out}")
    else:
        print(json.dumps(rows, indent=1)[:5000])
    if a.notify:
        actionable = [c for c in rows
                      if (c.get("decision") or {}).get("action") in ("PAPER_BUY", "BLOCKED", "WATCH")]
        for c in actionable[:a.notify_limit]:
            res = send(c, dry_run=not a.notify_live)
            if not a.notify_live and res.get("reason") != "dry-run":
                print("  notify failed:", res, file=sys.stderr)
    return 0


def cmd_inspect(a: argparse.Namespace) -> int:
    chain, jup = SolanaClient(), Jupiter()
    agent = Agent(chain=chain, jupiter=jup)
    cand: dict = {"mint": a.mint, "symbol": a.mint[:6], "source": "cli/inspect"}
    try:
        attrs = (GeckoClient().token_info(a.mint).get("data") or {}).get("attributes") or {}
        cand.update({"symbol": attrs.get("symbol", cand["symbol"]),
                     "price_usd": float(attrs.get("price_usd") or 0) or None,
                     "fdv_usd": float(attrs.get("fdv_usd") or 0) or None,
                     "liquidity_usd": float(attrs.get("total_reserve_in_usd") or 0) or None})
    except Exception as e:                                    # noqa: BLE001
        print("(token_info unavailable:", e, ")")
    # the deepest pool for this mint, so the LP vault can be excluded from top-10
    try:
        pools = GeckoClient().token_pools(a.mint)
        best = max(pools, key=lambda p: float(
            ((p.get("attributes") or {}).get("reserve_in_usd") or 0) or 0), default=None)
        if best:
            cand["pool_address"] = (best.get("attributes") or {}).get("address")
    except Exception as e:                                    # noqa: BLE001
        print("(token_pools unavailable:", e, ")")
    enrich(cand, agent, jup, chain, probe_usd=a.probe_usd)
    cand["verdict"] = verdict_for(cand)
    cand["decision"] = agent.decide(_VerdictShim(cand["verdict"]), cand).to_dict()
    print(json.dumps(cand, indent=1))
    return 0


def cmd_paper(a: argparse.Namespace) -> int:
    from .paper import record_decisions
    rows = hunt(pages=a.pages, limit=a.limit, source=a.source, verbose=True,
                holder_budget=a.holder_budget)
    n = record_decisions(rows)
    buys = [c for c in rows if (c.get("decision") or {}).get("action") == "PAPER_BUY"]
    print(f"\njournal: {n} decisions written, {len(buys)} paper positions opened")
    return 0


def cmd_pnl(a: argparse.Namespace) -> int:
    from .paper import close_position, mark_to_market, open_mints
    from .gecko import GeckoClient

    if a.close:
        rec = close_position(a.close, a.close_price)
        if not rec:
            print(f"no open paper position for {a.close}")
            return 1
        print(json.dumps(rec, indent=1))
        return 0

    held = open_mints()                     # excludes mints that already have a CLOSE
    g = GeckoClient()
    prices: dict[str, float] = {}
    for m in sorted(held):
        try:
            attrs = (g.token_info(m).get("data") or {}).get("attributes") or {}
            px = float(attrs.get("price_usd") or 0)
            if px:
                prices[m] = px
        except Exception:                                     # noqa: BLE001
            pass
    port = mark_to_market(prices)
    print(json.dumps(port, indent=1))
    return 0


def cmd_serve(a: argparse.Namespace) -> int:
    from .server import serve
    serve(port=a.port, refresh=a.refresh, source=a.source,
          min_liquidity=a.min_liquidity, host=a.host,
          pages=a.pages, limit=a.limit, holder_budget=a.holder_budget)
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="tailhound", description="Hunt the long tail on Solana")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("doctor", help="check CoinGecko / Solana / Jupiter").set_defaults(fn=cmd_doctor)

    s = sub.add_parser("scan", help="discover + score new long-tail pools")
    s.add_argument("--pages", type=int, default=1)
    s.add_argument("--limit", type=int, default=12)
    s.add_argument("--probe-usd", type=float, default=100.0)
    s.add_argument("--min-liquidity", type=float, default=0.0)
    s.add_argument("--source", choices=["new", "trending"], default="new")
    s.add_argument("--holder-budget", type=int, default=6,
                   help="getProgramAccounts calls per scan (free RPC allows a few)")
    s.add_argument("--out", type=str, default=None)
    s.add_argument("--notify", action="store_true")
    s.add_argument("--notify-limit", type=int, default=3)
    s.add_argument("--notify-live", action="store_true",
                   help="actually send alerts (default is dry-run)")
    s.set_defaults(fn=cmd_scan)

    i = sub.add_parser("inspect", help="deep-dive a single mint")
    i.add_argument("mint")
    i.add_argument("--probe-usd", type=float, default=100.0)
    i.set_defaults(fn=cmd_inspect)

    pp = sub.add_parser("paper", help="scan and record agent decisions in the paper ledger")
    pp.add_argument("--pages", type=int, default=1)
    pp.add_argument("--limit", type=int, default=8)
    pp.add_argument("--source", choices=["new", "trending"], default="trending")
    pp.add_argument("--holder-budget", type=int, default=6)
    pp.set_defaults(fn=cmd_paper)

    pn = sub.add_parser("pnl", help="mark the paper portfolio to market")
    pn.add_argument("--close", type=str, default=None, help="mint to close")
    pn.add_argument("--close-price", type=float, default=None)
    pn.set_defaults(fn=cmd_pnl)

    v = sub.add_parser("serve", help="serve the dashboard")
    v.add_argument("--port", type=int, default=8787)
    v.add_argument("--host", type=str, default="0.0.0.0")
    v.add_argument("--refresh", type=int, default=180, help="cache seconds")
    v.add_argument("--pages", type=int, default=1)
    v.add_argument("--limit", type=int, default=12)
    v.add_argument("--holder-budget", type=int, default=6)
    v.add_argument("--source", choices=["new", "trending"], default="trending")
    v.add_argument("--min-liquidity", type=float, default=15000.0)
    v.set_defaults(fn=cmd_serve)

    args = p.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
