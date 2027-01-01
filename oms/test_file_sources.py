"""File sources: another project's file connected in one command and kept current
(PLAN_FILE_SOURCES_2027-01-01, round 1).

The three files of the plan's measure, made up here: a JSON signal with a nested series, a CSV of
support and resistance levels, and a CSV of fund holdings. Through the app (the CLI's `_call` goes
to a TestClient), each is connected with one `add-source`; then:

- types are made from the columns, with each column's type read from the values; keys are found
  (a three-column key for levels, never the number column that happens to be unique);
- an edited file updates objects in place, a removed row retires its object, a restored row
  reactivates it, the same content writes nothing, and no stale object is left;
- agents, Logic and MCP tools do not see retired objects; get_object says an object is retired;
- a file with a duplicate key, or a value the type refuses, changes nothing and says which rows;
- a type that existed before is not changed; its undeclared columns are named as ignored;
- `watch --once` syncs what changed; a missing file is reported; a platform that does not
  answer is said once, and what changed meanwhile is loaded when it answers;
- a reader may list but not sync; another project's caller gets 404.

Run:
  python oms/test_file_sources.py
"""
import io
import json
import os
import sys
import tempfile
import time
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'file_sources.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from fastapi.testclient import TestClient  # noqa: E402

import ontology_cli  # noqa: E402
from app import models  # noqa: E402
from app.database import SessionLocal  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app, base_url="http://localhost")
passed = 0


def check(condition, label, payload=None):
    global passed
    assert condition, f"{label}: {json.dumps(payload, default=str)[:2500] if payload is not None else ''}"
    passed += 1


def ok(response, label, expect=200):
    global passed
    assert response.status_code == expect, f"{label}: expected {expect}, got {response.status_code} -> {response.text[:1500]}"
    passed += 1
    return response.json() if response.content else {}


def through_app(base_url, path, token=None, payload=None):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    response = client.post(path, json=payload, headers=headers) if payload is not None else client.get(path, headers=headers)
    if response.status_code >= 400:
        raise RuntimeError(f"Ontology API returned {response.status_code}: {response.text[:1500]}")
    return response.json()


def cli(*argv):
    with patch("ontology_cli._call", side_effect=through_app):
        return ontology_cli.execute(ontology_cli.build_parser().parse_args(list(argv)))


def objects(type_id, active=True):
    with SessionLocal() as db:
        rows = db.query(models.ObjectInstance).filter(models.ObjectInstance.object_type_id == type_id).all()
        return {row.id: dict(row.properties) for row in rows if row.is_active == active}


DATA = Path(tmpdir.name) / "data"
DATA.mkdir()
SIGNALS = DATA / "rate_signal.json"
LEVELS = DATA / "levels.csv"
HOLDINGS = DATA / "holdings.csv"


def write(path, text):
    path.write_text(text, encoding="utf-8")
    # Two writes within one clock tick would look the same to `watch`; a new mtime each time.
    stamp = time.time() + write.counter
    write.counter += 1
    os.utime(path, (stamp, stamp))


write.counter = 1

write(SIGNALS, json.dumps({"as_of": "2026-12-28", "signal": 0, "regime": "risk_on",
                           "series": [{"date": "2026-12-01", "spread": 3.1}, {"date": "2026-12-08", "spread": 3.0},
                                      {"date": "2026-12-15", "spread": 3.2}]}))
write(LEVELS, "ticker,date,kind,price,strength\n"
              "SPY,2026-01-15,support,500.10,3\n"
              "SPY,2026-01-15,resistance,560.20,2\n"
              "QQQ,2026-01-15,support,400.30,3\n"
              "AAPL,2026-01-15,support,150.40,1\n")
write(HOLDINGS, "fund,quarter,ticker,shares,value_usd\n"
                "Fund Alpha,2026Q3,SPY,2500,1700000\n"
                "Fund Alpha,2026Q3,QQQ,1200,700000\n"
                "Fund Beta,2026Q3,SPY,900,610000\n"
                "Fund Beta,2026Q3,AAPL,4000,960000\n")

ok(client.post("/tenancy/organizations", json={"id": "fs-org", "display_name": "File sources"}), "organization", 201)
for project in ("markets", "elsewhere"):
    ok(client.post("/tenancy/projects", json={"id": project, "organization_id": "fs-org", "display_name": project}),
       f"project {project}", 201)

# --- the parser, alone -------------------------------------------------------------------------
from app import file_sources  # noqa: E402

rows, notes = file_sources.parse_content("a,b,c,d,e,f\n007,1,1.5,true,,1e400\n", "csv")
check(rows == [{"a": "007", "b": 1, "c": 1.5, "d": True, "e": None, "f": "1e400"}],
      "CSV cells: leading zero stays text, integer, decimal, boolean, empty is null, overflow stays text", rows)
