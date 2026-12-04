"""Diagnostic: what a clean network can actually read from public Solana RPC.

Answer two questions with real numbers, from outside this box's network:
  1. does `getTokenLargestAccounts` work on any public endpoint?
  2. who owns the top-10 token accounts of a real long-tail mint?
     (pool vault vs real holder — the difference between a real concentration
      warning and a false one)
"""
import json
import sys

import requests

EPS = ["https://api.mainnet-beta.solana.com",
       "https://solana-rpc.publicnode.com",
       "https://solana.publicnode.com",
       "https://solana.drpc.org",
       "https://rpc.ankr.com/solana"]

MINTS = ["9D45aLoVt6eVoRq7119kKp28Msg7AQh8E7T7VRZJpump",
         "CM65K38bqGePYkNQBjGRRDYMhyxgh9xTQg2HPQTFpump"]

TOKEN_PROGRAM = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
TOKEN_2022 = "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"
KNOWN = {
    "So11111111111111111111111111111111111111112": "wrapped SOL mint",
    "675kPX9MHTjS2zt1qfr1NYHuzeLXfQM9H24wFSUt1Mp8": "Raydium AMM v4",
    "whirLbMiicVdio4qvUfM5KAg6Ct8VwpYzGff3uctyCc": "Orca Whirlpool",
    "LBUZKhRxPF3XUpBCjp4YzTKgLccjZhTSDM9YuVaPwxo": "Meteora DLMM",
    "pAMMBay6oceH9fJKBRHGP5D4bD4sWpmSwMn52FMfXEA": "Pump AMM",
    "6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P": "Pump.fun bonding curve",
    "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA": "SPL Token program",
    "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb": "SPL Token-2022 program",
}


def rpc(ep, method, params, timeout=20):
    r = requests.post(ep, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
                      timeout=timeout)
    return r.status_code, r.text


for mint in MINTS:
    print("=" * 78)
    print("MINT", mint)
    got = None
    for ep in EPS:
        code, txt = rpc(ep, "getTokenLargestAccounts", [mint])
        short = txt.replace("\n", " ")[:130]
        print(f"  getTokenLargestAccounts {code} {ep}\n      {short}")
        if code == 200 and '"result"' in txt:
            got = json.loads(txt)["result"]["value"]
            break
    if not got:
        print("  -> unavailable on every public endpoint from this runner")
        continue
    _, sup = rpc(EPS[0], "getTokenSupply", [mint])
    total = float(json.loads(sup)["result"]["value"]["uiAmount"])
    print(f"  supply {total:,.2f}")
    raw = 0.0
    pool = 0.0
    for a in got[:10]:
        code, txt = rpc(EPS[0], "getAccountInfo",
                        [a["address"], {"encoding": "jsonParsed"}], timeout=20)
        owner = ""
        if code == 200 and '"result"' in txt:
            owner = ((json.loads(txt)["result"] or {}).get("value") or {}).get("owner") or ""
        label = KNOWN.get(owner, owner or "?")
        is_vault = owner in (TOKEN_PROGRAM, TOKEN_2022) is False and (
            "Token" not in label and owner != TOKEN_PROGRAM)
        amt = float(a.get("uiAmount") or 0)
        raw += amt
        if owner != TOKEN_PROGRAM and owner != TOKEN_2022:
            pool += amt
        print(f"    {amt:>22,.2f}  {100 * amt / total:6.2f}%  owner={label}")
    print(f"  top10 raw      {100 * raw / total:6.2f}% of supply")
    print(f"  minus non-token-owned we count as AMM/user vaults: {100 * pool / total:6.2f}%")
