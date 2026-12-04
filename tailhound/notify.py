"""Alert fan-out (Telegram / Discord / stdout)."""
from __future__ import annotations

import json
import os

import requests


def _fmt(c: dict) -> str:
    v = c.get("verdict", {})
    m = v.get("metrics", {})
    lines = [
        f"*{c.get('symbol', '?')}* — {v.get('band')} ({v.get('score')}/100)",
        f"`{c.get('mint')}`",
        f"liq ${m.get('liquidity_usd') or 0:,.0f} · vol24h ${m.get('volume_24h_usd') or 0:,.0f} · "
        f"impact {m.get('price_impact_pct')}%",
        f"pool age {m.get('pool_age_hours')}h · top10 {m.get('top10_pct')}%",
        f"→ {c.get('decision', {}).get('action')}: {c.get('decision', {}).get('rationale', '')}",
    ]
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
        return {"sent": r.status_code == 200, "status": r.status_code}
    if hook:
        r = requests.post(hook, json={"content": text}, timeout=15)
        return {"sent": r.status_code in (200, 204), "status": r.status_code}
    return {"sent": False, "reason": "no channel configured"}