for bad, fmt, says in (("", "csv", "empty"), ("a,a\n1,2\n", "csv", "named twice"), ("a\n1,2\n", "csv", "2 cells"),
                       ("[1,2]", "json", "JSON objects"), ("{", "json", "not JSON"), ("[]\n", "jsonl", "not a JSON object"),
                       ('{"__x": 1}', "json", "may not start")):
    try:
        file_sources.parse_content(bad, fmt)
        check(False, f"{bad!r} is refused")
    except file_sources.SourceError as exc:
        check(says in str(exc), f"{bad!r} is refused saying {says!r}", str(exc))
props = file_sources.infer_properties([{"n": 1, "m": 1, "s": "x", "j": 1}, {"n": 2, "m": 1.5, "s": None, "j": "y"}])
check(props == {"n": {"type": "integer"}, "m": {"type": "number"}, "s": {"type": "string"}, "j": {"type": "json"}},
      "column types from values", props)

# --- 1. connect three files, one command each ----------------------------------------------------
signal = cli("add-source", "--file", str(SIGNALS), "--project", "markets", "--id", "rate_signal")
check(signal["sync"]["status"] == "SYNCED" and signal["sync"]["created"] == 1 and signal["source"]["key_fields"] == []
      and "series" in signal["sync"]["notes"][0], "the signal: one record; its series named as kept in its own source", signal)
series = signal["sync"]["children"][0]
check(len(signal["sync"]["children"]) == 1 and series["id"] == "rate_signal_series" and series["records_path"] == "series"
      and series["status"] == "SYNCED" and series["created"] == 3,
      "the same command connects the series as a child source", signal["sync"]["children"])
series_source = ok(client.get("/file-sources/rate_signal_series"), "the child source")
check(series_source["key_fields"] == ["date"] and series_source["parent_id"] == "rate_signal"
      and series_source["location"] == signal["source"]["location"], "the child: keyed by date, the parent's file", series_source)
levels = cli("add-source", "--file", str(LEVELS), "--project", "markets", "--id", "levels")
check(levels["source"]["key_fields"] == ["ticker", "date", "kind"] and levels["sync"]["created"] == 4,
      "levels: the key is ticker, date and kind, found in the file", levels["source"])
holdings = cli("add-source", "--file", str(HOLDINGS), "--project", "markets", "--id", "holdings")
check(holdings["source"]["key_fields"] == ["fund", "quarter", "ticker"] and holdings["sync"]["created"] == 4,
      "holdings: never the shares column that happens to be unique", holdings["source"])
types = {row["id"]: row for row in ok(client.get("/object-types", params={"project_id": "markets"}), "types")}
check(types["levels"]["properties"] == {"ticker": {"type": "string"}, "date": {"type": "string"}, "kind": {"type": "string"},
                                        "price": {"type": "number"}, "strength": {"type": "integer"}},
      "the levels type, made from the columns", types["levels"])
spy_support = "levels:SPY|2026-01-15|support"
check(objects("levels")[spy_support]["price"] == 500.10, "an object id is the prefix and the key", objects("levels"))

# --- 2. an edit, a removal, the same content, a restore -----------------------------------------
write(LEVELS, "ticker,date,kind,price,strength\n"
              "SPY,2026-01-15,support,501.00,3\n"
              "SPY,2026-01-15,resistance,560.20,2\n"
              "AAPL,2026-01-15,support,150.40,1\n")
synced = cli("sync-source", "--id", "levels")["sync"]
check({k: synced[k] for k in ("updated", "unchanged", "retired", "created")} == {"updated": 1, "unchanged": 2, "retired": 1, "created": 0},
      "one row changed, one gone", synced)
active = objects("levels")
check(active[spy_support]["price"] == 501.0 and len(active) == 3 and "levels:QQQ|2026-01-15|support" in objects("levels", active=False),
      "the changed price in place, no second SPY support; the QQQ row retired, not deleted", active)
again = cli("sync-source", "--id", "levels")["sync"]
check(again["status"] == "UNCHANGED", "the same content writes nothing", again)
write(LEVELS, "ticker,date,kind,price,strength\n"
              "SPY,2026-01-15,support,501.00,3\n"
              "SPY,2026-01-15,resistance,560.20,2\n"
              "QQQ,2026-01-15,support,611.00,3\n"
              "AAPL,2026-01-15,support,150.40,1\n")
back = cli("sync-source", "--id", "levels")["sync"]
check(back["reactivated"] == 1 and objects("levels")["levels:QQQ|2026-01-15|support"]["price"] == 611.0,
      "a row that comes back reactivates its object, with its new value", back)

# --- 3. what agents and tools see --------------------------------------------------------------
write(HOLDINGS, "fund,quarter,ticker,shares,value_usd\n"
                "Fund Alpha,2026Q3,SPY,3000,2040000\n"
                "Fund Beta,2026Q3,SPY,900,610000\n"
                "Fund Beta,2026Q3,AAPL,4000,960000\n")
cli("sync-source", "--id", "holdings")
counter = {"id": 0}


def mcp(name, arguments):
    counter["id"] += 1
    reply = ok(client.post("/mcp", json={"jsonrpc": "2.0", "id": counter["id"], "method": "tools/call",
                                         "params": {"name": name, "arguments": arguments}}), f"tools/call {name}")
    return reply["result"]["isError"], reply["result"]["structuredContent"]


