#!/usr/bin/env python3
"""Build the TailHound demo video: TTS per slide (Google translate_tts) + ffmpeg slideshow."""
import os
import subprocess
import time
import urllib.parse

ROOT = "/home/ubuntu/projects/tailhound/docs"
TMP = "/tmp/th_vo"
os.makedirs(TMP, exist_ok=True)

SCRIPTS = [
    "This is TailHound. A long tail screener for Solana that answers one question: can you actually get out? Built for the Long Tail hackathon, by CoinGecko API and Superteam.",
    "CoinGecko covers twenty one thousand coins, and fifty one million onchain tokens. The tail is where new Solana tokens live, and where most of them are traps. Almost every screener shows you price. Almost none show you exit.",
    "TailHound pulls new and trending Solana pools from CoinGecko onchain API. Then it asks Jupiter to route a hundred dollar sell, so price impact is measured, not advertised. Solana RPC gives mint authority, freeze authority, transfer fees and holder concentration. Out comes an explainable score, and an agent decision.",
    "Here is a real run, no mocks. Seven tokens. SPCX gets blocked outright: live authority, and no score can save it. QI scores ninety two, so the agent opens a paper position. Every line carries its reasons.",
    "The dashboard is a zero dependency server. Score, band, decision, liquidity, real exit impact, and the onchain flags. Alerts go to Telegram or Discord, dry run by default.",
    "Every decision is journaled before the outcome is known, then marked to market. Seven tests, green CI, one dependency. The code is on GitHub: ryurea6 slash tailhound. It is honest about what it cannot measure, and says so inside the score.",
]


def chunks(text, limit=185):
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


def tts(text, path):
    parts = chunks(text)
    files = []
    for i, part in enumerate(parts):
        p = f"{path}.part{i}.mp3"
        q = urllib.parse.quote(part)
        url = ("https://translate.google.com/translate_tts?ie=UTF-8&q=" + q +
               "&tl=en&client=tw-ob&ttsspeed=1")
        for attempt in range(4):
            r = subprocess.run(["curl", "-sS", "-m", "25", "-A", "Mozilla/5.0", "-o", p,
                                "-w", "%{http_code}", url], capture_output=True, text=True)
            if r.stdout.strip() == "200" and os.path.getsize(p) > 1000:
                break
            time.sleep(1.5)
        files.append(p)
    lst = path + ".txt"
    with open(lst, "w") as fh:
        for f in files:
            fh.write(f"file '{f}'\n")
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0",
                    "-i", lst, "-c", "copy", path], check=True)


def dur(path):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                        "-of", "csv=p=0", path], capture_output=True, text=True)
    return float(r.stdout.strip() or 0)


total = 0.0
for i, text in enumerate(SCRIPTS, 1):
    out = f"{TMP}/vo{i}.mp3"
    tts(text, out)
    d = dur(out)
    total += d
    print(f"slide {i}: {d:.2f}s  {out}")
print(f"total narasi: {total:.1f}s")