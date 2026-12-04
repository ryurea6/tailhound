"""Regression tests for the on-chain layer.

Each test locks down a bug that was observed against live free-tier endpoints on
2026-12-04 (see CHANGELOG 0.2.0), so a future refactor cannot quietly bring it back.
"""
import json

import pytest

from tailhound.chain import (ResponseTooLarge, RpcUnavailable, SolanaClient,
                             _fee_state)

TOKEN_2022 = "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"


class FakeResp:
    def __init__(self, body, status=200, headers=None):
        self._raw = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.status_code = status
        self.headers = headers or {"Content-Length": str(len(self._raw))}

    def iter_content(self, chunk_size=1024):
        for i in range(0, len(self._raw), chunk_size):
            yield self._raw[i:i + chunk_size]

    def close(self):
        pass


class FakeSession:
    """Answers from a script: {url: [(status, body), ...]} then repeats the last."""

    def __init__(self, script):
        self.script = {k: list(v) for k, v in script.items()}
        self.calls = []

    def post(self, url, json=None, timeout=None, stream=False):
        self.calls.append(url)
        seq = self.script.get(url) or [(500, {"error": "no script"})]
        status, body = seq.pop(0) if len(seq) > 1 else seq[0]
        return FakeResp(body, status)


def client(endpoints, script, **kw):
    c = SolanaClient(rpc_url=",".join(endpoints), **kw)
    c.session = FakeSession(script)
    return c


# --------------------------------------------------------------- classification
@pytest.mark.parametrize("status,body,kind", [
    (400, {"id": 1, "error": {"code": 35, "message": "chain is not available on free plan, please upgrade to paid plan"}}, "unsupported"),
    (403, {"error": {"code": -32602, "message": "Indexed requests require a personal token."}}, "unsupported"),
    (429, {"error": {"code": 429, "message": "Too many requests for a specific RPC call"}}, "rate"),
    (200, {"error": {"code": -32005, "message": "Rate limit exceeded"}}, "rate"),
    (200, {"error": {"code": -32602, "message": "Invalid params: wrong offset"}}, "fatal"),
    (200, {"jsonrpc": "2.0", "id": 1, "result": {"ok": 1}}, "ok"),
])
def test_classification(status, body, kind):
    assert SolanaClient._classify(status, body, json.dumps(body))[0] == kind


def test_permanently_unsupported_endpoint_is_not_retried():
    """The old client burned 6 attempts + backoff on an endpoint that will never
    answer (drpc: 'chain is not available on free plan' for every call)."""
    good = "https://good.example"
    bad = "https://bad.example"
    c = client([bad, good], {
        bad: [(400, {"error": {"code": 35, "message": "chain is not available on free plan"}})],
        good: [(200, {"jsonrpc": "2.0", "id": 1, "result": "ok"})],
    })
    assert c.call("getHealth") == "ok"
    assert c.session.calls.count(bad) == 1, c.session.calls
    c.call("getHealth")
    assert c.session.calls.count(bad) == 1, "unsupported endpoint was retried on the next call"


def test_rate_limited_endpoint_is_retried_then_succeeds():
    ep = "https://limited.example"
    c = client([ep], {ep: [
        (429, {"error": {"code": 429, "message": "Too many requests for a specific RPC call"}}),
        (200, {"jsonrpc": "2.0", "id": 1, "result": "ok"}),
    ]})
    c.rate_waits = (0.0, 0.0, 0.0)          # keep the test fast
    assert c.call("getTokenSupply", ["x"]) == "ok"


def test_fatal_error_is_raised_immediately_with_the_real_reason():
    """Our own bad params must not be disguised as 'all endpoints failed'."""
    ep = "https://node.example"
    c = client([ep], {ep: [(200, {"error": {"code": -32602, "message": "Invalid params: bad filter"}})]})
    with pytest.raises(RpcUnavailable) as ei:
        c.call("getProgramAccounts", ["x"])
    assert "Invalid params" in str(ei.value)
    assert len(c.session.calls) == 1


