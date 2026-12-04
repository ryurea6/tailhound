# TailHound

**Hunt the long tail of Solana — with CoinGecko data, a live exit-depth probe, and an agent
that records every decision before the outcome is known.**

Long Tail hackathon entry (CoinGecko API × Superteam, Dec 2026) — tracks:
**AI Agents** and **Trading & Financial Markets**.

![dashboard](docs/dashboard.png)

---

## The problem

CoinGecko's dataset covers **21,000+ coins** and onchain data for **51M+ tokens**. The
interesting part of that tail — freshly launched Solana tokens — is also where people get
destroyed: no liquidity, a live mint authority, most of the supply in a handful of wallets,
and an exit that costs 20% in price impact. Existing screeners show *price*. Almost none
show **whether you can get out**.

TailHound answers one question, honestly, per token:

> Given this token's liquidity, real routing depth and mint-level facts — is it tradeable,
> and at what size?

## What it does

```
CoinGecko Onchain (new + trending Solana pools)
        │
        ├─► Jupiter    : sell $100 of the token → real price impact, real route, real AMMs
        ├─► Solana RPC : mint/freeze authority, transfer-fee extension, token supply
        ├─► Solana RPC : getProgramAccounts → every holder, ranked, pool vault removed
        │
        ▼
  explainable risk score (0-100)  →  agent decision (IGNORE / WATCH / PAPER_BUY / BLOCKED)
        │
        ├─► dashboard (live console, zero-dependency server)
        ├─► Telegram / Discord alerts
        └─► paper ledger (JSONL) — every decision timestamped, marked to market later
```

**Hard safety rules beat the model.** A live mint authority, a live freeze authority or a
transfer-fee extension that can still charge is a `BLOCKED`, whatever the score says. The
optional LLM layer only *comments* on the verdict; it can never override a blocker.

## Quickstart

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt

python -m tailhound.cli doctor                  # CoinGecko + Solana RPC + Jupiter connectivity
python -m tailhound.cli scan --limit 8          # score the newest pools
python -m tailhound.cli scan --source trending --limit 10 --out candidates.json
python -m tailhound.cli inspect <mint>          # deep-dive one token
python -m tailhound.cli paper --limit 8         # record agent decisions in the paper ledger
python -m tailhound.cli pnl                     # mark the paper portfolio to market
python -m tailhound.cli pnl --close <mint> --close-price 0.0021
python -m tailhound.cli serve --port 8787       # console on http://localhost:8787
```

No API key is required (public tier). Set `CG_API_KEY` for the CoinGecko Analyst plan the
hackathon grants — the client switches headers automatically, and `CG_PRO=1` routes to the
Pro host. `SOLANA_RPC` accepts a comma-separated list; a paid endpoint (Helius/QuickNode)
removes the holder-read budget described below.

### The dashboard

One file, no build step, no CDN, no framework. It is built for an operator watching one
screen: dense rows, keyboard-first (`/` filter, `j`/`k` move, `↵` open the detail drawer,
`r` rescan), sortable columns, and every number traceable to the reason it exists. Clicking a
row opens the full penalty list, the exit probe (size, amount, route), the holder breakdown
and the mint/pool addresses.

It reads its data from `GET /api/candidates`; `POST /api/refresh` is rate-limited to one
scan per 15s and takes a bearer token when `DASHBOARD_TOKEN` is set.

## Real output

```
$ python -m tailhound.cli doctor
coingecko ping: {'gecko_says': '(V3) To the Moon!'}
coingecko coins/list: 21071 coins
geckoterminal new_pools: 20 pools
solana rpc: ok
jupiter route: ok (1DEX, $1 → 0.015364 SOL, impact 0.0000%)
CG_API_KEY: not set (public tier)

