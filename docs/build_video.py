#!/usr/bin/env python3
"""Build the TailHound demo video.

    python docs/build_video.py            # render slides + VO + mux -> docs/tailhound-demo.mp4

Pipeline (each step is replaceable, none of it is a manual ffmpeg invocation lost in
shell history):

  1. render each `.slide` of docs/deck.html to docs/slides/sN.png at 1920x1080
  2. synthesise one voice-over per slide (Google translate_tts, no key needed)
  3. build one 25fps segment per slide: PNG held for (vo + 0.6s), audio attached
  4. concat the segments, stream-copy the result

Numbers in the narration are the numbers the code actually prints — see the
`scan --source new` run and the holder table in the README. The first cut of this
video was recorded before the 0.2.0 fixes and quoted pre-fix scores, which is why
it was re-cut.
"""
import os
import subprocess
import sys
import time
import urllib.parse

from playwright.sync_api import sync_playwright

DOCS = os.path.dirname(os.path.abspath(__file__))
TMP = "/tmp/th_recut"
OUT = os.path.join(DOCS, "tailhound-demo.mp4")
SLIDES_DIR = os.path.join(DOCS, "slides")
CHROME = "/home/ubuntu/.cache/ms-playwright/chromium-1255/chrome-linux64/chrome"
TAIL = 0.6                      # seconds of silence after each narration
FPS = 25

# One entry per slide in deck.html, in order. Spoken numbers are written out: TTS
# reads "97%" as "ninety seven percent" inconsistently, and a wrong number in the
# narration is exactly the kind of thing this re-cut exists to remove.
SCRIPTS = [
    "This is TailHound. A long tail screener for Solana that answers one question: can you actually get out? Built for the Long Tail hackathon, by CoinGecko API and Superteam.",
    "CoinGecko covers twenty one thousand coins, and fifty one million onchain tokens. The tail is where new Solana tokens live, and where most of them are traps. Almost every screener shows you price. Almost none show you exit.",
    "TailHound pulls new and trending Solana pools from CoinGecko onchain. It asks Jupiter to route a hundred dollar sell, so price impact is measured, not advertised. Solana RPC gives mint and freeze authority, transfer fees, and every holder through getProgramAccounts, with the pool vault removed. Out comes an explainable score, and an agent decision.",
    "A real run, no mocks. Four tokens, two blocked outright: live mint authority, and no score saves them. On a live token the top ten accounts look like ninety seven percent of supply. Remove the pool vault and the real top ten hold seven point nine. That is the difference between a rug and a liquid token.",
    "The dashboard is a zero dependency server: one file, no framework, no CDN. Score, decision, liquidity, real exit impact, onchain flags, every penalty ordered by cost. Alerts go to Telegram or Discord, dry run by default.",
    "Every decision is journaled before the outcome is known, then marked to market. Thirty seven tests, green CI, one dependency. Code is on GitHub: ryurea6 slash tailhound. Honest about what it cannot measure, and it says so inside the score.",
]


def sh(cmd, **kw):
    return subprocess.run(cmd, check=True, capture_output=True, text=True, **kw)


def duration(path: str) -> float:
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                        "-of", "csv=p=0", path], capture_output=True, text=True)
    return float(r.stdout.strip() or 0)


# ------------------------------------------------------------------ 1. slides
def render_slides() -> list[str]:
    os.makedirs(SLIDES_DIR, exist_ok=True)
    out = []
    with sync_playwright() as p:
        b = p.chromium.launch(headless=True, executable_path=CHROME,
                              args=["--no-sandbox", "--disable-dev-shm-usage"])
        pg = b.new_page(viewport={"width": 1920, "height": 1080}, device_scale_factor=1)
        pg.goto("file://" + os.path.join(DOCS, "deck.html"), wait_until="load")
        pg.wait_for_timeout(600)                  # let the dashboard <img> decode
        ids = pg.eval_on_selector_all(".slide", "els => els.map(e => e.id)")
        assert len(ids) == len(SCRIPTS), f"deck has {len(ids)} slides, {len(SCRIPTS)} scripts"
        for sid in ids:
            path = os.path.join(SLIDES_DIR, f"{sid}.png")
            pg.query_selector(f"#{sid}").screenshot(path=path)
            out.append(path)
            print(f"  slide {sid}: {path}")
        b.close()
    return out


# ---------------------------------------------------------------------- 2. vo
def chunks(text: str, limit: int = 185) -> list[str]:
    words, out, cur = text.split(), [], ""
    for w in words:
        if len(cur) + len(w) + 1 > limit:
            out.append(cur.strip())
            cur = w
        else:
            cur += " " + w
    if cur.strip():
        out.append(cur.strip())
    return out


def tts(text: str, path: str) -> None:
    files = []
    for i, part in enumerate(chunks(text)):
        part_path = f"{path}.part{i}.mp3"
        url = ("https://translate.google.com/translate_tts?ie=UTF-8&q="
               + urllib.parse.quote(part) + "&tl=en&client=tw-ob&ttsspeed=1")
        for attempt in range(5):
            r = subprocess.run(["curl", "-sS", "-m", "25", "-A", "Mozilla/5.0", "-o", part_path,
                                "-w", "%{http_code}", url], capture_output=True, text=True)
            if r.stdout.strip() == "200" and os.path.getsize(part_path) > 1000:
                break
            time.sleep(1.5 + attempt)
        else:
            raise RuntimeError(f"tts failed for chunk {i} of {path}")
        files.append(part_path)
    lst = path + ".txt"
    with open(lst, "w") as fh:
        for f in files:
            fh.write(f"file '{f}'\n")
    sh(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0",
        "-i", lst, "-c", "copy", path])


# ------------------------------------------------------------------ 3. segments
def segment(png: str, vo: str, out: str) -> float:
    hold = duration(vo) + TAIL
    sh(["ffmpeg", "-y", "-v", "error",
        "-loop", "1", "-framerate", str(FPS), "-i", png,
        "-i", vo,
        "-t", f"{hold:.3f}",
        "-c:v", "libx264", "-preset", "medium", "-tune", "stillimage",
        "-pix_fmt", "yuv420p", "-r", str(FPS), "-crf", "20",
        "-c:a", "aac", "-b:a", "96k", "-ar", "24000", "-ac", "1",
        "-af", f"apad=pad_dur={TAIL}",
        out])
    return hold


def main() -> int:
    os.makedirs(TMP, exist_ok=True)
    print("1/3 rendering slides from deck.html")
    slides = render_slides()

    print("2/3 voice-over")
    vos = []
    for i, text in enumerate(SCRIPTS, 1):
        path = f"{TMP}/vo{i}.mp3"
        tts(text, path)
        d = duration(path)
        print(f"  vo{i}: {d:6.2f}s")
        vos.append(path)

    print("3/3 segments + mux")
    segs = []
    for i, (png, vo) in enumerate(zip(slides, vos), 1):
        seg = f"{TMP}/seg{i}.mp4"
        hold = segment(png, vo, seg)
        nframes = round(hold * FPS)
        print(f"  seg{i}: {hold:6.2f}s  {nframes} frames  {os.path.basename(png)}")
        segs.append(seg)

    lst = f"{TMP}/list.txt"
    with open(lst, "w") as fh:
        for s in segs:
            fh.write(f"file '{s}'\n")
    sh(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0",
        "-i", lst, "-c", "copy", "-movflags", "+faststart", OUT])

    total = duration(OUT)
    print(f"\nwrote {OUT}  ({total:.2f}s, {os.path.getsize(OUT)/1e6:.2f} MB)")
    if total > 140:
        print("WARNING: over 140s — X rejects that for most accounts", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())