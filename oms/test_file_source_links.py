"""Links between connected files (PLAN_FILE_SOURCES_2027-01-02).

Five module outputs, made up here in the shapes the modules write: a trade decision per ticker (a
JSON object keyed by ticker), chart levels (a CSV keyed by ticker, date and kind), fund holdings (a
CSV with a ticker column), a rate signal (one JSON record with a daily history inside) and daily
rates (a CSV keyed by date). Each is connected with one `add-source`; then:

- levels and holdings are linked to the trade decision by ticker, the signal's history to the
  rates by date (one to one) and to the signal record it is part of, the signal's `as_of` to that
  day's rates and history row; nothing else is linked: not
  a column that shares a name but no key (`score`), not a ticker column whose values name no
  decision, not two files of one type;
- `search_around` follows the links, and an agent's list of types names them;
- a reloaded file moves its links: a ticker gone from the decision takes its links with it, a new
  one gains them, the same content changes nothing; a disconnected file's link types go;
- link types someone made by hand are never touched, and another project sees none of these.

Run:
  python oms/test_file_source_links.py
"""
import json
import os
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'file_source_links.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from fastapi.testclient import TestClient  # noqa: E402

import ontology_cli  # noqa: E402
from app import file_source_links, models  # noqa: E402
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
    response = client.post(path, json=payload) if payload is not None else client.get(path)
    if response.status_code >= 400:
        raise RuntimeError(f"Ontology API returned {response.status_code}: {response.text[:1500]}")
    return response.json()


def cli(*argv):
    with patch("ontology_cli._call", side_effect=through_app):
        return ontology_cli.execute(ontology_cli.build_parser().parse_args(list(argv)))


def link_types(project):
    with SessionLocal() as db:
        return {row.id: (row.source_object_type_id, row.target_object_type_id, row.cardinality)
                for row in db.query(models.LinkType).filter(models.LinkType.project_id == project).all()}


def links(type_id):
    with SessionLocal() as db:
        return sorted((row.source_object_id, row.target_object_id)
                      for row in db.query(models.LinkInstance).filter(models.LinkInstance.link_type_id == type_id).all())


counter = {"id": 0}


def mcp(name, arguments):
    counter["id"] += 1
    reply = ok(client.post("/mcp", json={"jsonrpc": "2.0", "id": counter["id"], "method": "tools/call",
                                         "params": {"name": name, "arguments": arguments}}), f"tools/call {name}")
    return reply["result"]["isError"], reply["result"]["structuredContent"]


DATA = Path(tmpdir.name) / "data"
DATA.mkdir()


def write(name, text):
    path = DATA / name
    path.write_text(text, encoding="utf-8")
    return str(path)


# --- the matching, alone -------------------------------------------------------------------------
check(file_source_links.column_name("Ticker") == file_source_links.column_name("ticker")
      == file_source_links.column_name("TICKER_") == "ticker", "column names compare without case or punctuation")
check(file_source_links._value_text("2026-06-30T00:00:00Z") == file_source_links._value_text("2026-06-30") == "2026-06-30",
      "a date and a time on that date name the same day")
check([file_source_links._value_text(value) for value in (None, "", 1.5, True, {"a": 1}, 7.0, " SPY ")]
      == [None, None, None, None, None, "7", "SPY"], "cells that cannot name a row are left out")
check(len(file_source_links.link_type_id("a" * 90, "ticker", "b" * 90)) <= 120, "a long link type id is shortened")

ok(client.post("/tenancy/organizations", json={"id": "fl-org", "display_name": "File links"}), "organization", 201)
for project in ("modules", "other"):
    ok(client.post("/tenancy/projects", json={"id": project, "organization_id": "fl-org", "display_name": project}),
       f"project {project}", 201)


def decision(tickers):
    return json.dumps({ticker: {"call": call, "score": score} for ticker, call, score in tickers})


DECISION = write("decision.json", decision([("SPY", "HOLD", 0.1), ("QQQ", "BUY", 0.6), ("AAPL", "SELL", -0.4)]))
LEVELS = write("levels.csv", "ticker,date,kind,price\nSPY,2026-12-11,support,689.37\nSPY,2026-12-11,resistance,775.80\n"
                             "QQQ,2026-12-11,support,609.25\nAAPL,2026-12-11,support,243.94\nMSFT,2026-12-11,support,420.00\n")
