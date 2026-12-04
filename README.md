# TailHound 🐕🦺

**Hunt the long tail of Solana — with CoinGecko data, live exit-depth checks and an agent that
records every decision before the outcome is known.**

Long Tail hackathon entry (CoinGecko API × Superteam, Dec 2026) — tracks:
**AI Agents** + **Trading & Financial Markets**.

![dashboard](docs/dashboard.png)

---

## The problem

CoinGecko's dataset covers **21,000+ coins** and onchain data for **51M+ tokens**. The interesting
part of that tail — freshly launched Solana tokens — is also where people get destroyed: no
liquidity, live mint authority, 90% of supply in ten wallets, and an exit that costs 20% in
price impact. Existing screeners show *price*. Almost none show **whether you can get out**.

TailHound answers one question, honestly, per token:

> Given this token's liquidity, real routing depth and mint-level facts — is it tradeable, and at
> what size?

## What it does

```
CoinGecko Onchain (new + trending Solana pools)
        │
        ├─► Jupiter  : sell $100 of the token → real price impact, real route, real AMMs
        ├─► Solana RPC: mint/freeze authority, transfer-fee extension, token supply
        ├─► Solana RPC: largest accounts → top-1 / top-10 concentration, whale count
        │
        ▼
  explainable risk score (0-100)  →  agent decision (IGNORE / WATCH / PAPER_BUY / BLOCKED)
        │
        ├─► dashboard (live table, zero-dependency server)
        ├─► Telegram / Discord alerts
        └─► paper ledger (JSONL) — every decision timestamped, marked to market later
```

**Hard safety rules win over the model.** A live mint authority, a live freeze authority or a
transfer-fee extension is a `BLOCKED`, regardless of how good the score looks. The optional LLM
layer only *comments* on the verdict — it can never override a blocker.

## Quickstart

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt

python -m tailhound.cli doctor          # CoinGecko + Solana RPC + Jupiter connectivity
python -m tailhound.cli scan --limit 8  # score the newest pools
python -m tailhound.cli scan --source trending --limit 10 --out candidates.json
python -m tailhound.cli inspect <mint>  # deep-dive one token
python -m tailhound.cli paper --limit 8 # record agent decisions in the paper ledger
python -m tailhound.cli pnl             # mark the paper portfolio to market
python -m tailhound.cli serve --port 8787   # dashboard on http://localhost:8787
```

No API key is required (public tier). Set `CG_API_KEY` for the CoinGecko Analyst plan the
hackathon grants — the client switches headers automatically, and `CG_PRO=1` routes to the Pro
host.

## Real output

```
$ python -m tailhound.cli doctor
coingecko ping: {'gecko_says': '(V3) To the Moon!'}
coingecko coins/list: 21093 coins
geckoterminal new_pools: 20 pools
solana rpc: ok
jupiter route: {... 'routePlan': [{'swapInfo': {'label': 'BisonFi' ...

$ python -m tailhound.cli scan --source trending --limit 8 --min-liquidity 15000
[ 1/8] ACT    score= 92.0 WATCH     -> PAPER_BUY  liq=$1,025,598
[ 2/8] KLED   score= 82.0 WATCH     -> PAPER_BUY  liq=$405,973
[ 3/8] QI     score= 92.0 WATCH     -> PAPER_BUY  liq=$151,926
[ 6/8] Emmy   score= 72.0 CAUTION   -> PAPER_BUY  liq=$91,385
[ 7/8] STRK   score= 43.0 HIGH_RISK -> BLOCKED    liq=$84,765   # live mint authority
```

Every point lost comes with a reason (`-45 liquidity $4,120 (<$5k = exit trap)`,
`-22 mint authority still live`, `-25 price impact 7.4% on small size`), so the operator can audit
the decision instead of trusting a black box.

## Layout

```
tailhound/
  gecko.py    CoinGecko v3 + GeckoTerminal onchain client (retry, rate-limit aware)
  chain.py    Solana JSON-RPC: mint state, supply, largest accounts, extensions
  jupiter.py  quote / exit-depth probe / swap-tx build (dry-run by default)
  score.py    explainable 0-100 risk model
  agent.py    tool loop, hard policy, optional LLM commentary
  hunts.py    the pipeline: discover → enrich → score → decide
  paper.py    append-only decision ledger + mark-to-market
  notify.py   Telegram / Discord fan-out (dry-run by default)
  server.py   stdlib dashboard server (/api/candidates, /api/health, /api/refresh)
  cli.py      doctor / scan / inspect / paper / pnl / serve
dashboard/index.html   single-file UI
tests/                 7 tests, no network required
```

## Design decisions worth defending

- **Honest exit depth.** Instead of trusting a `liquidity` number, TailHound asks Jupiter to route
  an actual **$100** sell — sized from the token's own price and decimals — and scores the reported
  `priceImpactPct`. A pool can advertise $90k of liquidity and still be a trap, and a token with no
  route at all is blocked instead of guessed at. (This sizing was the first bug found in self-review:
  see [CHANGELOG.md](CHANGELOG.md).)
- **Stateless, dependency-light.** Only `requests`. No SDK, no database, no build step — the whole
  thing runs on a $4 VPS and can be cron'd every minute.
- **Decision-first, price-never.** The tool deliberately does not predict prices. It screens for
  *tradability and rug surface*, which is the part that is measurable.
- **Dry-run everywhere.** Alerts print to stdout unless you configure a channel; swap
  transactions are built but never signed or broadcast by the CLI.

## Known limitation (stated, not hidden)

`getTokenLargestAccounts` is hard-throttled on public Solana RPC — holder concentration is therefore
best-effort: results are cached per mint, and when the call is impossible the scorer **says so**
(`-8 holder distribution unavailable`) instead of inventing a number. Point `SOLANA_RPC` at a paid
endpoint (Helius/QuickNode) and the same code returns full top-1/top-10 numbers.

## Roadmap

- [ ] Holder-cohort tracking (who accumulates after the agent flags a token)
- [ ] Wire `dynamicComputeUnitLimit` + Jito bundle submission behind an explicit `--live` flag
- [ ] Score calibration against realised 7-day outcomes from the paper ledger
- [ ] Telegram command interface (`/watch <mint>`)

## License

MIT. Not financial advice — the agent is built to say "no" far more often than "yes".
