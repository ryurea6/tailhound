"""The agent layer.

The agent owns a small tool loop and turns raw market + on-chain facts into an
actionable decision with a written rationale:

    discover -> enrich -> score -> decide -> (paper) execute -> journal

A deterministic policy is always active. If an OpenAI-compatible LLM endpoint is
configured (`LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL`) the agent additionally asks
the model to sanity-check the verdict and write the operator note; the model never
overrides hard safety rules such as live-authority mints.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from typing import Any

import requests

from .chain import SolanaClient
from .jupiter import Jupiter
from .score import Verdict


@dataclass
class Decision:
    action: str                # IGNORE | WATCH | PAPER_BUY | BLOCKED
    size_usd: float = 0.0
    rationale: str = ""
    model_note: str | None = None
    blockers: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"action": self.action, "size_usd": self.size_usd,
                "rationale": self.rationale, "model_note": self.model_note,
                "blockers": self.blockers}


class Policy:
    """Hard rules that no model may override."""

    def __init__(self, max_size_usd: float = 150.0, min_score: float = 60.0) -> None:
        self.max_size_usd = max_size_usd
        self.min_score = min_score

    def size_for(self, verdict: Verdict) -> float:
        # Kelly-ish ladder: the better the score, the bigger the paper ticket.
        if verdict.score >= 85:
            return self.max_size_usd
        if verdict.score >= 75:
            return round(self.max_size_usd * 0.6, 2)
        if verdict.score >= 65:
            return round(self.max_size_usd * 0.3, 2)
        return round(self.max_size_usd * 0.15, 2)

    def decide(self, verdict: Verdict) -> Decision:
        m = verdict.metrics
        blockers: list[str] = []
        if verdict.band == "UNKNOWN" or m.get("enrichment_failed"):
            return Decision("SKIPPED", 0.0, "no decision: data unavailable",
                            blockers=["enrichment failed"])
        if m.get("exit_measurable") is False:
            return Decision("BLOCKED", 0.0,
                            "hard stop: exit depth not measurable (no route/price)",
                            blockers=["unmeasurable exit"])
        # Blockers are checked before the score band: a token with a live mint
        # authority used to be reported as "IGNORE" whenever its score was low,
        # which hid the actual reason it must never be traded.
        if m.get("mint_authority") and m.get("mint_authority") != "unknown":
            blockers.append("mint authority live")
        if m.get("freeze_authority") and m.get("freeze_authority") != "unknown":
            blockers.append("freeze authority live")
        if m.get("transfer_fee"):
            blockers.append("transfer-fee extension")
        if blockers:
            return Decision("BLOCKED", 0.0,
                            "hard stop: " + ", ".join(blockers), blockers=blockers)
        if verdict.band == "AVOID":
            return Decision("IGNORE", 0.0,
                            f"score {verdict.score}: " + "; ".join(verdict.reasons[:3]),
                            blockers=blockers)
        if verdict.score >= self.min_score:
            return Decision("PAPER_BUY", self.size_for(verdict),
                            f"score {verdict.score} in band {verdict.band}")
        if verdict.score >= 45:
            return Decision("WATCH", 0.0, f"score {verdict.score}: on the fence")
        return Decision("IGNORE", 0.0, f"score {verdict.score}: too risky")


class Agent:
    def __init__(self, chain: SolanaClient | None = None, jupiter: Jupiter | None = None,
                 policy: Policy | None = None) -> None:
        self.chain = chain or SolanaClient()
        self.jupiter = jupiter or Jupiter()
        self.policy = policy or Policy(
            max_size_usd=float(os.getenv("AGENT_MAX_SIZE_USD", "150")),
            min_score=float(os.getenv("AGENT_MIN_SCORE", "60")))

    # ------------------------------------------------------------------ tools
    def tool_depth(self, mint: str, size_usd: float = 100.0,
                   price_usd: float | None = None, decimals: int | None = None) -> dict:
        return self.jupiter.depth(mint, size_usd=size_usd,
                                  price_usd=price_usd, decimals=decimals)

    def tool_onchain(self, mint: str, pool_address: str | None = None,
                     holders: bool = True) -> dict:
        out: dict[str, Any] = {}
        try:
            out["mint"] = self.chain.mint_info(mint)
        except Exception as e:                      # noqa: BLE001 - reported, not swallowed
            out["mint_error"] = str(e)
        if not holders:
            # free-tier RPC has a small per-window quota for the holder table; a
            # scan that spends it here leaves later tokens unmeasured. Deferred
            # tokens are scored as unknown and filled in on the next scan.
            out["concentration_deferred"] = True
            return out
        try:
            out["concentration"] = self.chain.holder_concentration(
                mint, pool_address=pool_address)
        except Exception as e:                      # noqa: BLE001
            out["concentration_error"] = str(e)
        return out

    # ------------------------------------------------------------- model note
    def model_note(self, payload: dict) -> str | None:
        base = os.getenv("LLM_BASE_URL")
        key = os.getenv("LLM_API_KEY")
        model = os.getenv("LLM_MODEL", "gpt-4o-mini")
        if not base or not key:
            return None
        try:
            r = requests.post(f"{base.rstrip('/')}/chat/completions",
                              headers={"Authorization": f"Bearer {key}",
                                       "Content-Type": "application/json"},
                              json={"model": model, "temperature": 0.2,
                                    "messages": [
                                        {"role": "system", "content":
                                         "You are TailHound's risk analyst. In <=40 words, say whether the "
                                         "verdict is justified and name the single biggest unknown."},
                                        {"role": "user", "content": json.dumps(payload)[:4000]}]},
                              timeout=45)
            r.raise_for_status()
            return r.json()["choices"][0]["message"]["content"].strip()
        except Exception as e:                      # noqa: BLE001 - optional enrichment
            return f"(model unavailable: {e})"

    # ----------------------------------------------------------------- decide
    def decide(self, verdict: Verdict, candidate: dict) -> Decision:
        d = self.policy.decide(verdict)
        d.model_note = self.model_note({"candidate": candidate, "verdict": verdict.to_dict(),
                                        "policy_decision": d.to_dict()})
        return d