HOLDINGS = write("holdings.csv", "fund,quarter,ticker,shares\nAlpha,2026Q3,SPY,2500\nAlpha,2026Q3,QQQ,1200\nBeta,2026Q3,AAPL,4000\n")
SIGNAL = write("signal.json", json.dumps({"as_of": "2026-12-31", "regime": "caution", "score": 1,
                                          "history": [{"date": d, "score": s} for d, s in
                                                      (("2026-12-29", 0), ("2026-12-30", 1), ("2026-12-31", 1))]}))
RATES = write("rates.csv", "date,dgs10,spread\n2026-12-29,4.10,1.1\n2026-12-30T00:00:00,4.12,1.2\n2026-12-31,4.15,1.3\n")
# A ticker column whose values name no decision (Korean codes), and a `score` column that is no key.
KOREA = write("korea.csv", "ticker,name,score\n005930,Samsung,2\n000660,SK hynix,1\n")

results = {}
for source_id, path in (("decision", DECISION), ("levels", LEVELS), ("holdings", HOLDINGS), ("signal", SIGNAL),
                        ("rates", RATES), ("korea", KOREA)):
    results[source_id] = cli("add-source", "--file", path, "--project", "modules", "--id", source_id)
    check(results[source_id]["sync"]["status"] == "SYNCED", f"{source_id} connected", results[source_id])
check(results["korea"]["sync"]["links"]["link_types"] == 6, "the last load reports the project's link types",
      results["korea"]["sync"])

found = link_types("modules")
expected = {
    "levels__ticker__decision": ("levels", "decision", "MANY_TO_ONE"),
    "holdings__ticker__decision": ("holdings", "decision", "MANY_TO_ONE"),
    "rates__date__signal_history": ("rates", "signal_history", "ONE_TO_ONE"),
    "signal_history__in__signal": ("signal_history", "signal", "MANY_TO_ONE"),
    # The signal's one `as_of` names a day: that day's rates and that day's history row.
    "signal__as_of__rates": ("signal", "rates", "MANY_TO_ONE"),
    "signal__as_of__signal_history": ("signal", "signal_history", "MANY_TO_ONE"),
}
check({key: value for key, value in found.items() if key in expected} == expected, "the links the files call for are made",
      found)
check(set(found) == set(expected), "nothing else is linked: not korea's tickers, not a shared `score`", sorted(found))
check(links("levels__ticker__decision") == [
    ("levels:AAPL|2026-12-11|support", "decision:AAPL"), ("levels:QQQ|2026-12-11|support", "decision:QQQ"),
    ("levels:SPY|2026-12-11|resistance", "decision:SPY"), ("levels:SPY|2026-12-11|support", "decision:SPY")],
    "each level names its decision; MSFT, with no decision, names none", links("levels__ticker__decision"))
rate_links = links("rates__date__signal_history")
check(len(rate_links) == 3 and ("rates:2026-12-30T00:00:00", "signal_history:2026-12-30") in rate_links,
      "rates and the signal's history meet on the day, a time of day or not", rate_links)
check(len(links("signal_history__in__signal")) == 3, "each history row is part of its signal")

listed = ok(client.get("/file-sources/links?project_id=modules"), "the links are listed")
by_id = {row["id"]: row for row in listed["link_types"]}
check(set(by_id) == set(expected) and by_id["levels__ticker__decision"]["links"] == 4
      and by_id["levels__ticker__decision"]["display_name"] == "levels ticker names decision",
      "the list names each link type, the files it joins and how many links it holds", listed)
check(ok(client.get("/file-sources/links?project_id=other"), "another project's list")["link_types"] == [],
      "another project lists none")

# --- agents follow them ----------------------------------------------------------------------------
error, around = mcp("search_around", {"object_type_id": "decision", "link_type_id": "levels__ticker__decision",
                                      "object_ids": ["decision:SPY"]})
check(not error and sorted(row["properties"]["price"] for row in around["rows"]) == [689.37, 775.8],
      "search_around from a decision finds its chart levels", around)
for written in ('["decision:SPY"]', "['decision:SPY']", "[decision:SPY]", "decision:SPY"):
    error, around = mcp("search_around", {"object_type_id": "decision", "link_type_id": "levels__ticker__decision",
                                          "object_ids": written})
    check(not error and sorted(row["properties"]["price"] for row in around["rows"]) == [689.37, 775.8],
          f"start ids written as text {written} are read as the list", around)
error, around = mcp("search_around", {"object_type_id": "decision", "link_type_id": "levels__ticker__decision",
                                      "object_ids": "[]"})
