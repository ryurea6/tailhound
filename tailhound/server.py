"""Zero-dependency dashboard server (stdlib http.server).

GET /               -> single-file dashboard
GET /api/candidates -> cached hunt() result (refresh seconds configurable)
GET /api/health     -> service probe
POST /api/refresh   -> force a re-scan (rate-limited; optional token)
"""
from __future__ import annotations

import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .hunts import hunt

STATE: dict = {"rows": [], "updated": 0, "error": None, "running": False,
               "started": 0, "duration": None, "scans": 0}
LOCK = threading.Lock()
REFRESH = 180
HOLDER_BUDGET = 6                 # getProgramAccounts calls per scan (free-RPC quota)
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MIN_TRIGGER_GAP = 15.0          # a stale GET must not become a free scan cannon
_last_trigger = 0.0


def _scan(pages: int = 1, limit: int = 12, source: str = "trending",
          min_liquidity: float = 15000.0) -> None:
    with LOCK:
        if STATE["running"]:
            return
        STATE["running"] = True
        STATE["started"] = time.time()
    t0 = time.time()
    try:
        rows = hunt(pages=pages, limit=limit, source=source,
                    min_liquidity=min_liquidity, holder_budget=HOLDER_BUDGET,
                    verbose=False)
        with LOCK:
            STATE["rows"], STATE["updated"], STATE["error"] = rows, time.time(), None
            STATE["scans"] += 1
    except Exception as e:                                     # noqa: BLE001
        with LOCK:
            STATE["error"] = str(e)
    finally:
        with LOCK:
            STATE["running"] = False
            STATE["duration"] = round(time.time() - t0, 2)


def _maybe_scan(pages: int, limit: int, source: str, min_liquidity: float) -> bool:
    """Start a background scan if the cache is stale. Returns True if started."""
    global _last_trigger
    now = time.time()
    with LOCK:
        stale = now - STATE["updated"] > REFRESH
        start = stale and not STATE["running"] and now - _last_trigger > MIN_TRIGGER_GAP
        if start:
            _last_trigger = now
    if start:
        threading.Thread(target=_scan, args=(pages, limit, source, min_liquidity),
                         daemon=True).start()
    return start


def _loop(pages: int, limit: int, source: str, min_liquidity: float) -> None:
    while True:
        _scan(pages, limit, source, min_liquidity)
        time.sleep(REFRESH)


class Handler(BaseHTTPRequestHandler):
    server_version = "tailhound/0.2"

    def _json(self, obj, code: int = 200) -> None:
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _authorised(self) -> bool:
        token = os.getenv("DASHBOARD_TOKEN")
        if not token:
            return True
        hdr = self.headers.get("Authorization", "")
        return hdr == f"Bearer {token}"

    def do_GET(self) -> None:                                  # noqa: N802
        if self.path.startswith("/api/candidates"):
            with LOCK:
                rows, updated, err, running = (STATE["rows"], STATE["updated"],
                                               STATE["error"], STATE["running"])
                duration, scans = STATE["duration"], STATE["scans"]
            started = _maybe_scan(1, 12, "trending", 15000.0)
            self._json({"updated": updated, "running": running or started,
                        "error": err, "count": len(rows), "candidates": rows,
                        "scan_seconds": duration, "scans": scans})
        elif self.path.startswith("/api/health"):
            with LOCK:
                self._json({"ok": True, "updated": STATE["updated"],
                            "count": len(STATE["rows"]), "error": STATE["error"],
                            "running": STATE["running"], "scan_seconds": STATE["duration"]})
        elif self.path in ("/", "/index.html", "/dashboard"):
            path = os.path.join(ROOT, "dashboard", "index.html")
            try:
                with open(path, "rb") as fh:
                    body = fh.read()
                code = 200
            except OSError:
                body, code = b"dashboard not found", 500
            self.send_response(code)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
        else:
            self._json({"error": "not found"}, 404)

    def do_POST(self) -> None:                                 # noqa: N802
        if not self.path.startswith("/api/refresh"):
            self._json({"error": "not found"}, 404)
            return
        if not self._authorised():
            self._json({"error": "unauthorised"}, 401)
            return
        global _last_trigger
        with LOCK:
            busy = STATE["running"]
            too_soon = time.time() - _last_trigger < MIN_TRIGGER_GAP
            if not busy and not too_soon:
                _last_trigger = time.time()
        if busy or too_soon:
            if busy:
                self._json({"ok": False, "started": False, "reason": "scan already running"})
            else:
                self._json({"ok": False, "started": False, "reason": "rate limited",
                            "retry_after_s": round(MIN_TRIGGER_GAP - (time.time() - _last_trigger), 1)}, 429)
            return
        threading.Thread(target=_scan, daemon=True).start()
        self._json({"ok": True, "started": True})

    def log_message(self, *a) -> None:                         # keep the console clean
        pass


def serve(port: int = 8787, refresh: int = 180, pages: int = 1, limit: int = 12,
          source: str = "trending", min_liquidity: float = 15000.0,
          host: str = "0.0.0.0", holder_budget: int = 6) -> None:
    global REFRESH, HOLDER_BUDGET
    REFRESH = refresh
    HOLDER_BUDGET = holder_budget
    threading.Thread(target=_loop, args=(pages, limit, source, min_liquidity),
                     daemon=True).start()
    print(f"TailHound dashboard on http://{host}:{port}  (refresh {refresh}s, "
          f"holder budget {holder_budget}/scan)", flush=True)
    ThreadingHTTPServer((host, port), Handler).serve_forever()