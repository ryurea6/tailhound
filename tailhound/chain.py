"""TailHound on-chain layer: Solana JSON-RPC over plain stdlib + requests.

Four things here were learned the hard way (all measured, see CHANGELOG):

* public endpoints differ in *which methods* they serve. `solana.drpc.org` answers
  HTTP 400 "chain is not available on free plan" for **every** call; publicnode
  answers 403 "Indexed requests require a personal token" for indexed ones.
  Retrying those is pure latency, so an endpoint that says "I cannot do this" is
  remembered per (endpoint, method) instead of being retried every token.
* a JSON-RPC error is not a network error. The old client raised
  "all RPC endpoints failed" for a body that plainly said *why* it had failed.
* `getTokenLargestAccounts` is walled off on every free endpoint (429/403/400 from
  five of them, verified from two unrelated networks). Holders are read with
  `getProgramAccounts` + a memcmp filter on the mint instead: one call, whole
  distribution, ~0.2-0.7s, free.
* that call can return a *lot*: measured 95 MB for one large-cap token. Bodies are
  streamed with a byte cap, so a wide token degrades to "too large to sample"
  instead of eating the box's RAM.
"""
from __future__ import annotations

import base64
import json
import os
import time
from typing import Any

import requests

DEFAULT_ENDPOINTS = ["https://api.mainnet-beta.solana.com",
                     "https://solana-rpc.publicnode.com"]
SOL_MINT = "So11111111111111111111111111111111111111112"
TOKEN_PROGRAM = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
TOKEN_2022_PROGRAM = "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"

_RATE_CODES = {429, -32005, -32016}
# Wording varies per provider ("requires" vs "require", "upgrade to paid", ...) so
# match on the shortest stable fragment. publicnode says:
#   "Indexed requests require a personal token. Get one at ..."
_LIMIT_MARKERS = ("personal token", "paid plan", "upgrade to paid",
                  "not available on free", "access forbidden", "not allowed",
                  "method is disabled", "not supported", "disabled")


class RpcUnavailable(RuntimeError):
    """No endpoint could serve a method; carries the real reasons."""

    def __init__(self, method: str, reasons: list[str]) -> None:
        self.method = method
        self.reasons = reasons
        super().__init__(f"{method}: " + ("; ".join(reasons) or "no endpoint available"))


class ResponseTooLarge(RuntimeError):
    """The node answered with more bytes than we are willing to hold."""


def _clean(text: str, n: int = 90) -> str:
    """Short, URL-free reason text — it ends up in a one-line score explanation."""
    out = str(text).replace("\n", " ").strip()
    for tail in ("Get one at", "get one at", "please upgrade"):
        if tail in out:
            out = out[:out.index(tail)]
    for junk in ("https://", "http://"):
        while junk in out:
            i = out.index(junk)
            j = out.find(" ", i)
            out = (out[:i] + out[j:] if j != -1 else out[:i]).strip()
    return out[:n].strip(" ,;:")