check(error and around["status"] == 422, "an empty list written as text is still refused", around)
error, beta = mcp("search_objects", {"object_type_id": "holdings", "filters": {"ticker": "AAPL"}})
error, around = mcp("search_around", {"object_type_id": "holdings", "link_type_id": "holdings__ticker__decision",
                                      "object_ids": [row["id"] for row in beta["rows"]]})
check(not error and [row["properties"]["call"] for row in around["rows"]] == ["SELL"],
      "search_around from a holding finds the decision on its ticker", around)
from app import aip_agents  # noqa: E402

with SessionLocal() as db:
    described = aip_agents._type_lines(db, "modules", ["decision", "levels", "holdings"])
check("levels__ticker__decision (levels to decision)" in described and "holdings__ticker__decision" in described,
      "an agent's list of types names the links between them", described)

# --- an agent's context carries the row each link names -----------------------------------------------
from app import property_masking, runtime  # noqa: E402

with SessionLocal() as db:
    pack = runtime.build_context_pack(db, allowed_object_types=["holdings", "decision"], limit=5, project_id="modules",
                                      with_links=True)
    plain = runtime.build_context_pack(db, allowed_object_types=["holdings", "decision"], limit=5, project_id="modules")
    masked = runtime.build_context_pack(db, allowed_object_types=["holdings", "decision"], limit=5, project_id="modules",
                                        with_links=True,
                                        mask=property_masking.PropertyMask(by_type={"decision": frozenset({"call"})}))
    narrow = runtime.build_context_pack(db, allowed_object_types=["holdings"], limit=5, project_id="modules",
                                        with_links=True)
held = {obj["properties"]["ticker"]: obj for p in pack["packs"] if p["object_type_id"] == "holdings" for obj in p["objects"]}
check(held["AAPL"]["linked"]["holdings__ticker__decision"]["properties"]["call"] == "SELL",
      "a holding in an agent's context shows the decision on its ticker", held["AAPL"])
check(all("linked" not in obj for p in plain["packs"] for obj in p["objects"]), "only when asked for")
masked_held = [obj for p in masked["packs"] if p["object_type_id"] == "holdings" for obj in p["objects"]]
check(all(entry["properties"].get("call") != "SELL" for obj in masked_held for entry in obj["linked"].values()),
      "the linked row is masked as its own type says", masked_held)
check(all("linked" not in obj for p in narrow["packs"] for obj in p["objects"]),
      "a linked type the agent may not read is not shown", narrow)

# --- the question picks the rows ---------------------------------------------------------------------
from app import runtime as runtime_module  # noqa: E402

check(runtime_module._prompt_terms("Which funds hold the stock whose call is SELL?") == ["funds", "call", "sell"],
      "a question's words that can name a row", runtime_module._prompt_terms("Which funds hold the stock whose call is SELL?"))
with SessionLocal() as db:
    asked = runtime_module.build_context_pack(db, allowed_object_types=["holdings", "decision"], limit=1,
                                              project_id="modules", with_links=True,
                                              prompt="Which funds hold the stock whose call is SELL?")
    hidden = runtime_module.build_context_pack(db, allowed_object_types=["decision"], limit=1, project_id="modules",
                                               prompt="Which funds hold the stock whose call is SELL?",
                                               mask=property_masking.PropertyMask(by_type={"decision": frozenset({"call"})}))
decisions = [obj for p in asked["packs"] if p["object_type_id"] == "decision" for obj in p["objects"]]
check([obj["id"] for obj in decisions] == ["decision:AAPL"] and decisions[0]["matched"] is True
      and [row["properties"]["fund"] for row in decisions[0]["linked_from"]["holdings__ticker__decision"]] == ["Beta"],
      "a one-row pack holds the row the question names, with the holdings that name it", decisions)
check(len([obj for p in hidden["packs"] for obj in p["objects"]]) == 1
      and not any(obj.get("matched") for p in hidden["packs"] for obj in p["objects"]),
      "a masked value does not pick the row: the first row fills the pack, unmatched", hidden)

with SessionLocal() as db:
    biggest = runtime_module.build_context_pack(db, allowed_object_types=["holdings"], limit=5, project_id="modules",
                                                with_links=True, prompt="Which stock does Alpha hold the most shares of?")
    fewest = runtime_module.build_context_pack(db, allowed_object_types=["holdings"], limit=5, project_id="modules",
                                               prompt="Which stock does Alpha hold the fewest shares of?")
    unmasked_only = runtime_module.build_context_pack(
        db, allowed_object_types=["holdings"], limit=5, project_id="modules",
        prompt="Which stock does Alpha hold the most shares of?",
        mask=property_masking.PropertyMask(by_type={"holdings": frozenset({"shares"})}))
