"""Local static server for the live app that sends the same headers as vercel.json.

    python live/test/serve.py [port]
"""
import functools
import http.server
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RULES = json.loads((ROOT / "vercel.json").read_text(encoding="utf-8"))["headers"]


class Handler(http.server.SimpleHTTPRequestHandler):
    extensions_map = {**http.server.SimpleHTTPRequestHandler.extensions_map,
                      ".mjs": "text/javascript", ".js": "text/javascript", ".wasm": "application/wasm",
                      ".webmanifest": "application/manifest+json"}

    def end_headers(self):
        path = self.path.split("?")[0]
        for rule in RULES:
            pattern = "^" + re.sub(r"\(\.\*\)", ".*", rule["source"].replace("(vendor|models|fonts|brand)", "(?:vendor|models|fonts|brand)")) + "$"
            if re.match(pattern, path):
                for h in rule["headers"]:
                    if h["key"].lower() != "content-type":
                        self.send_header(h["key"], h["value"])
        self.send_header("Cache-Control", "no-cache")  # always serve the latest edit
        super().end_headers()


port = int(sys.argv[1]) if len(sys.argv) > 1 else 8090
http.server.ThreadingHTTPServer(("127.0.0.1", port), functools.partial(Handler, directory=str(ROOT))).serve_forever()