class SolanaClient:
    """JSON-RPC client that survives free-tier endpoints."""

    def __init__(self, rpc_url: str | None = None, timeout: int = 25,
                 attempts: int = 4, max_bytes: int | None = None,
                 patient_s: float = 12.0) -> None:
        raw = rpc_url or os.getenv("SOLANA_RPC") or ""
        self.endpoints = [e.strip() for e in raw.split(",") if e.strip()] or list(DEFAULT_ENDPOINTS)
        self.rpc_url = self.endpoints[0]
        self.timeout = timeout
        self.attempts = attempts
        self.max_bytes = max_bytes or int(os.getenv("SOLANA_MAX_BYTES", str(24 * 1024 * 1024)))
        self.patient_s = patient_s
        self.session = requests.Session()
        self._rr = 0
        self._blocked: dict[str, tuple[float, str]] = {}   # endpoint|method -> (until, why)
        self._reasons: list[str] = []
        self.skipped: list[str] = []
        self.rate_waits = (0.0, 1.5, 3.0)                  # extra tries per endpoint
        # getProgramAccounts is the one heavy method: ~350 free calls a minute is
        # plenty, but bursts get 429'd, so keep a floor between calls.
        self._min_gap = {"getProgramAccounts": 0.8}
        self._last_call: dict[str, float] = {}
        self._throttled: dict[str, float] = {}             # method -> when it last 429'd

    def throttled(self, method: str, within: float = 90.0) -> bool:
        """True if `method` hit a rate limit recently — the caller should stop asking."""
        when = self._throttled.get(method)
        return bool(when) and time.time() - when < within

    # --------------------------------------------------------------- internals
    @staticmethod
    def _classify(status: int, body: dict | None, text: str) -> tuple[str, str]:
        """(kind, reason) with kind in ok | rate | unsupported | fatal."""
        if status == 429:
            return "rate", f"HTTP 429 {_clean(text, 60)}"
        err = (body or {}).get("error")
        if err:
            code = err.get("code")
            msg = str(err.get("message") or err)
            low = msg.lower()
            if code in _RATE_CODES or "rate limit" in low or "too many requests" in low:
                return "rate", f"{code}: {_clean(msg)}"
            if any(m in low for m in _LIMIT_MARKERS):
                return "unsupported", f"{code}: {_clean(msg)}"
            return "fatal", f"{code}: {_clean(msg, 140)}"
        if status in (400, 401, 403, 404, 451):
            if any(m in text.lower() for m in _LIMIT_MARKERS):
                return "unsupported", f"HTTP {status} {_clean(text)}"
            return "fatal", f"HTTP {status} {_clean(text, 140)}"
        if status >= 500:
            return "rate", f"HTTP {status}"
        if body is None or "result" not in body:
            return "fatal", f"HTTP {status} no result field: {_clean(text, 120)}"
        return "ok", ""

    def _order(self, method: str) -> list[str]:
        now = time.time()
        usable, blocked = [], []
        for i in range(len(self.endpoints)):
            ep = self.endpoints[(self._rr + i) % len(self.endpoints)]
            until, _ = self._blocked.get(f"{ep}|{method}", (0.0, ""))
            (usable if until <= now else blocked).append(ep)
        return usable + blocked

    def _read_body(self, r: requests.Response) -> bytes:
        declared = r.headers.get("Content-Length")
        try:
            if declared and int(declared) > self.max_bytes:
                raise ResponseTooLarge(
                    f"{int(declared) // (1 << 20)}MB declared > cap "
                    f"{self.max_bytes // (1 << 20)}MB")
        except ValueError:
            pass
        chunks, total = [], 0
        for chunk in r.iter_content(chunk_size=1 << 20):
            if not chunk:
                continue
            total += len(chunk)
            if total > self.max_bytes:
                raise ResponseTooLarge(f"{total // (1 << 20)}MB+ > cap {self.max_bytes // (1 << 20)}MB")
            chunks.append(chunk)
        return b"".join(chunks)

    # ---------------------------------------------------------------- transport
    def call(self, method: str, params: list[Any] | None = None) -> Any:
        payload = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or []}
        self._reasons = []
        gap = self._min_gap.get(method, 0.0)
        last = self._last_call.get(method)
        if gap and last:
            wait = gap - (time.time() - last)
            if wait > 0:
                time.sleep(wait)
        self._last_call[method] = time.time()

        for _round in range(3):
            for ep in self._order(method):
                key = f"{ep}|{method}"
                until, why = self._blocked.get(key, (0.0, ""))
                if until > time.time():
                    self.skipped.append(f"{ep} ({why})")
                    continue
                for wait in self.rate_waits:
                    if wait:
                        time.sleep(wait)
                    try:
                        r = self.session.post(ep, json=payload, timeout=self.timeout, stream=True)
                    except requests.RequestException as e:
                        self._reasons.append(f"{ep}: {type(e).__name__}")
                        break                                # next endpoint
                    try:
                        raw = self._read_body(r)
                        status, text = r.status_code, raw.decode("utf-8", "replace")
                    except ResponseTooLarge as e:
                        self._reasons.append(f"{ep}: response too large ({e})")
                        raise
                    except requests.RequestException as e:
                        self._reasons.append(f"{ep}: {type(e).__name__}")
                        break
                    finally:
                        r.close()
                    try:
                        body = json.loads(text)
                    except ValueError:
                        body = None
                    kind, reason = self._classify(status, body, text)
                    if kind == "ok":
                        self._blocked.pop(key, None)
                        self._rr = self.endpoints.index(ep)
                        return body["result"]
                    if kind == "unsupported":
                        # permanent for this method here: stop paying for the round-trip
                        self._blocked[key] = (time.time() + 3600.0, reason)
                        self._reasons.append(f"{ep}: {reason}")
                        break
                    if kind == "rate":
                        self._reasons.append(f"{ep}: {reason}")
                        self._throttled[method] = time.time()
                        self._blocked[key] = (time.time() + 20.0, reason)
                        continue                             # same endpoint, after a wait
                    raise RpcUnavailable(method, [f"{ep}: {reason}"])   # our payload is wrong
            # nothing usable right now: if an endpoint frees up shortly, wait for it
            # instead of reporting "unavailable" on a method that works.
            soon = [u for k, (u, _) in self._blocked.items()
                    if k.endswith("|" + method) and u > time.time()]
            if soon and min(soon) - time.time() <= self.patient_s:
                time.sleep(max(0.25, min(soon) - time.time() + 0.25))
                continue
            break
        uniq = list(dict.fromkeys(self._reasons))
        raise RpcUnavailable(method, uniq or ["no endpoint available"])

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
            "transfer_fee": _fee_state(extensions),
        }

    def token_account_owner(self, token_account: str) -> str | None:
        """Authority (wallet) behind a token account — used to spot pool vaults."""
        info = self.call("getAccountInfo", [token_account, {"encoding": "jsonParsed"}])
        value = (info or {}).get("value") or {}
        parsed = ((value.get("data") or {}).get("parsed") or {}).get("info") or {}
        return parsed.get("owner")

    def token_supply(self, mint: str) -> dict:
        res = self.call("getTokenSupply", [mint]) or {}
        v = res.get("value") or {}
        return {"ui_amount": v.get("uiAmount"), "decimals": v.get("decimals"),
                "amount": v.get("amount")}

    def mint_authority_holder(self, mint: str) -> str | None:
        return self.mint_info(mint).get("mint_authority")

    # --------------------------------------------------------- holder analysis
    def _cache_path(self, mint: str) -> str:
        base = os.path.expanduser("~/.tailhound/cache")
        os.makedirs(base, exist_ok=True)
        return os.path.join(base, f"conc_{mint}.json")

    def holder_distribution(self, mint: str, *, program: str | None = None) -> dict:
        """Every token account for `mint`, in one getProgramAccounts call.

        Raw units (not UI units) so the caller can rank, sum and compare against
        supply without another round-trip.
        """
        programs = [program] if program else []
        for p in (TOKEN_PROGRAM, TOKEN_2022_PROGRAM):
            if p not in programs:
                programs.append(p)
        last: Exception | None = None
        for prog in programs:
            try:
                res = self.call("getProgramAccounts", [
                    prog,
                    {"encoding": "base64", "dataSlice": {"offset": 64, "length": 8},
                     "filters": [{"memcmp": {"offset": 0, "bytes": mint}}],
                     "withContext": False}])
            except ResponseTooLarge as e:
                return {"program": prog, "accounts": [], "unavailable_reason":
                        f"holder table too large to sample ({e})"}
            except RpcUnavailable as e:
                last = e
                continue
            amounts: list[tuple[str, int]] = []
            for a in res or []:
                try:
                    raw = base64.b64decode(a["account"]["data"][0])
                    amounts.append((a["pubkey"], int.from_bytes(raw, "little")))
                except (KeyError, TypeError, ValueError):
                    continue
            if amounts:
                return {"program": prog, "accounts": amounts}
        if last is not None:
            return {"program": programs[0], "accounts": [],
                    "unavailable_reason": _clean(str(last), 80)}
        return {"program": programs[0], "accounts": []}

    def holder_concentration(self, mint: str, *, pool_address: str | None = None,
                             top_n: int = 10, max_age_s: int = 1800,
                             exclude_vault: bool = True) -> dict:
        """Top-1/top-10 share of supply, holder count, whale count.

        Two things this does that the naive version did not:
          1. it uses a method that works on the free tier;
          2. it removes the pool's own vault from the ranking. The biggest "holder"
             of a healthy token is usually its liquidity pool — measured: QEPE's
             #2 account (2.76% of supply) is the authority of the QEPE/SOL pool —
             so counting that as a whale punishes a token for being liquid.
        Accounts sharing one authority are grouped, because splitting supply across
        accounts is the standard way to dodge a top-10 check.
        """
        cache = self._cache_path(mint)
        if os.path.exists(cache) and time.time() - os.path.getmtime(cache) < max_age_s:
            try:
                cached = json.load(open(cache))
                if cached:
                    cached["cached"] = True
                    return cached
            except (OSError, ValueError):
                pass

        info = self.mint_info(mint)
        decimals = info.get("decimals") or 0
        dist = self.holder_distribution(mint, program=info.get("owner_program"))
        accts = sorted(dist["accounts"], key=lambda x: -x[1])
        if not accts:
            return {"unavailable_reason": dist.get("unavailable_reason")
                    or "no token accounts found"}
        scale = 10 ** int(decimals)

        try:
            supply_raw = int(info.get("supply") or 0)
        except (TypeError, ValueError):
            supply_raw = 0
        total = float(supply_raw or sum(a for _, a in accts))

        top = accts[:max(top_n, 1)]
        owners: dict[str, int] = {}
        vault_raw = 0.0
        for acct, amount in top:
            try:
                auth = self.token_account_owner(acct) or acct
            except (RpcUnavailable, ResponseTooLarge):
                auth = acct
            if exclude_vault and pool_address and auth == pool_address:
                vault_raw += amount
                continue
            owners[auth] = owners.get(auth, 0) + amount

        ranked = sorted(owners.values(), reverse=True)
        by_account = sum(a for _, a in top)
        by_owner = sum(ranked[:top_n])
        whales = sum(1 for _, a in accts if total and a / total >= 0.01)

        out = {
            "holders_total": len(accts),
            "top1_pct": round(100 * accts[0][1] / total, 2) if total else None,
            "top10_pct": round(100 * by_account / total, 2) if total else None,
            "top10_pct_by_owner": round(100 * by_owner / total, 2) if total else None,
            "top10_unique_owners": len(ranked[:top_n]),
            "pool_vault_pct": round(100 * vault_raw / total, 2) if vault_raw else 0.0,
            "whales_above_1pct": whales,
            "sampled_accounts": len(accts),
            "scanned_top": len(top),
            "supply_ui": round(total / scale, 6) if scale else total,
            "source": "getProgramAccounts/memcmp",
            "token_program": dist.get("program"),
            "cached": False,
        }
        try:
            json.dump(out, open(cache, "w"))
        except OSError:
            pass
        return out

    def has_transfer_fee(self, mint: str) -> bool:
        return bool(self.mint_info(mint).get("transfer_fee"))


def _fee_state(extensions: list[dict]) -> dict | None:
    """Transfer-fee extension, but only the part that can actually cost a seller.

    A mint can carry the extension with 0 basis points and no authority left; that
    cannot take a fee from anyone, so it is not reported as an active fee. The old
    check was `bool(extension_state)` — a dict is truthy, so a 0% fee with no
    authority was flagged as a honeypot risk.
    """
    for e in extensions:
        if e.get("extension") != "transferFeeConfig":
            continue
        state = e.get("state") or {}
        authority = state.get("transferFeeConfigAuthority")
        newer = (state.get("newerTransferFee") or {}).get("transferFeeBasisPoints")
        try:
            bps = int(newer) if newer is not None else 0
        except (TypeError, ValueError):
            bps = 0
        if not authority and bps <= 0:
            return None
        return {"active": True, "basis_points": bps, "authority": authority}
    return None