error, found = mcp("search_objects", {"object_type_id": "holdings", "filters": {"ticker": "SPY"}})
check(not error and sorted((r["properties"]["fund"], r["properties"]["shares"]) for r in found["rows"])
      == [("Fund Alpha", 3000), ("Fund Beta", 900)], "search_objects answers the current shares only", found)
error, found = mcp("search_objects", {"object_type_id": "holdings"})
check(found["count"] == 3, "the retired QQQ holding is not counted", found)
error, agg = mcp("aggregate", {"object_type_id": "holdings", "op": "sum", "field": "shares"})
check(not error and agg.get("value") == 7900 and agg["count"] == 3, "aggregate sums current rows only", agg)
error, gone = mcp("get_object", {"object_id": "holdings:Fund%20Alpha|2026Q3|QQQ"})
error2, gone2 = mcp("get_object", {"object_id": "holdings:Fund Alpha|2026Q3|QQQ"})
retired = gone if not error else gone2
check(retired.get("retired") is True and retired.get("retired_at"), "get_object says an object is retired", [gone, gone2])
from app import runtime  # noqa: E402

with SessionLocal() as db:
    pack = runtime.build_context_pack(db, allowed_object_types=["holdings"], limit=10, project_id="markets")
shown = sorted(item["id"] for item in pack["packs"][0]["objects"])
check(len(shown) == 3 and not any("QQQ" in object_id for object_id in shown),
      "an agent's context shows current objects only, not the retired holding", shown)
with SessionLocal() as db:
    small = runtime.build_context_pack(db, allowed_object_types=["holdings"], limit=2, project_id="markets")
check(len(small["packs"][0]["objects"]) == 2 and small["packs"][0]["count"] == 3 and pack["packs"][0]["count"] == 3,
      "a pack that shows two of three current objects says there are three", small["packs"][0])

# --- 4. all or nothing ---------------------------------------------------------------------------
write(LEVELS, "ticker,date,kind,price,strength\n"
              "SPY,2026-01-15,support,1.00,3\n"
              "SPY,2026-01-15,support,2.00,3\n")
try:
    cli("sync-source", "--id", "levels")
    check(False, "a duplicate key is refused")
except RuntimeError as exc:
    check("422" in str(exc) and "same key as row 1" in str(exc), "a duplicate key is refused, naming the rows", str(exc))
check(objects("levels")[spy_support]["price"] == 501.0 and len(objects("levels")) == 4, "and nothing changed", objects("levels"))
write(HOLDINGS, "fund,quarter,ticker,shares,value_usd\n"
                "Fund Alpha,2026Q3,SPY,3000,2040000\n"
                "Fund Beta,2026Q3,SPY,-,610000\n"
                "Fund Beta,2026Q3,AAPL,4000,960000\n")
source = ok(client.get("/file-sources/levels"), "source")
check(source["last_status"] == "FAILED" and source["last_error"]["rows"][0]["row"] == 2, "the source records the failure", source)
write(LEVELS, "ticker,date,kind,price,strength\n"
              "SPY,2026-01-15,support,501.00,strong\n"
              "SPY,2026-01-15,resistance,560.20,2\n"
              "QQQ,2026-01-15,support,611.00,3\n"
              "AAPL,2026-01-15,support,150.40,1\n")
widened = cli("sync-source", "--id", "levels")["sync"]
types = {row["id"]: row for row in ok(client.get("/object-types", params={"project_id": "markets"}), "types")}
check(widened["columns_widened"] == ["strength"] and types["levels"]["properties"]["strength"] == {"type": "json"}
      and objects("levels")[spy_support]["strength"] == "strong",
      "a column of a type the source made, whose values changed kind, widens instead of failing", widened)

# --- 5. a type that existed before -----------------------------------------------------------------
ok(client.post("/object-types", json={"id": "fund", "display_name": "Fund", "project_id": "markets",
                                      "properties": {"name": {"type": "string"}, "manager": {"type": "string"}}}), "fund type")
FUNDS = DATA / "funds.csv"
write(FUNDS, "name,manager,aum_usd\nFund Alpha,A. Smith,5000000\nFund Beta,B. Jones,2000000\n")
funds = cli("add-source", "--file", str(FUNDS), "--project", "markets", "--id", "funds", "--type", "fund", "--key", "name")
check(funds["source"]["owns_type"] is False and funds["sync"]["columns_ignored"] == ["aum_usd"] and funds["sync"]["created"] == 2,
      "an existing type is used as it is; an undeclared column is named as ignored", funds)
