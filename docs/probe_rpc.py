"""Which public Solana endpoint will serve which method?

Run on CI (`.github/workflows/rpc-probe.yml`) or locally. This is the evidence
behind the endpoint handling in tailhound/chain.py: it is how we learned that
`solana.drpc.org` answers HTTP 400 to *everything* on the free plan, that
publicnode refuses indexed methods with "require a personal token", and that
`getTokenLargestAccounts` is walled off on all of them.

    python docs/probe_rpc.py
"""
import json

import requests

EPS = ["https://api.mainnet-beta.solana.com",
       "https://solana-rpc.publicnode.com",
       "https://solana.publicnode.com",
       "https://solana.drpc.org",
       "https://rpc.ankr.com/solana"]

MINT = "9D45aLoVt6eVoRq7119kKp28Msg7AQh8E7T7VRZJpump"
TOKEN_PROGRAM = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
TOKEN_2022 = "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"

CALLS = [
    ("getHealth", []),
    ("getAccountInfo", [MINT, {"encoding": "jsonParsed"}]),
    ("getTokenSupply", [MINT]),
    ("getTokenLargestAccounts", [MINT]),          # documented as unavailable
    ("getProgramAccounts", [TOKEN_2022,           # the method TailHound uses
                            {"encoding": "base64", "dataSlice": {"offset": 64, "length": 8},
                             "filters": [{"memcmp": {"offset": 0, "bytes": MINT}}]}]),
]


def probe(ep, method, params, timeout=30):
    try:
        r = requests.post(ep, json={"jsonrpc": "2.0", "id": 1, "method": method,
                                    "params": params}, timeout=timeout)
    except Exception as e:                                     # noqa: BLE001
        return f"ERR {type(e).__name__}"
    body = r.text.replace("\n", " ")[:110]
    tag = "ok" if (r.status_code == 200 and '"result"' in body) else str(r.status_code)
    if tag == "ok" and method == "getProgramAccounts":
        try:
            n = len(json.loads(r.text)["result"])
            tag = f"ok ({n} accounts, {len(r.content) // 1024} KB)"
        except (ValueError, KeyError, TypeError):
            pass
    return f"{tag:<26} {body if tag != 'ok' else ''}"


for method, params in CALLS:
    print(f"\n### {method}")
    for ep in EPS:
        print(f"  {ep:<42} {probe(ep, method, params)}")