$ python -m tailhound.cli scan --source new --limit 4 --min-liquidity 2000 --holder-budget 3
[ 1/4] UBER       score=  0.0 AVOID     -> BLOCKED    liq=$14,589
[ 2/4] ELON       score=  0.0 AVOID     -> BLOCKED    liq=$11,257
[ 3/4] B2P        score= 20.0 AVOID     -> IGNORE     liq=$3,810
[ 4/4] Swan       score= 10.0 AVOID     -> IGNORE     liq=$2,368
wrote 4 candidates -> candidates.json
```

Every point lost comes with a reason
(`-45 liquidity $4,473 (<$5k = exit trap)`, `-22 mint authority still alive`,
`-25 price impact 7.4% on small size`), ordered by cost, so the operator audits the decision
instead of trusting a black box.

Holder numbers on a fresh pump.fun token, taken from the drawer of a live run:

| field | value |
|---|---|
| top 10 token accounts | 97.6% |
| top 10 **owners** (vault removed) | **7.9%** |
| pool vault excluded | 89.7% |
| holders | 218 |

The difference between those first two rows is the whole point of the 0.2.0 review — see below.

## Layout

```
tailhound/
  gecko.py    CoinGecko v3 + GeckoTerminal onchain client (retry, rate-limit aware)
  chain.py    Solana JSON-RPC: mint state, holder distribution, endpoint health
  jupiter.py  quote / exit-depth probe / swap-tx build (dry-run by default)
  score.py    explainable 0-100 risk model
  agent.py    tool loop, hard policy, optional LLM commentary
  hunts.py    the pipeline: discover → dedupe → enrich → score → decide
  paper.py    append-only decision ledger + mark-to-market + close
  notify.py   Telegram / Discord fan-out (dry-run by default)
  server.py   stdlib dashboard server (/api/candidates, /api/health, /api/refresh)
  cli.py      doctor / scan / inspect / paper / pnl / serve
dashboard/index.html   single-file console
docs/probe_rpc.py      which public endpoint serves which method (the evidence)
docs/probe_holders.py  getProgramAccounts vs getTokenLargestAccounts, measured
tests/                 37 tests, no network required
```

## Design decisions worth defending

- **Exit depth is measured, not declared.** Instead of trusting a `liquidity` number,
  TailHound asks Jupiter to route an actual **$100** sell — sized from the token's own price
  and decimals — and scores the reported `priceImpactPct`. A pool can advertise $90k of
  liquidity and still be a trap, and a token with no route at all is blocked instead of
  guessed at.
- **Holders are real.** `getTokenLargestAccounts` is unavailable on every free endpoint we
  tested (measured from two unrelated networks — see `docs/probe_rpc.py`). Holders come from
  `getProgramAccounts` with a memcmp filter on the mint: one call, the entire distribution,
  ~0.2–0.7s. Accounts are resolved to their owner and grouped, and the pool's own vault is
  removed, because the biggest "holder" of a healthy token is usually its own liquidity.
- **Unknown is a value.** A blank cell means "not measurable"; a failed mint lookup scores as
  `authority unknown`, never as "authority revoked"; an oversized holder table says so instead
  of inventing a number.
- **Stateless, dependency-light.** Only `requests`. No SDK, no database, no build step — the
  whole thing runs on a $4 VPS and can be cron'd every minute.
- **Decision-first, price-never.** The tool deliberately does not predict prices. It screens
  for *tradability and rug surface*, which is the part that is measurable.
- **Dry-run everywhere.** Alerts print to stdout unless you configure a channel; swap
  transactions are built but never signed or broadcast by the CLI.

## Known limitations (stated, not hidden)

- **Holder reads are budgeted on the free RPC.** The public endpoint serves only a handful of
  `getProgramAccounts` calls per window: a 14-token scan measured 3–5 holder tables before
  throttling. Each scan therefore spends `--holder-budget` (default 6, most liquid first) and
  caches per mint for 30 minutes; unmeasured rows say
  `deferred — holder-table quota, next scan picks it up` rather than looking like a reading.
  Point `SOLANA_RPC` at a paid endpoint and the budget disappears.
- **Large-cap holder tables are refused on purpose.** One trending token returned a **95 MB**
  body (hundreds of thousands of accounts). Bodies are streamed with a 24 MB cap, so a very
  wide token degrades to `holder table too large to sample` instead of eating the box's RAM.
- **A bonding-curve PDA still counts as a holder.** On a fresh pump.fun token the curve
  legitimately holds most of the supply, and that is real sell pressure — removing it would
  understate risk. It is reported separately as `pool_vault_pct` when the authority matches
  the pool address.

## Roadmap

- [ ] Holder-cohort tracking (who accumulates after the agent flags a token)
- [ ] Wire `dynamicComputeUnitLimit` + Jito bundle submission behind an explicit `--live` flag
- [ ] Score calibration against realised 7-day outcomes from the paper ledger
- [ ] Telegram command interface (`/watch <mint>`)

## License

MIT. Not financial advice — the agent is built to say "no" far more often than "yes".
