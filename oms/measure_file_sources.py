"""Measure the goal of PLAN_FILE_SOURCES_2027-01-01: connect another project's output files and
keep them current.

It plays the plan's user with three made-up files (a JSON signal with a nested series, a CSV of
support and resistance levels, a CSV of fund holdings) against a real server on this machine
(uvicorn in a thread, SQLite in a temporary folder), through the command line a user would run:

1. **Connect.** `ontology_cli.py add-source` once per file, and again for any part of a file the
   first command left out (counted). Hand-written files: none are written here; if a file could
   not be connected without one, the measure says so.
2. **Keep current.** `ontology_cli.py watch --interval N` runs in the background. Each file is
   edited (a value changed, a row removed, a row added); the time until the server holds the new
   values is measured per file, up to a limit.
3. **Stale objects.** After the edits, every active object of the three sources is compared with
   the files: an object whose row is gone, or whose values differ from its row, is stale.
4. **The answer.** `search_objects` through `POST /mcp` (what an agent calls) asks for SPY's support
   level and the funds that hold SPY; the answer must be the files' current values.

With `--published` the three files are not on this machine but published, as a module's files are
in its GitHub repository: a stand-in for GitHub's contents API on this machine serves them (with
ETags, so a look that finds no change is a 304), each is connected with `add-source --github`, an
edit is a new version published there, and `watch --remote-interval N` keeps them current.

Run:
  python oms/measure_file_sources.py            # prints the measures as JSON
  python oms/measure_file_sources.py --published --interval 5
  python oms/measure_file_sources.py --interval 10 --limit 60
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Dict, List

HERE = Path(__file__).resolve().parent


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _write(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8")


SIGNAL_V1 = {"as_of": "2026-12-28", "signal": 0, "regime": "risk_on",
             "series": [{"date": "2026-12-01", "spread": 3.1}, {"date": "2026-12-08", "spread": 3.0},
                        {"date": "2026-12-15", "spread": 3.2}]}
SIGNAL_V2 = {"as_of": "2026-12-29", "signal": 1, "regime": "risk_off",
             "series": [{"date": "2026-12-01", "spread": 3.1}, {"date": "2026-12-08", "spread": 3.0},
                        {"date": "2026-12-15", "spread": 3.2}, {"date": "2026-12-22", "spread": 4.4}]}
LEVELS_V1 = ("ticker,date,kind,price,strength\nSPY,2026-01-15,support,500.10,3\nSPY,2026-01-15,resistance,560.20,2\n"
             "QQQ,2026-01-15,support,400.30,3\nAAPL,2026-01-15,support,150.40,1\n")
LEVELS_V2 = ("ticker,date,kind,price,strength\nSPY,2026-01-15,support,501.00,3\nSPY,2026-01-15,resistance,560.20,2\n"
             "AAPL,2026-01-15,support,150.40,1\n")
HOLDINGS_V1 = ("fund,quarter,ticker,shares,value_usd\nFund Alpha,2026Q3,SPY,2500,1700000\nFund Alpha,2026Q3,QQQ,1200,700000\n"
               "Fund Beta,2026Q3,SPY,900,610000\nFund Beta,2026Q3,AAPL,4000,960000\n")
HOLDINGS_V2 = ("fund,quarter,ticker,shares,value_usd\nFund Alpha,2026Q3,SPY,3000,2040000\nFund Beta,2026Q3,SPY,900,610000\n"
               "Fund Beta,2026Q3,AAPL,4000,960000\nFund Gamma,2026Q3,SPY,50,34000\n")


def main(argv: List[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--interval", type=float, default=10.0, help="watch's interval, seconds")
    parser.add_argument("--limit", type=float, default=60.0, help="seconds to wait for a change to show")
    parser.add_argument("--published", action="store_true",
                        help="serve the files from a stand-in for GitHub's contents API and connect them with --github")
    args = parser.parse_args(argv)
    published: Dict[str, str] = {}
    if args.published:
        os.environ["ONTOLOGY_GITHUB_API"] = _publisher(published)

    work = Path(tempfile.mkdtemp(prefix="measure_file_sources_"))
    os.environ["DATABASE_URL"] = f"sqlite:///{work / 'measure.db'}"
    os.environ["AUTH_MODE"] = "local"
    os.environ["APP_ENV"] = "test"
    sys.path.insert(0, str(HERE))
    import uvicorn
    from app.main import app

    port = _free_port()
    base = f"http://localhost:{port}"  # /mcp answers only allowed hosts, localhost among them
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    threading.Thread(target=server.run, daemon=True).start()
    import ontology_cli

    for _ in range(200):
        try:
            ontology_cli._call(base, "/health/live")
            break
        except RuntimeError:
            time.sleep(0.1)

    def api(path, payload=None):
        return ontology_cli._call(base, path, None, payload)

    def cli(*argv) -> Dict[str, Any]:
        """One command as a user runs it: a separate process, as the shell would start it."""
        done = subprocess.run([sys.executable, str(HERE / "ontology_cli.py"), "--base-url", base, *argv],
                              capture_output=True, text=True, timeout=120)
        commands.append(" ".join(argv[:1]))
        if done.returncode != 0:
            raise RuntimeError(f"{' '.join(argv)} failed: {done.stderr.strip()[:800]}")
        return json.loads(done.stdout)

    api("/tenancy/organizations", {"id": "measure-org", "display_name": "Measure"})
    api("/tenancy/projects", {"id": "markets", "organization_id": "measure-org", "display_name": "Markets"})
    data = work / "data"
    data.mkdir()
    files = {"rate_signal": data / "rate_signal.json", "levels": data / "levels.csv", "holdings": data / "holdings.csv"}

    def put(path: Path, text: str) -> None:
        """A new version of a file: written here, or published (a commit to the module's repository)."""
        if args.published:
            published[f"/repos/octo/modules/contents/out/{path.name}"] = text
        else:
            _write(path, text)

    put(files["rate_signal"], json.dumps(SIGNAL_V1))
    put(files["levels"], LEVELS_V1)
    put(files["holdings"], HOLDINGS_V1)

    # --- 1. connect -----------------------------------------------------------------------------
    commands: List[str] = []
    connect_started = time.time()
    results = {}
    for name, path in files.items():
        where = ["--github", f"octo/modules/out/{path.name}"] if args.published else ["--file", str(path)]
        results[name] = cli("add-source", *where, "--project", "markets", "--id", name)
    sources = {row["id"]: row for row in api("/file-sources?project_id=markets")["sources"]}
    # The nested series: connected by the first command, or it needs one of its own.
    series_connected = any(row.get("records_path") == "series" for row in sources.values())
    if not series_connected:
        cli("add-source", "--file", str(files["rate_signal"]), "--project", "markets", "--id", "rate_signal_series",
            "--records-path", "series")
        sources = {row["id"]: row for row in api("/file-sources?project_id=markets")["sources"]}
    connect_seconds = round(time.time() - connect_started, 2)

    # --- 2. keep current ------------------------------------------------------------------------
    watcher = subprocess.Popen([sys.executable, str(HERE / "ontology_cli.py"), "--base-url", base, "watch",
                                "--project", "markets", "--interval", str(args.interval),
                                "--remote-interval", str(args.interval)],
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    time.sleep(min(3.0, args.interval))  # its first look syncs nothing new

    def objects(type_id: str) -> Dict[str, Dict[str, Any]]:
        rows = api(f"/objects/{type_id}?limit=10000")
        return {row["id"]: row["properties"] for row in rows}

    def holds(check) -> float | None:
        started = time.time()
        while time.time() - started < args.limit:
            try:
                if check():
                    return round(time.time() - started, 2)
            except RuntimeError:
                pass
            time.sleep(0.5)
        return None

    series_type = next((row["object_type_id"] for row in sources.values() if row.get("records_path") == "series"), None)
    latency: Dict[str, Any] = {}
    put(files["rate_signal"], json.dumps(SIGNAL_V2))
    latency["rate_signal"] = holds(lambda: any(o.get("signal") == 1 for o in _active(api, sources["rate_signal"]).values())
                                   and (series_type is None or len(_active(api, _source_of(sources, series_type))) == 4))
    put(files["levels"], LEVELS_V2)
    latency["levels"] = holds(lambda: any(o.get("price") == 501.0 for o in _active(api, sources["levels"]).values()))
    put(files["holdings"], HOLDINGS_V2)
    latency["holdings"] = holds(lambda: any(o.get("fund") == "Fund Gamma" for o in _active(api, sources["holdings"]).values()))
    watcher.terminate()
    try:
        watcher.wait(timeout=10)
    except subprocess.TimeoutExpired:
        watcher.kill()

    # --- 3. stale objects -------------------------------------------------------------------------
    expected = {
        "levels": list(csv.DictReader(io.StringIO(LEVELS_V2))),
        "holdings": list(csv.DictReader(io.StringIO(HOLDINGS_V2))),
    }
    stale: Dict[str, int] = {}
    for name, rows in expected.items():
        active = _active(api, sources[name])
        wanted = {tuple(str(row[field]) for field in sources[name]["key_fields"]): row for row in rows}
        count = 0
        for props in active.values():
            key = tuple(str(props.get(field)) for field in sources[name]["key_fields"])
            row = wanted.get(key)
            if row is None or any(_differs(props.get(field), value) for field, value in row.items()):
                count += 1
        stale[name] = count + max(0, len(active) - len(wanted))
    signal_rows = _active(api, sources["rate_signal"])
    stale["rate_signal"] = sum(1 for props in signal_rows.values() if props.get("as_of") != SIGNAL_V2["as_of"])

    # --- 4. the answer an agent gets ----------------------------------------------------------------
    def mcp(tool: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
        reply = api("/mcp", {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": arguments}})
        return reply["result"]["structuredContent"]

    support = mcp("search_objects", {"object_type_id": sources["levels"]["object_type_id"],
                                     "filters": {"ticker": "SPY", "kind": "support"}})
    holders = mcp("search_objects", {"object_type_id": sources["holdings"]["object_type_id"], "filters": {"ticker": "SPY"}})
    answer_current = ([row["properties"]["price"] for row in support.get("rows", [])] == [501.0]
                      and sorted(row["properties"]["fund"] for row in holders.get("rows", []))
                      == ["Fund Alpha", "Fund Beta", "Fund Gamma"])

    measures = {
        "files": 3,
        "connected_from": "a stand-in for GitHub's contents API" if args.published else "files on this machine",
        "commands_to_connect": len(commands),
        "hand_written_files": 0,
        "connect_seconds": connect_seconds,
        "watch_interval_seconds": args.interval,
        "files_current_without_a_command": sum(1 for value in latency.values() if value is not None),
        "seconds_until_current": latency,
        "stale_objects_after_edits": stale,
        "stale_objects_total": sum(stale.values()),
        "agent_answer_current": answer_current,
        "nested_series_connected_by_first_command": series_connected,
    }
    print(json.dumps(measures, indent=2, sort_keys=True))
    server.should_exit = True
    return 0


def _publisher(published: Dict[str, str]) -> str:
    """A stand-in for GitHub's contents API on this machine: the raw file at
    /repos/OWNER/REPO/contents/PATH, with an ETag, and 304 when the caller has it already."""
    import hashlib
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            body = published.get(self.path.split("?", 1)[0])
            if body is None:
                self.send_response(404)
                self.end_headers()
                return
            tag = '"' + hashlib.sha256(body.encode("utf-8")).hexdigest()[:16] + '"'
            if self.headers.get("If-None-Match") == tag:
                self.send_response(304)
                self.end_headers()
                return
            data = body.encode("utf-8")
            self.send_response(200)
            self.send_header("ETag", tag)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return f"http://localhost:{server.server_address[1]}"


def _source_of(sources: Dict[str, Dict[str, Any]], type_id: str) -> Dict[str, Any]:
    return next(row for row in sources.values() if row["object_type_id"] == type_id)


def _active(api, source: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """The source's current objects: `GET /objects` lists retired ones too, so each is read through
    the tool an agent uses, which does not."""
    reply = api("/mcp", {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                         "params": {"name": "search_objects", "arguments": {"object_type_id": source["object_type_id"],
                                                                             "limit": 50}}})
    rows = reply["result"]["structuredContent"].get("rows", [])
    return {row["id"]: row["properties"] for row in rows if row["id"].startswith(source["id_prefix"])}


def _differs(value: Any, text: str) -> bool:
    if value is None:
        return text not in ("", None)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            return float(text) != float(value)
        except ValueError:
            return True
    return str(value) != text


if __name__ == "__main__":
    raise SystemExit(main())
