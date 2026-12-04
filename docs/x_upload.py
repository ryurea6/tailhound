#!/usr/bin/env python3
"""Upload the demo video to X via the web composer and post it (public demo link)."""
import json
import sys
import time

from playwright.sync_api import sync_playwright

VIDEO = "/home/ubuntu/projects/tailhound/docs/tailhound-demo.mp4"
CHROME = "/home/ubuntu/.cache/ms-playwright/chromium-1255/chrome-linux64/chrome"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/131.0.0.0 Safari/537.36")
OUT = "/home/ubuntu/projects/tailhound/docs"

LINES = [
    "TailHound — hunt the long tail of Solana.",
    "",
    "One question per token: can you actually get out?",
    "CoinGecko onchain + Jupiter exit-depth + Solana RPC → score → agent decision.",
    "",
    "Long Tail hackathon entry.",
    "github.com/ryurea6/tailhound",
]
TEXT = chr(10).join(LINES)
assert len(TEXT) <= 280, len(TEXT)

toks = json.load(open("/home/ubuntu/.hermes/wallets/twitter_auth_tokens.json"))
rec = next(a for a in toks if a.get("handle", "").lstrip("@") == "ryurea6")

with sync_playwright() as p:
    b = p.chromium.launch(executable_path=CHROME, headless=True,
                          args=["--no-sandbox", "--disable-dev-shm-usage",
                                "--disable-blink-features=AutomationControlled"])
    ctx = b.new_context(viewport={"width": 1280, "height": 950}, user_agent=UA)
    ctx.add_cookies([
        {"name": "auth_token", "value": rec["token"], "domain": ".x.com", "path": "/", "httpOnly": True, "secure": True},
        {"name": "ct0", "value": rec["ct0"], "domain": ".x.com", "path": "/", "httpOnly": False, "secure": True},
    ])
    pg = ctx.new_page()
    pg.goto("https://x.com/compose/post", wait_until="domcontentloaded", timeout=60000)
    time.sleep(6)
    print("url:", pg.url, "| text len:", len(TEXT))

    fi = pg.query_selector('input[type="file"]')
    if not fi:
        pg.screenshot(path=f"{OUT}/x_upload_fail.png")
        sys.exit("no file input")
    fi.set_input_files(VIDEO)
    print("uploading…")
    time.sleep(25)

    box = (pg.query_selector('div[role="dialog"] [data-testid^="tweetTextarea_"]')
           or pg.query_selector('[data-testid^="tweetTextarea_"]'))
    if box:
        box.click()
        pg.keyboard.type(TEXT, delay=6)
        time.sleep(2)

    btn = None
    for _ in range(30):
        for sel in ('[data-testid="tweetButton"]', '[data-testid="tweetButtonInline"]'):
            for el in pg.query_selector_all(sel):
                try:
                    if el.is_enabled() and el.is_visible():
                        btn = el
                except Exception:
                    pass
        if btn:
            break
        time.sleep(3)
    print("post button:", bool(btn))
    pg.screenshot(path=f"{OUT}/x_upload_ready.png")
    if not btn:
        sys.exit("post button never enabled")

    btn.click()
    print("posting…")
    time.sleep(18)
    pg.goto("https://x.com/ryurea6", wait_until="domcontentloaded", timeout=60000)
    time.sleep(10)
    body = pg.inner_text("body")
    ok = "TailHound" in body
    link = pg.evaluate("""() => {
        const arts=[...document.querySelectorAll('article')];
        for (const a of arts) {
            if ((a.innerText||'').includes('TailHound')) {
                const l=a.querySelector('a[href*="/status/"]');
                if (l) return 'https://x.com' + l.getAttribute('href');
            }
        }
        return null;
    }""")
    print("post visible:", ok, "| url:", link)
    pg.screenshot(path=f"{OUT}/x_posted.png")
    json.dump({"post_url": link, "visible": ok}, open(f"{OUT}/x_post.json", "w"), indent=1)
    b.close()