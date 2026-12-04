"""Same question, correct program id: classic SPL vs Token-2022."""
import base64
import json
import time

import requests

EP = "https://api.mainnet-beta.solana.com"
PROGS = {"classic": "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA",
         "token2022": "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"}
MINTS = ["9D45aLoVt6eVoRq7119kKp28Msg7AQh8E7T7VRZJpump",
         "CM65K38bqGePYkNQBjGRRDYMhyxgh9xTQg2HPQTFpump",
         "8TiMkgvsrat9tM2esko8zVTt99LZLpefUM4SnZaziXaQ"]


def rpc(method, params, timeout=60):
    t0 = time.time()
    try:
        r = requests.post(EP, json={"jsonrpc": "2.0", "id": 1, "method": method,
                                    "params": params}, timeout=timeout)
        return r.status_code, r.text, round(time.time() - t0, 2)
    except Exception as e:
        return "ERR", f"{type(e).__name__}: {e}", round(time.time() - t0, 2)


for mint in MINTS:
    _, owner_txt, _ = rpc("getAccountInfo", [mint, {"encoding": "jsonParsed"}])
    owner = (((json.loads(owner_txt)["result"] or {}).get("value") or {}).get("owner")
             if '"result"' in owner_txt else "?")
    prog_name = next((k for k, v in PROGS.items() if v == owner), owner)
    print(f"\n=== {mint}\n    mint owned by: {prog_name}")
    if owner not in PROGS.values():
        print("    (unknown token program; skipping)")
        continue
    code, txt, dt = rpc("getProgramAccounts", [
        owner,
        {"encoding": "base64", "dataSlice": {"offset": 64, "length": 8},
         "filters": [{"memcmp": {"offset": 0, "bytes": mint}}]}])
    print(f"    getProgramAccounts: HTTP {code} in {dt}s, {len(txt)} bytes")
    if code != 200 or '"result"' not in txt:
        print("      body:", txt[:200].replace("\n", " "))
        continue
    res = json.loads(txt)["result"]
    if not res:
        print("      EMPTY result (no token accounts match)")
        continue
    vals = sorted((int.from_bytes(base64.b64decode(a["account"]["data"][0]), "little")
                   for a in res), reverse=True)
    tot = sum(vals)
    print(f"      accounts={len(vals)}  top1={100*vals[0]/tot:.2f}%  "
          f"top10={100*sum(vals[:10])/tot:.2f}%  top20={100*sum(vals[:20])/tot:.2f}%")
    print(f"      total raw units={tot:,}  biggest={vals[0]:,}")
