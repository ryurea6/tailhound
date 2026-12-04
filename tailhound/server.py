"""Zero-dependency dashboard server (stdlib http.server).

GET /               -> single-file dashboard
GET /api/candidates -> cached hunt() result (refresh seconds configurable)
GET /api/health     -> service probe
POST /api/refresh   -> force a re-scan
"""
from __future__ import annotations

import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .hunts import hunt

STATE: dict = {"rows": [], "updated": 0, "error": None, "running": False}
LOCK = threading.Lock()
REFRESH = 180
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _scan(pages: int = 1, limit: int = 12, source: str = "trending",
          min_liquidity: float = 15000.0) -> None:
    with LOCK:
        if STATE["running"]:
            return
        STATE["running"] = True
    try:
        rows = hunt(pages=pages, limit=limit, source=source,
                    min_liquidity=min_liquidity, verbose=False)
        with LOCK:
            STATE["rows"], STATE["updated"], STATE["error"] = rows, time.time(), None
    except Exception as e:                                     # noqa: BLE001
        with LOCK:
            STATE["error"] = str(e)
    finally:
        with LOCK:
            STATE["running"] = False


def _loop(pages: int, limit: int, source: str, min_liquidity: float) -> None:
    while True:
        _scan(pages, limit, source, min_liquidity)
        time.sleep(REFRESH)


class Handler(BaseHTTPRequestHandler):
    server_version = "tailhound/0.1"

    def _json(self, obj, code: int = 200) -> None:
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:                                  # noqa: N802
        if self.path.startswith("/api/candidates"):
            with LOCK:
                fresh = time.time() - STATE["updated"] > REFRESH and not STATE["running"]
                rows, updated, err, running = STATE["rows"], STATE["updated"], STATE["error"], STATE["running"]
            if fresh and not running:
                threading.Thread(target=_scan, daemon=True).start()
            self._json({"updated": updated, "running": running, "error": err,
                        "count": len(rows), "candidates": rows})
        elif self.path.startswith("/api/health"):
            self._json({"ok": True, "updated": STATE["updated"],
                        "count": len(STATE["rows"]), "error": STATE["error"]})
        elif self.path in ("/", "/index.html", "/dashboard"):
            path = os.path.join(ROOT, "dashboard", "index.html")
            try:
                with open(path, "rb") as fh:
                    body = fh.read()
            except OSError:
                body = b"dashboard not found"
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self._json({"error": "not found"}, 404)

    def do_POST(self) -> None:                                 # noqa: N802
        if self.path.startswith("/api/refresh"):
            threading.Thread(target=_scan, daemon=True).start()
            self._json({"ok": True, "started": True})
        else:
            self._json({"error": "not found"}, 404)

    def log_message(self, *a) -> None:                         # keep the console clean
        pass


def serve(port: int = 8787, refresh: int = 180, pages: int = 1, limit: int = 12,
          source: str = "trending", min_liquidity: float = 15000.0) -> None:
    global REFRESH
    REFRESH = refresh
    threading.Thread(target=_loop, args=(pages, limit, source, min_liquidity), daemon=True).start()
    print(f"TailHound dashboard on http://0.0.0.0:{port}  (refresh {refresh}s)")
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()
