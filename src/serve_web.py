"""Local static server with no-store headers for sinadef-vigilancia dashboard."""
from __future__ import annotations

import argparse
import http.server
import socketserver
from pathlib import Path

WEB_DIR = Path(__file__).resolve().parents[1] / "web"


class NoCacheHandler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(WEB_DIR), **kwargs)

    def end_headers(self):
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
        super().end_headers()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8081)
    args = ap.parse_args()
    with socketserver.TCPServer((args.host, args.port), NoCacheHandler) as httpd:
        print(f"Serving {WEB_DIR} at http://{args.host}:{args.port}/")
        httpd.serve_forever()


if __name__ == "__main__":
    main()