types = {row["id"]: row for row in ok(client.get("/object-types", params={"project_id": "markets"}), "types")}
check("aum_usd" not in types["fund"]["properties"], "and the type is not changed", types["fund"])
write(FUNDS, "name,manager,aum_usd,extra\nFund Alpha,A. Smith,5000000,1\n")
funds = cli("sync-source", "--id", "funds")["sync"]
check(funds["retired"] == 1 and funds["columns_ignored"] == ["aum_usd", "extra"], "a new column on a foreign type is ignored", funds)
write(HOLDINGS, "fund,quarter,ticker,shares,value_usd,note\nFund Alpha,2026Q3,SPY,3000,2040000,top\n")
grown = cli("sync-source", "--id", "holdings")["sync"]
types = {row["id"]: row for row in ok(client.get("/object-types", params={"project_id": "markets"}), "types")}
check(grown["columns_added"] == ["note"] and types["holdings"]["properties"]["note"] == {"type": "string"},
      "a type the source made gains a new column", grown)

# --- 6. watch ---------------------------------------------------------------------------------------
buffer = io.StringIO()
with redirect_stdout(buffer):
    first = cli("watch", "--project", "markets", "--once")
check(first["looks"] == 1 and first["failed"] == 0, "watch looks once", first)
write(SIGNALS, json.dumps({"as_of": "2026-12-29", "signal": 1, "regime": "risk_off",
                           "series": [{"date": "2026-12-01", "spread": 3.1}, {"date": "2026-12-08", "spread": 3.0},
                                      {"date": "2026-12-15", "spread": 3.2}, {"date": "2026-12-22", "spread": 4.4}]}))
buffer = io.StringIO()
with redirect_stdout(buffer):
    looked = cli("watch", "--project", "markets", "--once")
lines = [json.loads(line) for line in buffer.getvalue().splitlines() if line.strip()]
by_source = {line["source"]: line for line in lines}
check(by_source.get("rate_signal", {}).get("updated") == 1 and by_source.get("rate_signal_series", {}).get("created") == 1,
      "watch syncs the changed file into both its sources", lines)
check(objects("rate_signal") == {"rate_signal:record": {"as_of": "2026-12-29", "signal": 1, "regime": "risk_off"}},
      "one signal, the current one", objects("rate_signal"))
LEVELS.unlink()
buffer = io.StringIO()
with redirect_stdout(buffer):
    cli("watch", "--project", "markets", "--once")
check('"MISSING_FILE"' in buffer.getvalue() and '"levels"' in buffer.getvalue(), "a missing file is reported", buffer.getvalue())

# --- 6b. output files as modules write them: one JSON object with lists inside -------------------------
# Shapes of the kind a research module publishes (values made up): a signal document with settings
# kept as nested objects and a dated history; an alert feed whose events carry an `extra` object;
# a fund-consensus file with a list of names and a list of holdings keyed by ticker.
MODEL = DATA / "model_signal.json"
ALERTS = DATA / "alerts.json"
CONSENSUS = DATA / "consensus.json"
write(MODEL, json.dumps({"schema": "example.signal/1", "as_of": "2026-06-30", "score": 0, "regime": "caution",
                         "validation": {"hit_rate": 0.4, "months": 120}, "data_through": {"spread": "2026-06-29"},
                         "history": [{"date": "2026-04-30", "score": 0, "regime": "risk_on", "credit_warning": False},
                                     {"date": "2026-05-29", "score": -1, "regime": "caution", "credit_warning": True},
                                     {"date": "2026-06-30", "score": 0, "regime": "caution", "credit_warning": False}]}))
write(ALERTS, json.dumps({"schema": "example.alerts/1", "source": "rates", "generated_at": "2026-06-30T12:00:00+00:00",
                          "signals": [{"symbol": "*", "kind": "regime_change", "as_of": "2026-05-29", "value": 0.5,
                                       "label": "Regime risk_on -> caution", "extra": {"from": "risk_on", "to": "caution"}},
                                      {"symbol": "*", "kind": "credit_widening", "as_of": "2026-05-29", "value": 0.42,
                                       "label": "Spreads widened", "extra": {"threshold": 0.3}}]}))
write(CONSENSUS, json.dumps({"ok": True, "current_quarter": "2026Q1", "prior_quarter": "2025Q4",
                             "managers_used": ["Fund A", "Fund B"], "n_funds": 2,
                             "holdings": [{"Symbol": "AAA", "Issuer": "Alpha Corp", "n_holders": 2, "target_weight_pct": 60.0},
                                          {"Symbol": "BBB", "Issuer": "Beta Inc", "n_holders": 1, "target_weight_pct": 40.0}]}))
made = {}
for path, source_id in ((MODEL, "model_signal"), (ALERTS, "alerts"), (CONSENSUS, "consensus")):
    made[source_id] = cli("add-source", "--file", str(path), "--project", "markets")
    check(made[source_id]["source"]["id"] == source_id and made[source_id]["sync"]["status"] == "SYNCED",
          f"{path.name}: one command, id from the file name", made[source_id])
children = {child["id"]: child for result in made.values() for child in result["sync"].get("children", [])}
check(sorted(children) == ["alerts_signals", "consensus_holdings", "model_signal_history"]
      and all(child["status"] == "SYNCED" for child in children.values()),
      "each list of records is its own source, loaded by the same command", children)
