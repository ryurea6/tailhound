#!/usr/bin/env python3
"""Replace the TailHound demo post: delete the stale cut, publish the re-cut.

Why a script instead of two manual clicks: deleting the wrong post or posting twice
is not recoverable, so every step is asserted and the outcome is written down.

    python docs/x_repost.py            # delete old post (if present) + post new video

Reads the session cookie for @ryurea6 from ~/.hermes/wallets/twitter_auth_tokens.json.
"""
import json
import os
import sys
import time

from playwright.sync_api import sync_playwright

DOCS = os.path.dirname(os.path.abspath(__file__))
VIDEO = os.path.join(DOCS, "tailhound-demo.mp4")
POST_JSON = os.path.join(DOCS, "x_post.json")
CHROME = "/home/ubuntu/.cache/ms-playwright/chromium-1255/chrome-linux64/chrome"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/131.0.0.0 Safari/537.36")
HANDLE = "ryurea6"

TEXT = """TailHound — hunt the long tail of Solana.

One question per token: can you actually get out?

Live: top-10 holders = 97.6% of supply; 89.7% is the pool's own vault. Remove it: 7.9%.

@coingecko onchain + Jupiter + Solana RPC.
Long Tail hackathon · github.com/ryurea6/tailhound"""


def cookie_context(p, tokens):
    rec = next(a for a in tokens if a.get("handle", "").lstrip("@") == HANDLE)
    assert rec.get("token") and rec.get("ct0"), "no session cookie for @ryurea6"
    b = p.chromium.launch(executable_path=CHROME, headless=True,
                          args=["--no-sandbox", "--disable-dev-shm-usage",
                                "--disable-blink-features=AutomationControlled"])
    ctx = b.new_context(viewport={"width": 1280, "height": 950}, user_agent=UA)
    ctx.add_cookies([
        {"name": "auth_token", "value": rec["token"], "domain": ".x.com", "path": "/",
         "httpOnly": True, "secure": True},
        {"name": "ct0", "value": rec["ct0"], "domain": ".x.com", "path": "/",
         "httpOnly": False, "secure": True},
    ])
    return b, ctx


def delete_post(pg, url):
    """Delete `url` through the web UI. Returns 'deleted' | 'gone' | 'failed'."""
    pg.goto(url, wait_until="domcontentloaded", timeout=60000)
    time.sleep(6)
    body = pg.inner_text("body")
    if "This post was deleted" in body or "Hmm...this page" in body or "doesn’t exist" in body:
        print("  already gone")
        return "gone"

    article = pg.query_selector("article")
    if not article:
        print("  no article on the status page")
        return "failed"

    caret = article.query_selector('[data-testid="caret"]')
    if not caret:
        print("  no caret menu — is the session valid?")
        return "failed"
    caret.click()
    time.sleep(2)

    item = None
    for el in pg.query_selector_all('[role="menuitem"]'):
        txt = (el.inner_text() or "").strip().lower()
        if txt.startswith("delete") or txt.startswith("hapus"):
            item = el
            break
    if not item:
        print("  delete item not found in menu:",
              [e.inner_text().strip()[:20] for e in pg.query_selector_all('[role="menuitem"]')])
        return "failed"
    item.click()
    time.sleep(2)

    confirm = pg.query_selector('[data-testid="confirmationSheetConfirm"]')
    if confirm:
        confirm.click()
        time.sleep(6)
    else:
        pg.screenshot(path=os.path.join(DOCS, "x_delete_fail.png"))
        print("  no confirm sheet")
        return "failed"

    pg.goto(url, wait_until="domcontentloaded", timeout=60000)
    time.sleep(5)
    body = pg.inner_text("body")
    ok = ("This post was deleted" in body or "Hmm...this page" in body
          or "doesn’t exist" in body)
    print("  delete confirmed:", ok)
    return "deleted" if ok else "failed"


def post_video(pg):
    pg.goto("https://x.com/compose/post", wait_until="domcontentloaded", timeout=60000)
    time.sleep(6)
    fi = pg.query_selector('input[type="file"]')
    if not fi:
        pg.screenshot(path=os.path.join(DOCS, "x_upload_fail.png"))
        sys.exit("no file input on the compose page")
    fi.set_input_files(VIDEO)
    print("  uploading", os.path.basename(VIDEO), f"({os.path.getsize(VIDEO)/1e6:.2f} MB)…")

    # the post button only enables once X has finished transcoding
    btn = None
    for _ in range(50):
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
    if not btn:
        pg.screenshot(path=os.path.join(DOCS, "x_upload_stuck.png"))
        sys.exit("post button never enabled (upload/transcode stalled)")

    box = (pg.query_selector('div[role="dialog"] [data-testid^="tweetTextarea_"]')
           or pg.query_selector('[data-testid^="tweetTextarea_"]'))
    if box:
        box.click()
        pg.keyboard.type(TEXT, delay=5)
        time.sleep(2)
    print("  text length:", len(TEXT))
    pg.screenshot(path=os.path.join(DOCS, "x_upload_ready.png"))

    btn.click()
    print("  posting…")
    # X needs a while to transcode + publish; the timeline also lags behind. Poll it
    # instead of checking once — the first run reported "no URL" for a post that was
    # in fact live, which is exactly the kind of false negative this file exists to
    # avoid.
    link = None
    for attempt in range(6):
        time.sleep(12)
        pg.goto(f"https://x.com/{HANDLE}", wait_until="domcontentloaded", timeout=60000)
        time.sleep(7)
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
        print(f"  timeline check {attempt + 1}/6: {link or 'not visible yet'}")
        if link:
            break
    pg.screenshot(path=os.path.join(DOCS, "x_posted.png"))
    return link


def main():
    if len(TEXT) > 280:
        sys.exit(f"text is {len(TEXT)} chars, over the 280 limit")
    tokens = json.load(open("/home/ubuntu/.hermes/wallets/twitter_auth_tokens.json"))
    old = {}
    if os.path.exists(POST_JSON):
        old = json.load(open(POST_JSON))
    old_url = old.get("post_url")

    with sync_playwright() as p:
        b, ctx = cookie_context(p, tokens)
        pg = ctx.new_page()

        status = "skipped"
        if old_url:
            print("1/2 deleting", old_url)
            status = delete_post(pg, old_url)
            if status == "failed":
                pg.screenshot(path=os.path.join(DOCS, "x_delete_failed.png"))
                b.close()
                sys.exit("could not delete the old post — nothing was published")

        print("2/2 posting the re-cut")
        link = post_video(pg)
        b.close()

    print("new post:", link)
    if not link:
        sys.exit("post finished but no status URL was found on the profile")
    json.dump({"post_url": link, "deleted_old": old_url, "delete_status": status,
               "video_seconds": 127.96, "posted_at": time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                                                   time.gmtime())},
              open(POST_JSON, "w"), indent=1)
    return 0


if __name__ == "__main__":
    sys.exit(main())