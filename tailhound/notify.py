"""Alert fan-out (Telegram / Discord / stdout)."""
from __future__ import annotations

import os

import requests

_MD = ("_", "*", "`", "[")


def _esc(text: str) -> str:
    """Escape Telegram legacy-Markdown control characters.

    Token symbols and rationale strings come from third-party feeds; an unescaped
    `_` or `*` made Telegram answer 400 and the alert vanished without a trace.
    """
    out = str(text)
    for ch in _MD:
        out = out.replace(ch, "\\" + ch)
    return out


def _fmt_pct(v) -> str:
    return "n/a" if v is None else f"{v}%"


def _fmt(c: dict) -> str:
    v = c.get("verdict", {}) or {}
    m = v.get("metrics", {}) or {}
    dec = c.get("decision", {}) or {}
    score = v.get("score")
    lines = [
        f"*{_esc(c.get('symbol', '?'))}* — {_esc(v.get('band'))} "
        f"({('n/a' if score is None else score)}/100)",
        f"`{_esc(c.get('mint'))}`",
        f"liq ${m.get('liquidity_usd') or 0:,.0f} · vol24h ${m.get('volume_24h_usd') or 0:,.0f} · "
        f"impact {_fmt_pct(m.get('price_impact_pct'))}",
        f"pool age {m.get('pool_age_hours')}h · top10 {_fmt_pct(m.get('top10_pct'))}",
        f"→ {_esc(dec.get('action'))}: {_esc(dec.get('rationale', ''))}",
    ]
    if v.get("reasons"):
        lines.append(_esc("; ".join(v["reasons"][:2])))
    return "\n".join(lines)


def send(candidate: dict, dry_run: bool = True) -> dict:
    text = _fmt(candidate)
    token = os.getenv("TELEGRAM_BOT_TOKEN")
    chat = os.getenv("TELEGRAM_CHAT_ID")
    hook = os.getenv("DISCORD_WEBHOOK_URL")
    if dry_run or (not token and not hook):
        print("[notify:dry-run]\n" + text)
        return {"sent": False, "reason": "dry-run"}
    if token and chat:
        r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                          json={"chat_id": chat, "text": text, "parse_mode": "Markdown"},
                          timeout=15)
        return {"sent": r.status_code == 200, "status": r.status_code, "body": r.text[:200]}
    if hook:
        r = requests.post(hook, json={"content": text}, timeout=15)
        return {"sent": r.status_code in (200, 204), "status": r.status_code}
    return {"sent": False, "reason": "no channel configured"}