keys = {source_id: ok(client.get(f"/file-sources/{source_id}"), source_id)["key_fields"] for source_id in children}
check(keys == {"model_signal_history": ["date"], "alerts_signals": ["kind", "as_of"], "consensus_holdings": ["Symbol"]},
      "keys found: the date; the event kind and day (never the constant symbol); the ticker", keys)
model_record = objects("model_signal")["model_signal:record"]
check(model_record["validation"] == {"hit_rate": 0.4, "months": 120} and "history" not in model_record,
      "a nested object stays a value of the record; the list does not", model_record)
consensus_record = objects("consensus")["consensus:record"]
check(consensus_record["managers_used"] == ["Fund A", "Fund B"], "a list of plain values stays a value", consensus_record)
check(objects("alerts_signals")["alerts_signals:credit_widening|2026-05-29"]["extra"] == {"threshold": 0.3},
      "an event's nested object is a value of its row", objects("alerts_signals"))

# The next quarter: holdings change, a list that was not there before appears.
write(CONSENSUS, json.dumps({"ok": True, "current_quarter": "2026Q2", "prior_quarter": "2026Q1",
                             "managers_used": ["Fund A", "Fund B"], "n_funds": 2,
                             "holdings": [{"Symbol": "AAA", "Issuer": "Alpha Corp", "n_holders": 2, "target_weight_pct": 100.0}],
                             "exits": [{"Symbol": "BBB", "quarter": "2026Q2"}]}))
buffer = io.StringIO()
with redirect_stdout(buffer):
    looked = cli("watch", "--project", "markets", "--once")
lines = {line["source"]: line for line in map(json.loads, filter(str.strip, buffer.getvalue().splitlines()))}
check(lines.get("consensus_holdings", {}).get("retired") == 1 and lines.get("consensus_holdings", {}).get("updated") == 1
      and lines.get("consensus_exits", {}).get("created") == 1 and looked["failed"] == 0,
      "watch: the holdings follow the file, and the new list becomes a source", lines)
check(set(objects("consensus_holdings")) == {"consensus_holdings:AAA"}, "no stale holding", objects("consensus_holdings"))
watched = [line for line in lines if line.startswith("model_signal") or line.startswith("alerts")]
check(watched == [], "files that did not change are not synced again", lines)

# A list with no unique columns is keyed by position, and says so.
ROWS = DATA / "rows.json"
write(ROWS, json.dumps({"run": "r1", "points": [{"x": 1.5}, {"x": 1.5}]}))
rowsy = cli("add-source", "--file", str(ROWS), "--project", "markets")
point = rowsy["sync"]["children"][0]
check(point["status"] == "SYNCED" and point["created"] == 2 and "keyed by position" in " ".join(point.get("notes", [])),
      "a list with no unique columns: rows by position, with a note", rowsy["sync"])
gone = ok(client.delete("/file-sources/rows"), "disconnect a parent")
check(gone["sources_deleted"] == ["rows_points", "rows"] and gone["retired"] == 3 and objects("rows_points") == {},
      "disconnecting a parent disconnects its children and retires their objects", gone)
ok(client.get("/file-sources/rows_points"), "the child is gone", 404)

# --- 6c. record sets as modules write them: keyed by name, tables by columns; unnamed CSV index ------
MAPS = DATA / "positioning.json"
write(MAPS, json.dumps({"as_of_utc": "2026-06-30T00:00:00Z", "regime": "neutral",
                        "contracts": {"equity_long": {"label": "Equity, long", "as_of": "2026-06-24", "net": -1200},
                                      "vix_long": {"label": "VIX, long", "as_of": "2026-06-24", "net": 300}},
                        "settings": {"rules": {"enter": 0.5}, "walk_forward": {"test_bars": 126}},
                        "bars": {"fields": ["date", "close"], "rows": [["2026-06-26", 10.5], ["2026-06-29", 10.9]]}}))
positioning = cli("add-source", "--file", str(MAPS), "--project", "markets")
kids = {child["id"]: child for child in positioning["sync"]["children"]}
check(sorted(kids) == ["positioning_bars", "positioning_contracts"] and all(k["status"] == "SYNCED" for k in kids.values()),
      "records keyed by name and a table by columns each become a source; a settings object stays a value", kids)
contracts = objects("positioning_contracts")
check(set(contracts) == {"positioning_contracts:equity_long", "positioning_contracts:vix_long"}
      and contracts["positioning_contracts:vix_long"] == {"key": "vix_long", "label": "VIX, long",
                                                              "as_of": "2026-06-24", "net": 300},
      "each name is the key column and the object's key, not the date beside it", contracts)
check(objects("positioning_bars")["positioning_bars:2026-06-29"] == {"date": "2026-06-29", "close": 10.9},
      "a table's rows, keyed by date", objects("positioning_bars"))
check(objects("positioning")["positioning:record"]["settings"] == {"rules": {"enter": 0.5}, "walk_forward": {"test_bars": 126}},
      "the settings object is one value of the record", objects("positioning"))
FUNDMAP = DATA / "fund_summary.json"
write(FUNDMAP, json.dumps({"Fund A": {"name": "Fund A", "ok": True, "deltas": {"AAA": {"pct": 1.0}}},
                           "Fund B": {"name": "Fund B", "ok": False, "deltas": {}}}))
