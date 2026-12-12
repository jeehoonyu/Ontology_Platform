"""Data-confirmed ontology drafting, link suggestions and the answerability pre-flight.

Covers oms/app/ontology_profiling.py and its three callers:
  * the Ontology Generator profiles every column, flags text that holds numbers or
    dates, names enum candidates, and pluralises names properly;
  * POST /ontology-generator/link-suggestions proposes a link only when values join;
  * the MCP tool check_ontology_answerable scores a question against the ontology,
    and every MCP tool keeps to the caller's projects.
Also pins the Quiver fix: a date-keyed series comes back in date order.

Ideas adapted from NVIDIA Auto Ontology (Apache-2.0); see docs/ONTOLOGY_PROFILING.md.
Run from oms/:  python test_ontology_profiling.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'ontology_profiling.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from app import models, ontology_profiling as P, production_auth  # noqa: E402
from app.database import SessionLocal  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
passed = 0


def check(condition, label, payload=None):
    global passed
    assert condition, f"{label}: {payload}"
    passed += 1


def ok(response, label, expect=200):
    check(response.status_code == expect, label, f"{response.status_code} {response.text[:800]}")
    return response.json() if response.content else {}


# ---------------------------------------------------------------------------
# Column profiles
# ---------------------------------------------------------------------------

profile = P.profile_column(["AAPL", "MSFT", "NVDA", "AMZN"])
check(profile["candidate_key"] and profile["distinct_ratio"] == 1.0 and profile["enum_values"] is None, "distinct text is a key", profile)

profile = P.profile_column(["buy", "sell", "buy", "buy", "sell", None, "buy", "sell"])
check(not profile["candidate_key"] and profile["missing"] == 1, "a repeated column with a gap is not a key", profile)
check(profile["enum_values"] == ["buy", "sell"], "two repeated values are an enum", profile)

profile = P.profile_column([None, "", "  ", None])
check(profile["empty"] and profile["non_null"] == 0 and not profile["candidate_key"], "blank text counts as empty", profile)

check(P.profile_column(["1", "2", "3"])["suggested_base_type"] == "integer", "integer text")
check(P.profile_column(["1.5", "-2", "3e2"])["suggested_base_type"] == "double", "decimal text")
check(P.profile_column(["9999999999", "1"])["suggested_base_type"] == "long", "integer text beyond 32 bits is long")
check(P.profile_column(["True", "false"])["suggested_base_type"] == "boolean", "boolean text")
check(P.profile_column(["00123", "00456"])["suggested_base_type"] is None, "leading zeros stay text: they are identifiers")
iso = P.profile_column(["2026-01-02", "2026-12-31"])
check((iso["suggested_base_type"], iso["date_format"]) == ("date", "%Y-%m-%d"), "ISO dates", iso)
us = P.profile_column(["12/31/2026", "01/02/2026"])
check((us["suggested_base_type"], us["date_format"]) == ("date", "%m/%d/%Y"), "month-first dates are read from a day above 12", us)
eu = P.profile_column(["31/12/2026", "02/01/2026"])
check(eu["date_format"] == "%d/%m/%Y", "day-first dates", eu)
check(P.profile_column(["03/04/2026", "05/06/2026"])["suggested_base_type"] is None,
      "slash dates that fit both orders claim no format")
check(P.profile_column(["2026-13-01"])["suggested_base_type"] is None, "month 13 is not a date")
check(P.profile_column(["2026-01-02T09:30:00Z", "2026-01-02 16:00"])["suggested_base_type"] == "timestamp", "ISO timestamps")
check(P.profile_column([1, 2, 3])["suggested_base_type"] is None, "typed values need no suggestion")
check(P.profile_column(["1", "x"])["suggested_base_type"] is None, "mixed text stays text")

# ---------------------------------------------------------------------------
# Link suggestions, pure
# ---------------------------------------------------------------------------

securities = [{"ticker": t, "name": n} for t, n in (("AAPL", "Apple"), ("MSFT", "Microsoft"), ("NVDA", "Nvidia"))]
holdings = [{"holding_id": "h1", "ticker": "AAPL", "fund_id": "1", "shares": "2"},
            {"holding_id": "h2", "ticker": "MSFT", "fund_id": "1", "shares": "3"},
            {"holding_id": "h3", "ticker": "AAPL", "fund_id": "2", "shares": "2"}]
funds = [{"id": 1, "fund_name": "Alpha"}, {"id": 2, "fund_name": "Beta"}, {"id": 3, "fund_name": "Gamma"}]
result = P.suggest_links([("securities", "Securities", securities), ("holdings", "Holdings", holdings), ("funds", "Funds", funds)])
pairs = {(s["source_asset_id"], s["source_field"], s["target_asset_id"], s["target_field"]): s for s in result["suggestions"]}
ticker = pairs.get(("holdings", "ticker", "securities", "ticker"))
check(ticker and ticker["confidence"] == "high" and ticker["cardinality"] == "many_to_one", "holdings.ticker -> securities.ticker", result)
check(ticker["rows_joined"] == 3 and ticker["matched_values"] == 2 and ticker["containment"] == 1.0, "evidence counts rows and values", ticker)
fund = pairs.get(("holdings", "fund_id", "funds", "id"))
check(fund and fund["confidence"] == "high", "text '1' in a CSV joins integer 1 in JSON, and fund_id names the funds dataset", result)
check(("holdings", "shares", "funds", "id") not in pairs,
      "small integers that happen to fit a numbered key are not offered without a name match", sorted(pairs))
check(result["suggestions"][0]["confidence"] == "high", "high confidence ranks first")
weak = P.suggest_links([("holdings", "Holdings", holdings), ("funds", "Funds", funds)], include_weak=True)
check(any(s["source_field"] == "shares" and s["confidence"] == "low" for s in weak["suggestions"]), "include_weak returns the guesses, marked low")
partial = P.suggest_links([("securities", None, securities),
                           ("trades", None, [{"ticker": "AAPL"}, {"ticker": "TSLA"}])], min_containment=0.5)
check(any(s["source_field"] == "ticker" and s["unmatched_sample"] == ["TSLA"] and s["confidence"] == "medium"
          for s in partial["suggestions"]), "a partial match names what did not join and is not high", partial)
unnamed = P.suggest_links([("securities", None, securities),
                           ("trades", None, [{"symbol": "AAPL"}, {"symbol": "TSLA"}])], min_containment=0.5)
check(not unnamed["suggestions"], "a partial match with no name in common is a guess, left out by default", unnamed)
check(not P.suggest_links([("securities", None, securities), ("trades", None, [{"symbol": "AAPL"}, {"symbol": "TSLA"}])])["suggestions"],
      "half the values joining is below the default 95%")
employees = [{"id": "e1", "manager_id": None}, {"id": "e2", "manager_id": "e1"}, {"id": "e3", "manager_id": "e2"}]
self_link = P.suggest_links([("employees", "Employees", employees)])
check(any(s["source_field"] == "manager_id" and s["target_field"] == "id" for s in self_link["suggestions"]),
      "a dataset can link to itself", self_link)
check(not any(s["source_field"] == s["target_field"] and s["source_asset_id"] == s["target_asset_id"]
              for s in self_link["suggestions"]), "a key never links to itself")

# ---------------------------------------------------------------------------
# Answerability, pure
# ---------------------------------------------------------------------------

vocab = [{"kind": "object_type", "id": "security", "names": ["security", "Security"]},
         {"kind": "property", "id": "security.sector", "object_type_id": "security", "property": "sector", "names": ["sector"]},
         {"kind": "object_type", "id": "holding", "names": ["holding", "Fund Holding"]}]
answer = P.check_answerable("Which securities in the technology sector are held by the most funds?", vocab)
check(answer["terms"] == ["security", "technology", "sector", "held", "fund"], "question terms drop question words and plurals", answer)
check({c["term"] for c in answer["covered"]} == {"security", "sector", "fund"} and answer["uncovered"] == ["technology", "held"],
      "covered and uncovered terms", answer)
check(answer["answerable"] and answer["coverage"] == 0.6 and answer["object_types"][0] == "security", "answerable at 60%", answer)
nothing = P.check_answerable("What was return on ad spend in June?", vocab)
check(not nothing["answerable"] and "spend" in nothing["uncovered"] and nothing["coverage"] == 0.0,
      "an uncovered question is not answerable", nothing)
check(P.check_answerable("how many?", vocab)["terms"] == [], "a question of question words has no terms")

# ---------------------------------------------------------------------------
# Generator draft over the API
# ---------------------------------------------------------------------------

ok(client.post("/data-assets", json={
    "id": "company_csv", "display_name": "Company", "kind": "dataset", "asset_schema": {},
    "records": [
        {"ticker": "AAPL", "sector": "Tech", "price": "190.5", "listed": "12/12/1980", "note": ""},
        {"ticker": "MSFT", "sector": "Tech", "price": "410.2", "listed": "03/13/1986", "note": None},
        {"ticker": "XOM", "sector": "Energy", "price": "112.0", "listed": "01/01/1920", "note": None},
        {"ticker": "NVDA", "sector": "Tech", "price": "120.1", "listed": "01/22/1999", "note": None},
        {"ticker": "CVX", "sector": "Energy", "price": "150.3", "listed": "01/01/1921", "note": None},
    ],
}), "create a CSV-shaped dataset")
draft = ok(client.post("/ontology-generator/drafts", json={"id": "company_draft", "asset_id": "company_csv"}), "draft from text values", 201)
d = draft["draft"]
check(d["plural_name"] == "Companies", "Company pluralises to Companies", d["plural_name"])
props = {p["source_field"]: p for p in d["properties"]}
check(props["price"]["base_type"] == "string", "the stored type is unchanged, so an apply that worked before still works")
check(props["price"]["profile"]["suggested_base_type"] == "double", "price is text holding a double", props["price"]["profile"])
summary = d["profile_summary"]
check(summary["candidate_keys"] == ["ticker", "price", "listed"] and summary["empty_columns"] == ["note"], "summary keys and empty columns", summary)
check(summary["enum_columns"] == {"sector": ["Energy", "Tech"]}, "sector is an enum candidate", summary)
check(summary["typed_text_columns"] == {"price": {"suggested_base_type": "double", "date_format": None},
                                        "listed": {"suggested_base_type": "date", "date_format": "%m/%d/%Y"}},
      "price holds numbers and listed holds month-first dates", summary)
hints = {(h["code"], h["property"]) for h in draft["validation"]["hints"]}
check({("TEXT_HOLDS_TYPED_VALUES", "price"), ("TEXT_HOLDS_TYPED_VALUES", "listed"), ("EMPTY_COLUMN", "note"),
       ("ENUM_CANDIDATE", "sector")} <= hints, "validation hints", draft["validation"])
check(draft["validation"]["status"] in {"PASS", "WARN"} and not draft["validation"]["errors"], "hints do not fail a draft", draft["validation"])
applied = ok(client.post("/ontology-generator/drafts/company_draft/apply"), "apply the draft")
check(applied["status"] == "APPLIED", "applied", applied)

# ---------------------------------------------------------------------------
# Link suggestions over the API
# ---------------------------------------------------------------------------

ok(client.post("/data-assets", json={"id": "positions_csv", "display_name": "Positions", "kind": "dataset", "asset_schema": {},
                                      "records": [{"position_id": "p1", "ticker": "AAPL", "qty": "3"},
                                                  {"position_id": "p2", "ticker": "XOM", "qty": "8"}]}), "create positions")
links = ok(client.post("/ontology-generator/link-suggestions", json={"asset_ids": ["positions_csv", "company_csv"]}), "suggest links")
top = links["suggestions"][0]
check((top["source_asset_id"], top["source_field"], top["target_asset_id"], top["target_field"], top["confidence"])
      == ("positions_csv", "ticker", "company_csv", "ticker", "high"), "positions.ticker -> company.ticker", links)
check({a["asset_id"] for a in links["assets"]} == {"positions_csv", "company_csv"} and not links["truncated"], "asset summaries", links)
ok(client.post("/ontology-generator/link-suggestions", json={"asset_ids": ["nope"]}), "unknown dataset", 404)
ok(client.post("/ontology-generator/link-suggestions", json={"asset_ids": []}), "no datasets", 422)
ok(client.post("/ontology-generator/link-suggestions", json={"asset_ids": ["company_csv"], "min_containment": 0.1}), "containment floor", 422)

# ---------------------------------------------------------------------------
# Tenancy: link suggestions and every MCP tool keep to the caller's projects
# ---------------------------------------------------------------------------

ok(client.post("/tenancy/organizations", json={"id": "prof-org", "display_name": "Profiling Org"}), "create organization", 201)
for project_id in ("alpha-prof", "beta-prof"):
    ok(client.post("/tenancy/projects", json={"id": project_id, "organization_id": "prof-org", "display_name": project_id}),
       f"create {project_id}", 201)
with SessionLocal() as db:
    for p in ("alpha", "beta"):
        project_id = f"{p}-prof"
        db.add(models.ObjectType(id=f"{p}_bond", project_id=project_id, display_name=f"{p} Bond", description="",
                                 properties={"coupon": {"type": "number"}, "__manager": {"project_id": project_id}},
                                 created_at=1, updated_at=1))
        db.add(models.ObjectInstance(id=f"{p}_bond_1", project_id=project_id, object_type_id=f"{p}_bond",
                                     properties={"coupon": 5}, created_at=1, updated_at=1))
        db.add(models.DataAsset(id=f"{p}_rates", project_id=project_id, display_name=f"{p} rates",
                                records=[{"tenor": "10y", "rate": 4.1}], created_at=1, updated_at=1))
    db.commit()

ALPHA = production_auth.Principal("alpha-prof-user", "Alpha", None, ["operator"], ["view", "edit", "execute", "administer"],
                                  organization_id="prof-org", project_ids=["alpha-prof"])
app.dependency_overrides[production_auth.current_principal] = lambda: ALPHA
try:
    ok(client.post("/ontology-generator/link-suggestions", json={"project_id": "beta-prof", "asset_ids": ["beta_rates"]}),
       "another project's datasets", 403)
    ok(client.post("/ontology-generator/link-suggestions", json={"project_id": "alpha-prof", "asset_ids": ["beta_rates"]}),
       "a dataset named under the wrong project", 409)
    ok(client.post("/ontology-generator/link-suggestions", json={"project_id": "alpha-prof", "asset_ids": ["alpha_rates"]}),
       "own project's datasets")

    def call(name, arguments, expect=200):
        return ok(client.post(f"/mcp/tools/{name}/call", json={"arguments": arguments}), f"{name} {arguments}", expect)

    found = call("search_foundry_ontology", {"keyword": "bond"})["result"]
    check([o["id"] for o in found["object_types"]] == ["alpha_bond"], "search lists only alpha's types", found)
    call("query_foundry_objects", {"object_type_id": "beta_bond"}, 404)
    call("aggregate_foundry_objects", {"object_type_id": "beta_bond", "group_by": "coupon"}, 404)
    call("run_sql_query_on_foundry_dataset", {"dataset_id": "beta_rates"}, 404)
    check(call("query_foundry_objects", {"object_type_id": "alpha_bond"})["result"]["count"] == 1, "alpha reads its own objects")
    check(call("run_sql_query_on_foundry_dataset", {"dataset_id": "alpha_rates"})["result"]["row_count"] == 1, "alpha reads its own dataset")
    ok(client.post("/mcp/tools/create_or_update_foundry_object_type/call",
                   json={"arguments": {"id": "beta_bond", "display_name": "Taken"}, "commit": True}),
       "updating another project's type", 403)
    ok(client.post("/mcp/tools/create_or_update_foundry_object_type/call",
                   json={"arguments": {"id": "gamma_note", "project_id": "beta-prof"}, "commit": True}),
       "creating a type in another project", 403)
    created = ok(client.post("/mcp/tools/create_or_update_foundry_object_type/call",
                             json={"arguments": {"id": "alpha_note", "project_id": "alpha-prof", "properties": {}}, "commit": True}),
                 "creating a type in alpha")
    with SessionLocal() as db:
        check(db.get(models.ObjectType, "alpha_note").project_id == "alpha-prof", "a created type lands in the named project", created)

    answer = call("check_ontology_answerable", {"question": "What is the average coupon of each bond?"})["result"]
    check(answer["answerable"] and answer["object_types"] == ["alpha_bond"], "answerable over alpha only", answer)
    check("beta" not in str(answer), "the answer names nothing of beta's", answer)
    check(not any(m.get("property", "").startswith("__") for c in answer["covered"] for m in c["matches"]),
          "internal properties are not vocabulary", answer)
    call("check_ontology_answerable", {"question": "coupon?", "project_id": "beta-prof"}, 403)
    call("check_ontology_answerable", {"question": "  "}, 422)
    call("check_ontology_answerable", {"question": "bond", "threshold": 2}, 422)
finally:
    app.dependency_overrides.pop(production_auth.current_principal, None)

catalog = ok(client.get("/mcp/tools"), "tool catalog")
check("check_ontology_answerable" in {t["name"] for t in catalog["tools"]}, "the catalog lists the pre-flight tool")

# ---------------------------------------------------------------------------
# Quiver: a date-keyed series comes back in date order
# ---------------------------------------------------------------------------

with SessionLocal() as db:
    db.add(models.ObjectType(id="daily_close", display_name="Daily Close", description="", properties={}, created_at=1, updated_at=1))
    for i, (day, close) in enumerate((("2026-03-03", 103), ("2026-03-01", 101), ("2026-03-02", 102))):
        db.add(models.ObjectInstance(id=f"close_{i}", object_type_id="daily_close", properties={"day": day, "close": close},
                                     created_at=1, updated_at=1))
    db.commit()
ok(client.post("/analytics/quiver", json={"id": "closes", "display_name": "Closes", "object_type_id": "daily_close",
                                           "time_field": "day", "value_field": "close"}), "quiver analysis")
series = ok(client.post("/analytics/quiver/closes/compute"), "compute quiver")["series"]
check([row["day"] for row in series] == ["2026-03-01", "2026-03-02", "2026-03-03"], "dates in date order", series)
check([row["close"] for row in series] == [101, 102, 103], "values follow their dates", series)

print(f"Ontology profiling, link suggestions and answerability verified: {passed} assertions passed.")