alpha = [obj["properties"]["shares"] for obj in biggest["packs"][0]["objects"] if obj.get("matched")]
check(alpha == [2500, 1200] and biggest["packs"][0]["ordered_by"]["property"] == "shares"
      and biggest["packs"][0]["ordered_by"]["first"] == "largest",
      "asked for the most shares, the fund's rows come largest first, and the pack says so", biggest["packs"][0])
check([obj["properties"]["shares"] for obj in fewest["packs"][0]["objects"] if obj.get("matched")] == [1200, 2500],
      "and for the fewest, smallest first", fewest["packs"][0])
check("ordered_by" not in unmasked_only["packs"][0], "a masked number never orders the rows", unmasked_only["packs"][0])

# --- reloads move the links ----------------------------------------------------------------------
write("decision.json", decision([("SPY", "HOLD", 0.1), ("QQQ", "BUY", 0.6), ("MSFT", "BUY", 0.3)]))
started = time.perf_counter()
moved = cli("sync-source", "--id", "decision")
elapsed = time.perf_counter() - started
check(moved["sync"]["links"]["added"] == 1 and moved["sync"]["links"]["removed"] == 2,
      "AAPL's two links go (its level and its holding), MSFT's level gains one", moved["sync"])
check(("levels:MSFT|2026-12-11|support", "decision:MSFT") in links("levels__ticker__decision")
      and all(target != "decision:AAPL" for _, target in links("levels__ticker__decision") + links("holdings__ticker__decision")),
      "no link names a retired decision", links("levels__ticker__decision"))
check(elapsed < 5, "the reload with its links takes under 5 seconds", elapsed)
same = cli("sync-source", "--id", "decision")
check(same["sync"]["status"] == "UNCHANGED" and "links" not in same["sync"], "the same content changes no link", same["sync"])
write("levels.csv", "ticker,date,kind,price\nSPY,2026-12-31,support,690.00\nQQQ,2026-12-31,support,610.00\n")
one = cli("sync-source", "--id", "levels")
check(links("levels__ticker__decision") == [("levels:QQQ|2026-12-31|support", "decision:QQQ"),
                                             ("levels:SPY|2026-12-31|support", "decision:SPY")],
      "a reloaded levels file keeps links for its current rows only", one["sync"])
check("levels__date__rates" in link_types("modules"), "its new date, one the rates have, links it to that day's rates",
      sorted(link_types("modules")))
write("levels.csv", "ticker,date,kind,price\nSPY,2026-12-31,support,690.00\n")
cli("sync-source", "--id", "levels")
check("levels__ticker__decision" not in link_types("modules"),
      "one ticker alone, matched only by what its column holds, links nothing (one value can agree by chance)")

# --- a hand-made link type is never touched; another project sees none ------------------------------
ok(client.post("/link-types", json={"id": "by_hand", "project_id": "modules", "display_name": "By hand",
                                    "description": "made by a person", "source_object_type_id": "levels",
                                    "target_object_type_id": "decision", "cardinality": "MANY_TO_ONE"}),
   "a link type made by hand")
cli("sync-source", "--id", "levels", "--force")
check("by_hand" in link_types("modules"), "a load leaves a hand-made link type alone")
check(link_types("other") == {}, "another project has no link types from these files")

# --- disconnecting takes a file's links with it ------------------------------------------------------
gone = ok(client.delete("/file-sources/decision"), "disconnect the decision")
left = link_types("modules")
check(not any(key.endswith("__decision") for key in left if key != "by_hand") and gone["links"]["types_removed"] == 1,
      "the decision's link types go with it", left)
check("rates__date__signal_history" in left and "signal_history__in__signal" in left, "the others stay", left)

# --- switched off, no links are made ------------------------------------------------------------------
with patch.dict(os.environ, {"ONTOLOGY_FILE_SOURCE_LINKS": "off"}):
    off = cli("add-source", "--file", write("decision2.json", decision([("SPY", "HOLD", 0.1), ("QQQ", "BUY", 0.6)])),
              "--project", "other", "--id", "decision2")
    cli("add-source", "--file", write("levels2.csv", "ticker,kind,price\nSPY,support,1\nQQQ,support,2\n"),
        "--project", "other", "--id", "levels2")
check(link_types("other") == {} and off["sync"]["links"].get("switched_off") is True,
      "ONTOLOGY_FILE_SOURCE_LINKS=off makes no links", off["sync"])

print(f"File source links verified: {passed} checks passed.")