summary = cli("add-source", "--file", str(FUNDMAP), "--project", "markets")
check(summary["source"]["key_fields"] == ["key"] and summary["sync"]["created"] == 2 and "children" not in summary["sync"],
      "a file that is records keyed by name is itself the table", summary)
FRAME = DATA / "frame.csv"
write(FRAME, ",close,fiscal_year\n1900-01-01,10.5,2026\n1900-02-01,10.7,2026\n")
frame = cli("add-source", "--file", str(FRAME), "--project", "markets")
check(frame["source"]["key_fields"] == ["index"] and objects("frame")["frame:1900-02-01"]["close"] == 10.7,
      "an unnamed first CSV column is the index; its dates alone are the key", frame["source"])
WIDE = DATA / "comparison.csv"
write(WIDE, "portfolio,horizon,model,sharpe\nall,20,buy_hold,0.6\nall,20,trend,0.5\nall,60,buy_hold,0.7\nall,60,trend,0.4\n")
wide = cli("add-source", "--file", str(WIDE), "--project", "markets")
check(wide["source"]["key_fields"] == ["horizon", "model"],
      "a whole-number column joins the key when text alone is not unique; never the decimal", wide["source"])
DUPES = DATA / "dupes.csv"
write(DUPES, "x,y\n1.5,2.5\n1.5,2.5\n")
dupes = cli("add-source", "--file", str(DUPES), "--project", "markets")
check(dupes["source"]["key_fields"] == [] and dupes["sync"]["created"] == 2
      and any("keyed by position" in note for note in dupes["sync"]["notes"]),
      "no unique columns: connected by row position, and the answer says so", dupes["sync"])
for source_id in ("positioning", "fund_summary", "frame", "comparison", "dupes"):
    ok(client.delete(f"/file-sources/{source_id}"), f"disconnect {source_id}")

# --- 6d. files another project publishes: an address, a GitHub file (PLAN round 4) ---------------------
import hashlib  # noqa: E402
import threading  # noqa: E402
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer  # noqa: E402

PUBLISHED = {"/files/quotes.csv": "symbol,close\nAAA,10.5\nBBB,20.25\n",
             "/repos/octo/models/contents/out/model_signal.json": json.dumps(
                 {"as_of": "2026-06-30", "score": 0, "history": [{"date": "2026-05-29", "score": -1},
                                                                 {"date": "2026-06-30", "score": 0}]})}
SEEN = []


