"""
Freefall <-> Opensky Local Bridge (127.0.0.1:8767)
--------------------------------------------------
Exposes a simple local JSON API so a Windows UI (such as opensky-ui or a custom
voice trigger) can dispatch tasks through Freefall's safety gate & Windows client.

Endpoints:
  GET  /api/health   -> check bridge & Freefall binary paths
  POST /api/task     -> {"text": "...", "mode": "dry-run|background|drive|guide", "private": ""}
  POST /api/stop     -> terminate the active Freefall Windows client task
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HOST = "127.0.0.1"
PORT = int(os.environ.get("FREEFALL_BRIDGE_PORT", "8767"))

_active_proc: subprocess.Popen | None = None


def find_freefall_client() -> Path:
    pf = Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
    default = pf / "Freefall" / "bin" / "freefall-windows.exe"
    if default.exists():
        return default
    found = shutil.which("freefall-windows.exe")
    return Path(found) if found else default


def stop_active() -> bool:
    global _active_proc
    if _active_proc is None or _active_proc.poll() is not None:
        return False
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(_active_proc.pid)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            check=False,
        )
    else:
        _active_proc.terminate()
    _active_proc = None
    return True


class BridgeHandler(BaseHTTPRequestHandler):
    def _send(self, code: int, payload: dict) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        if self.path == "/api/health":
            client = find_freefall_client()
            self._send(200, {"ok": True, "client_path": str(client), "client_exists": client.exists()})
            return
        self._send(404, {"ok": False, "error": "Not found"})

    def do_POST(self) -> None:
        global _active_proc
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length) if length > 0 else b"{}"
        try:
            data = json.loads(raw.decode("utf-8"))
        except Exception:
            self._send(400, {"ok": False, "error": "Invalid JSON"})
            return

        if self.path == "/api/stop":
            stopped = stop_active()
            self._send(200, {"ok": True, "stopped": stopped})
            return

        if self.path == "/api/task":
            text = str(data.get("text", "")).strip()
            mode = str(data.get("mode", "dry-run")).strip()
            private_app = str(data.get("private", "")).strip()
            if not text:
                self._send(400, {"ok": False, "error": "Missing 'text'"})
                return
            if mode not in ("dry-run", "background", "drive", "guide"):
                self._send(400, {"ok": False, "error": f"Invalid mode: {mode}"})
                return

            client = find_freefall_client()
            if not client.exists():
                self._send(500, {"ok": False, "error": f"Freefall client not found: {client}"})
                return

            stop_active()
            cmd = [str(client), "--mode", mode]
            if private_app:
                cmd.extend(["--private", private_app])
            cmd.extend(["--text", text])

            _active_proc = subprocess.Popen(
                cmd,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            self._send(200, {"ok": True, "pid": _active_proc.pid, "mode": mode})
            return

        self._send(404, {"ok": False, "error": "Not found"})


def main() -> None:
    server = ThreadingHTTPServer((HOST, PORT), BridgeHandler)
    print(f"Freefall Bridge listening on http://{HOST}:{PORT}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        stop_active()
        server.server_close()


if __name__ == "__main__":
    main()
