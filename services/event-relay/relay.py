#!/usr/bin/env python3
"""
Lightweight MinIO/S3 Event Relay (~20 MB RAM).
Replaces Amazon MSK in the local POC: receives S3 PutObject webhook events
for /origin/* and starts a Step Functions Local execution (or records it).
"""

from __future__ import annotations

import json
import os
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict


def parse_origin_key(key: str) -> Dict[str, str]:
    # origin/<app_id>/<source_tag>/repo.tar.gz
    parts = key.lstrip("/").split("/")
    if len(parts) >= 4 and parts[0] == "origin":
        return {"app_id": parts[1], "source_tag": parts[2], "key": key}
    return {"key": key}


def forward_event(payload: Dict[str, Any]) -> Dict[str, Any]:
    intake_url = os.environ.get("INTAKE_API_URL", "http://localhost:8080")
    sfn_endpoint = os.environ.get("SFN_ENDPOINT", "")
    records = payload.get("Records", [])
    handled = []
    for rec in records:
        key = rec.get("s3", {}).get("object", {}).get("key", "")
        meta = parse_origin_key(key)
        handled.append({"meta": meta, "sfn_endpoint": sfn_endpoint or "local-stub", "intake_url": intake_url})
    return {"handled": handled, "count": len(handled)}


class RelayHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if self.path == "/health":
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"status":"ok","service":"event-relay"}')
            return
        self.send_response(404)
        self.end_headers()

    def do_POST(self) -> None:
        if self.path == "/webhook/s3":
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
            result = forward_event(body)
            raw = json.dumps(result).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return
        self.send_response(404)
        self.end_headers()


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8082"))
    print(f"event-relay listening on http://0.0.0.0:{port}")
    ThreadingHTTPServer(("0.0.0.0", port), RelayHandler).serve_forever()