def test_oversized_response_is_refused_from_the_header_alone():
    ep = "https://node.example"
    c = client([ep], {ep: [(200, {"jsonrpc": "2.0", "id": 1, "result": []})]}, max_bytes=1024)
    c.session.script[ep] = [(200, {"jsonrpc": "2.0", "id": 1, "result": []})]
    # pretend the node announces a 95MB body (measured size of one large-cap holder table)
    orig = c.session.post

    def post(url, **kw):
        r = orig(url, **kw)
        r.headers = {"Content-Length": str(95 * 1024 * 1024)}
        return r
    c.session.post = post
    with pytest.raises(ResponseTooLarge):
        c.call("getProgramAccounts", ["x"])


# ------------------------------------------------------------ holder analysis
def _accounts(pairs):
    import base64
    return [{"pubkey": k, "account": {"data": [base64.b64encode(v.to_bytes(8, "little")).decode()]}}
            for k, v in pairs]


def test_pool_vault_is_not_counted_as_a_whale():
    """Measured: QEPE's #2 token account (2.76% of supply) *is* the QEPE/SOL pool."""
    mint, pool = "MintX", "PoolAuthorityX"
    accts = _accounts([("A", 1_000), ("B", 500), ("C", 500)])   # 50 / 25 / 25 %
    holders = {"A": pool, "B": "WalletB", "C": "WalletC"}
    c = SolanaClient(rpc_url="https://node.example")
    c.mint_info = lambda m: {"decimals": 0, "supply": "2000", "owner_program": TOKEN_2022}
    c.holder_distribution = lambda m, program=None: {"program": program, "accounts":
                                                     [(a["pubkey"], 500 if a["pubkey"] != "A" else 1000)
                                                      for a in accts]}
    c.token_account_owner = lambda a: holders[a]
    out = c.holder_concentration(mint, pool_address=pool, max_age_s=0)
    assert out["pool_vault_pct"] == 50.0
    assert out["top10_pct"] == 100.0                 # what the naive number would say
    assert out["top10_pct_by_owner"] == 50.0         # B + C only, 25 + 25
    assert out["holders_total"] == 3


def test_accounts_sharing_one_owner_are_grouped():
    accts = [("A", 400), ("B", 400), ("C", 200)]
    holders = {"A": "Whale", "B": "Whale", "C": "Other"}
    c = SolanaClient(rpc_url="https://node.example")
    c.mint_info = lambda m: {"decimals": 0, "supply": "1000", "owner_program": TOKEN_2022}
    c.holder_distribution = lambda m, program=None: {"program": program, "accounts": accts}
    c.token_account_owner = lambda a: holders[a]
    out = c.holder_concentration("MintY", max_age_s=0)
    assert out["top10_unique_owners"] == 2
    assert out["top10_pct_by_owner"] == 100.0


def test_missing_distribution_says_why():
    c = SolanaClient(rpc_url="https://node.example")
    c.mint_info = lambda m: {"decimals": 6, "supply": "1", "owner_program": TOKEN_2022}
    c.holder_distribution = lambda m, program=None: {
        "program": program, "accounts": [], "unavailable_reason": "429: too many requests"}
    out = c.holder_concentration("MintZ", max_age_s=0)
    assert out["unavailable_reason"] == "429: too many requests"
    assert "top10_pct" not in out


# ------------------------------------------------------------------ fee state
def test_zero_fee_extension_without_authority_is_not_a_honeypot():
    state = [{"extension": "transferFeeConfig", "state": {
        "transferFeeConfigAuthority": None, "newerTransferFee": {"transferFeeBasisPoints": 0}}}]
    assert _fee_state(state) is None


def test_live_fee_authority_is_reported():
    state = [{"extension": "transferFeeConfig", "state": {
        "transferFeeConfigAuthority": "SomeAuthority",
        "newerTransferFee": {"transferFeeBasisPoints": 500}}}]
    fee = _fee_state(state)
    assert fee["active"] is True and fee["basis_points"] == 500