class Publisher(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        path = self.path.split("?", 1)[0]
        SEEN.append({"path": self.path, "auth": self.headers.get("Authorization"), "accept": self.headers.get("Accept"),
                     "agent": self.headers.get("User-Agent")})
        body = PUBLISHED.get(path)
        if body is None:
            self.send_response(404)
            self.end_headers()
            return
        tag = '"' + hashlib.sha256(body.encode()).hexdigest()[:16] + '"'
        if self.headers.get("If-None-Match") == tag:
            self.send_response(304)
            self.end_headers()
            return
        data = body.encode()
        self.send_response(200)
        self.send_header("ETag", tag)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


publisher = ThreadingHTTPServer(("127.0.0.1", 0), Publisher)
threading.Thread(target=publisher.serve_forever, daemon=True).start()
origin = f"http://localhost:{publisher.server_address[1]}"
os.environ["ONTOLOGY_GITHUB_API"] = origin
os.environ["GITHUB_TOKEN"] = "token-never-sent-to-the-platform"
try:
    quotes = cli("add-source", "--url", f"{origin}/files/quotes.csv", "--project", "markets")
    check(quotes["source"]["id"] == "quotes" and quotes["source"]["location"] == f"{origin}/files/quotes.csv"
          and quotes["sync"]["created"] == 2, "an address: one command, named from its file, the address kept", quotes)
    model = cli("add-source", "--github", "octo/models/out/model_signal.json", "--ref", "main", "--project", "markets",
                "--id", "model_remote")
    check(model["source"]["location"] == "github:octo/models@main:out/model_signal.json"
          and model["sync"]["children"][0]["created"] == 2,
          "a GitHub file: read through the contents API at the ref, with its history list", model)
    github_reads = [seen for seen in SEEN if seen["path"].startswith("/repos/")]
    check(github_reads[-1]["path"].endswith("?ref=main") and github_reads[-1]["auth"] == "Bearer token-never-sent-to-the-platform"
          and github_reads[-1]["accept"] == "application/vnd.github.raw+json" and github_reads[-1]["agent"] == "ontology-platform-cli",
          "GitHub is asked for the raw file, with the token from the environment and a generic user agent", github_reads[-1])
    listed = json.dumps(ok(client.get("/file-sources", params={"project_id": "markets"}), "list"))
    check("token-never-sent" not in listed, "the token never reaches the platform")

    # A look that finds nothing new is a 304 and writes nothing; a change is synced by the next look.
    text, validator = ontology_cli._fetch_remote(f"{origin}/files/quotes.csv")
    again, _ = ontology_cli._fetch_remote(f"{origin}/files/quotes.csv", validator)
    check(text is not None and again is None, "asked again with its ETag, an unchanged file answers 304")
    PUBLISHED["/files/quotes.csv"] = "symbol,close\nAAA,11\n"
    buffer = io.StringIO()
    with redirect_stdout(buffer):
        looked = cli("watch", "--project", "markets", "--once")
    lines = {line["source"]: line for line in map(json.loads, filter(str.strip, buffer.getvalue().splitlines()))}
    check(lines.get("quotes", {}).get("updated") == 1 and lines.get("quotes", {}).get("retired") == 1
          and "model_remote" not in lines, "watch reads the addresses too: the changed one synced, the other unchanged", lines)
    del PUBLISHED["/repos/octo/models/contents/out/model_signal.json"]
    buffer = io.StringIO()
    with redirect_stdout(buffer):
        cli("watch", "--project", "markets", "--once")
    check('"UNREACHABLE"' in buffer.getvalue() and "GITHUB_TOKEN" in buffer.getvalue(),
          "a GitHub file that cannot be read is reported, with what a private repository needs", buffer.getvalue())
    for bad, says in ((f"{origin}/files/quotes.csv?token=abc", "?query"), ("http://example.com/a.csv", "https"),
                      ("https://user:pw@example.com/a.csv", "user or password")):
        try:
            cli("add-source", "--url", bad, "--project", "markets")
            check(False, f"{bad} is refused")
        except RuntimeError as exc:
            check(says in str(exc), f"{bad} is refused: {says}", str(exc))
    for source_id in ("quotes", "model_remote"):
        ok(client.delete(f"/file-sources/{source_id}"), f"disconnect {source_id}")
finally:
    publisher.shutdown()
    os.environ.pop("GITHUB_TOKEN", None)

# --- 6e. two loads of one source at once: the second changes nothing and says so --------------------
RACE = DATA / "race.csv"
write(RACE, "code,value\nA,1\n")
cli("add-source", "--file", str(RACE), "--project", "markets")
write(RACE, "code,value\nA,1\nB,2\n")
from app import object_writes  # noqa: E402

real_create = object_writes.create_object


def create_after_another_load(db, **kwargs):
    # Another load commits the same new object first, between this one's read and its commit.
    with SessionLocal() as other:
        now = int(time.time())
        other.add(models.ObjectInstance(id=kwargs["object_id"], object_type_id=kwargs["object_type_id"],
                                        project_id=kwargs["project_id"], properties=kwargs["properties"],
                                        created_at=now, updated_at=now))
        other.commit()
    return real_create(db, **kwargs)


with patch("app.object_writes.create_object", side_effect=create_after_another_load):
    try:
        cli("sync-source", "--id", "race")
        check(False, "the second load is refused")
    except RuntimeError as exc:
        check("422" in str(exc) and "at the same time" in str(exc), "the second load is refused and says why", str(exc))
check(ok(client.get("/file-sources/race"), "race source")["last_status"] == "FAILED", "and the source says it failed")
ok(client.delete("/file-sources/race"), "disconnect race")

# --- 6f. a file loads whole or not at all --------------------------------------------------------------
WHOLE = DATA / "whole.json"
write(WHOLE, json.dumps({"as_of": "2026-06-30", "score": 1,
                         "history": [{"date": "2026-05-29", "score": 0}, {"date": "2026-06-30", "score": 1}],
                         "picks": [{"symbol": "AAA", "weight": 0.5}, {"symbol": "BBB", "weight": 0.5}]}))
cli("add-source", "--file", str(WHOLE), "--project", "markets")
before = (objects("whole"), objects("whole_history"), objects("whole_picks"))
# The next file changes the record and the history, but its picks repeat a symbol, the picks' key.
write(WHOLE, json.dumps({"as_of": "2026-07-31", "score": -1,
                         "history": [{"date": "2026-06-30", "score": 1}, {"date": "2026-07-31", "score": -1}],
                         "picks": [{"symbol": "AAA", "weight": 0.7}, {"symbol": "AAA", "weight": 0.3}]}))
try:
    cli("sync-source", "--id", "whole")
    check(False, "a file whose part breaks its key is refused")
except RuntimeError as exc:
    check("422" in str(exc) and "whole_picks" in str(exc) and "same key as row 1" in str(exc),
          "the refusal names the part and the row", str(exc))
check((objects("whole"), objects("whole_history"), objects("whole_picks")) == before,
      "nothing of the file was written: the record and the history keep their values", objects("whole"))
part = ok(client.get("/file-sources/whole_picks"), "the part")
file_source = ok(client.get("/file-sources/whole"), "the file")
check(part["last_status"] == "FAILED" and part["last_error"]["rows"][0]["row"] == 2
      and file_source["last_status"] == "FAILED" and file_source["last_error"]["part"] == "whole_picks",
      "the part says why, the file says which part", [part["last_error"], file_source["last_error"]])
ok(client.delete("/file-sources/whole"), "disconnect whole")

# --- 6g. watch while the platform does not answer: said once, nothing lost ------------------------------
FLAKY = Path(tmpdir.name) / "flaky.csv"
FLAKY.write_text("code,level\nA,1\n")
cli("add-source", "--file", str(FLAKY), "--project", "markets", "--id", "flaky")
down = {"list": 0, "sync": 0}


def platform_away(base_url, path, token=None, payload=None):
    kind = "list" if path.startswith("/file-sources?") else "sync" if path.endswith("/sync") else ""
    if down.get(kind, 0) > 0:
        down[kind] -= 1
        raise ontology_cli.ServerUnreachable(f"Cannot connect to Ontology Platform at {base_url}: refused")
    return through_app(base_url, path, token, payload)


class LooksDone(Exception):
    pass


def watch_looks(count):
    sleeps = {"n": 0}

    def sleep(_seconds):
        sleeps["n"] += 1
        if sleeps["n"] >= count:
            raise LooksDone()

    buffer = io.StringIO()
    args = ontology_cli.build_parser().parse_args(["watch", "--project", "markets", "--interval", "1"])
    with patch("ontology_cli._call", side_effect=platform_away), patch("ontology_cli.time.sleep", side_effect=sleep), \
            redirect_stdout(buffer):
        try:
            ontology_cli.execute(args)
        except LooksDone:
            pass
    return [json.loads(line) for line in buffer.getvalue().splitlines() if line.strip()]


watch_looks(1)  # the first look syncs what it has not seen
FLAKY.write_text("code,level\nA,2\n")
os.utime(FLAKY, None)
down["list"] = 2
lines = watch_looks(3)
statuses = [line.get("status") for line in lines]
check(statuses.count("SERVER_UNREACHABLE") == 1 and "SERVER_BACK" in statuses
      and any(line.get("source") == "flaky" and line.get("updated") == 1 for line in lines),
      "watch says once that the platform does not answer, and loads the change when it answers", lines)
FLAKY.write_text("code,level\nA,3\n")
os.utime(FLAKY, None)
down["sync"] = 1
lines = watch_looks(2)
check([line.get("source") for line in lines if line.get("updated") == 1] == ["flaky"]
      and not any(line.get("status") == "FAILED" for line in lines),
      "a load the platform did not answer is not counted as done: the next look loads it", lines)
ok(client.delete("/file-sources/flaky"), "disconnect flaky")

# --- 7. who may do what ----------------------------------------------------------------------------
ok(client.post("/admin/service-accounts", json={"id": "fs-reader", "display_name": "Reader", "organization_id": "fs-org"}),
   "service account", 201)
reader = ok(client.post("/admin/tokens", json={"principal_type": "service_account", "principal_id": "fs-reader",
                                               "scopes": ["project:markets:view"]}), "reader token", 201)["token"]
outsider = ok(client.post("/admin/tokens", json={"principal_type": "service_account", "principal_id": "fs-reader",
                                                 "scopes": ["project:elsewhere:view", "project:elsewhere:edit"]}),
              "outsider token", 201)["token"]
os.environ["AUTH_MODE"] = "oidc"
try:
    listed = ok(client.get("/file-sources", params={"project_id": "markets"}, headers={"Authorization": f"Bearer {reader}"}),
                "a reader lists")
    check(sorted(s["id"] for s in listed["sources"]) == ["alerts", "alerts_signals", "consensus", "consensus_exits", "consensus_holdings", "funds", "holdings",
                                                             "levels", "model_signal", "model_signal_history", "rate_signal", "rate_signal_series"],
          "the project's sources", listed)
    ok(client.post("/file-sources/holdings/sync", json={"content": "fund\nX\n"}, headers={"Authorization": f"Bearer {reader}"}),
       "a reader may not sync", 403)
    ok(client.get("/file-sources/holdings", headers={"Authorization": f"Bearer {outsider}"}), "another project: not found", 404)
    ok(client.post("/file-sources/holdings/sync", json={"content": "fund\nX\n"}, headers={"Authorization": f"Bearer {outsider}"}),
       "another project may not sync", 404)
    ok(client.post("/file-sources", json={"id": "sneaky", "project_id": "markets", "content": "a\n1\n"},
                   headers={"Authorization": f"Bearer {outsider}"}), "another project may not connect here", 403)
finally:
    os.environ["AUTH_MODE"] = "local"

# --- 8. a first load that fails leaves nothing; a source disconnected retires its objects -------------
ok(client.post("/file-sources", json={"id": "broken", "project_id": "markets", "content": "k,v\na,1\na,2\n", "key_fields": ["k"]}),
   "a first load with a duplicate key", 422)
check(ok(client.get("/file-sources/broken"), "gone", 404) is not None and "broken" not in
      {row["id"] for row in ok(client.get("/object-types", params={"project_id": "markets"}), "types")},
      "the failed source and the type it made are gone")
gone = ok(client.delete("/file-sources/funds"), "disconnect")
check(gone["retired"] == 1 and objects("fund") == {}, "disconnecting retires its objects", gone)

print(f"File sources verified: {passed} checks passed.")
