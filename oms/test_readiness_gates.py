"""A compose `service_healthy` gate on the API's readiness must fail on a 503.

`/health/ready` answered 200 with `status: NOT_READY` in its body, so every
compose healthcheck that asked it -- they only look at whether the request
succeeded -- passed on a database that had not been migrated, and every
`depends_on: condition: service_healthy` behind them started anyway. Readiness
now answers 503 when not ready (`test_readiness_cost.py` holds the endpoint to
that). This holds the other half: each healthcheck command, run as written
against a server answering 503, exits non-zero, and against 200 exits zero.
"""
from __future__ import annotations

import json
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
API_READY = "http://127.0.0.1:8000/health/ready"


class ComposeLoader(yaml.SafeLoader):
    """Compose's own tags (`!override`, `!reset`) only change how files merge; read through them."""


def _untagged(loader, _suffix, node):
    if isinstance(node, yaml.MappingNode):
        return loader.construct_mapping(node, deep=True)
    if isinstance(node, yaml.SequenceNode):
        return loader.construct_sequence(node, deep=True)
    return loader.construct_scalar(node)


ComposeLoader.add_multi_constructor("!", _untagged)


class Readiness(BaseHTTPRequestHandler):
    status = 503

    def do_GET(self):
        body = json.dumps({"status": "READY" if self.status == 200 else "NOT_READY"}).encode()
        self.send_response(self.status if self.path == "/health/ready" else 404)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        return


checks = []
for compose in sorted(ROOT.glob("docker-compose*.yml")):
    services = (yaml.load(compose.read_text(encoding="utf-8"), Loader=ComposeLoader) or {}).get("services") or {}
    for name, service in services.items():
        test = ((service or {}).get("healthcheck") or {}).get("test") or []
        if isinstance(test, list) and any(API_READY in str(part) for part in test):
            checks.append((compose.name, name, test))
assert checks, "no compose healthcheck asks the API's /health/ready; this test measures nothing"

server = ThreadingHTTPServer(("127.0.0.1", 0), Readiness)
threading.Thread(target=server.serve_forever, daemon=True).start()
stub = f"http://127.0.0.1:{server.server_address[1]}/health/ready"
passed = 0
try:
    for compose, name, test in checks:
        assert test[:1] == ["CMD"] and test[2:3] == ["-c"] and "python" in test[1], \
            f"{compose} {name}: healthcheck is not the python one-liner this test runs: {test}"
        script = test[3].replace(API_READY, stub)
        for status in (200, 503):
            Readiness.status = status
            code = subprocess.run([sys.executable, "-c", script], capture_output=True, timeout=20).returncode
            healthy = code == 0
            assert healthy == (status == 200), \
                f"{compose} {name}: healthcheck exited {code} when readiness answered {status}"
            passed += 1
finally:
    server.shutdown()

print(f"Readiness gates verified: {len(checks)} compose healthchecks, {passed} assertions passed "
      "(each fails on 503 and passes on 200).")
