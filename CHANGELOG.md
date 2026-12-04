# Changelog

## 0.1.1 — self-review fixes (2026-12-04)

Three real bugs found by auditing the code against what the README claims.

### 1. Exit probe was sized wrong (critical — invalidated the headline feature)

`Jupiter.depth()` sized the sell as `size_usd / SOL_PRICE * 1e9` **base units of the token under
test**. For a $0.00193 token with 6 decimals that is ~$0.97 — a 100x undersized probe, so thin
tokens showed almost no price impact and scored as safe.

Measured before/after on `9D45a…pump` (QEPE):

| probe | amount | notional | price impact |
|---|---|---|---|
| old | 500,000,000 base units | $0.97 | 0.82% |
| fixed | 51,813,471,502 base units | $100.00 | 1.01% |

On a genuinely thin pool the same bug reported `0.0%` on a route where the real $100 exit costs
`23.7%`. Fixed by `exit_probe_amount(size_usd, price_usd, decimals)`; `depth()` now refuses to
guess (returns `ok: False`) when price/decimals are unknown.

### 2. Unmeasurable exit could still be a `PAPER_BUY`

Tokens with **no route at all** scored 65/100 (unknown liquidity −12, holders unknown −8, pool <1h
−15) and the policy bought them. "I cannot quote this" must never be a buy signal: the policy now
hard-stops with `BLOCKED — exit depth not measurable`, and unknown/zero liquidity costs −45.

### 3. Paper ledger duplicated positions on every run

`record_decisions()` appended a new `PAPER_BUY` each time the agent re-scanned the same token, so
running `tailhound paper` three times opened a 3x position. The ledger now tracks open mints and
skips duplicates.

### Smaller fixes

- `hunt()` truncated to `limit` **before** sorting by liquidity, so `--limit 1` returned whatever
  the feed listed first instead of the most liquid candidate. Sort now happens first.
- `GET /api/candidates` ran the scan synchronously and could hang the request for ~30s; it now
  triggers the background scan thread and returns the cached result immediately.
- `scan --notify-dry-run` was `store_true, default=True` — a flag that could never be false. Replaced
  with `--notify-live` (dry-run stays the default).

Tests: 11 → 16 (`tests/test_jupiter.py`, `tests/test_regressions.py`). All green.
