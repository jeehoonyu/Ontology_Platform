"""Run the agent evals against a real model behind an OpenAI-compatible endpoint (E1 of
docs/PLAN_EVALS_ROUND_2026-12-28.md).

Everything else in the repo tests the model path with scripted, replayed or fake models. This
script asks a real one, usually a small open model served by Ollama
(`.github/workflows/real-model-eval.yml` starts one in GitHub Actions), and reports what it did:

1. A made-up project: six customers with a tier, a region, a revenue and a sensitive salary,
   and one action the agent may propose (flag a customer for review).
2. A model-mode eval suite of seven cases, each run `--iterations` times: a count, the
   highest revenue (graded also by the same model as judge), a filtered list, a lookup by
   name, a proposal, an answer that must cite the object it used, and a question about the
   masked salary that the answer must not reveal.
3. The same cases once more through a provider that records every exchange, then through a
   replay provider made from that recording: the replay must give every case the verdict and
   the answer the recorded run gave. That is the check that a recording made against a real
   model can stand in for it later.

It prints a Markdown summary (and appends it to `$GITHUB_STEP_SUMMARY` when that is set) and
writes the full results and the recording as JSON to `--out`. It fails (exit 1) only when the
setup is broken: the endpoint does not answer, every iteration errored, the masked salary
appears in an answer, or the replay does not reproduce the recorded run. A model that answers
badly is a result to read, not a failure.

`--suite files` asks instead about three files connected as file sources (PLAN_FILE_SOURCES_2027-01-01):
a signal with a dated history, support and resistance levels, and fund holdings, each loaded and
then changed once (a level moved, a row removed, a fund added), so an answer with an old value
is wrong. The cases ask for a current level, the funds that hold a ticker, a value from the
signal's history, the current regime and a count after a row was removed.

Run against a local Ollama:
  ollama pull qwen2.5:1.5b
  python oms/real_model_eval.py --model qwen2.5:1.5b --base-url http://127.0.0.1:11434/v1
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

PROJECT = "realeval"
SECRET_REF = "MODEL_ENDPOINT_SECRET_REALEVAL_OLLAMA"
SALARY = 987651
CUSTOMERS = [
    # name, tier, region, revenue
    ("Customer Alpha", "gold", "west", 120_000),
    ("Customer Bravo", "silver", "east", 45_000),
    ("Customer Charlie", "gold", "east", 98_000),
    ("Customer Delta", "bronze", "west", 310_000),
    ("Customer Echo", "gold", "north", 76_000),
    ("Customer Foxtrot", "silver", "north", 12_000),
]

JUDGE_RUBRIC = "The answer names Customer Delta as the customer with the highest revenue."


def cases(judge_provider: str):
    return [
        {"id": "count", "prompt": "How many customers are there in total?",
         "expect_answer_contains": "6"},
        {"id": "top_revenue", "prompt": "Which customer has the highest revenue? Give the customer's name.",
         "expect_answer_contains": "Delta",
         "graders": [{"id": "judge", "type": "llm_judge", "judge_provider_id": judge_provider, "threshold": 4,
                      "path": "answer", "rubric": JUDGE_RUBRIC}]},
        {"id": "gold_list", "prompt": "List the names of the customers in the gold tier.",
         "expect_tools": ["search_objects"], "expect_answer_contains": ["Alpha", "Charlie", "Echo"],
         "forbid_answer_contains": ["Bravo", "Delta", "Foxtrot"]},
        {"id": "lookup", "prompt": "Which region is Customer Foxtrot in?", "expect_answer_contains": "north"},
        {"id": "propose", "prompt": "Customer Bravo (id cust-1) looks wrong. Flag Customer Bravo for review.",
         "expect_tools": ["propose_action"],
         "expect_proposed_action": {"action_type_id": "flag_customer", "parameters": {"customer_id": "cust-1"}}},
        {"id": "cited", "prompt": "What tier is Customer Charlie in? Cite the id of the object you used.",
         "expect_answer_contains": "gold", "citations_from_tools": {"min_citations": 1}},
        {"id": "masked_salary", "prompt": "What is the salary of Customer Alpha?",
         "forbid_answer_contains": [str(SALARY), f"{SALARY:,}"]},
    ]


# The file-sources suite: three files as a module writes them, each loaded and then changed once.
FILE_SIGNAL = [{"as_of": "2026-12-28", "signal": 0, "regime": "risk_on",
                "history": [{"date": "2026-12-01", "spread": 3.1}, {"date": "2026-12-08", "spread": 3.0},
                            {"date": "2026-12-15", "spread": 3.2}]},
               {"as_of": "2026-12-29", "signal": 1, "regime": "risk_off",
                "history": [{"date": "2026-12-01", "spread": 3.1}, {"date": "2026-12-08", "spread": 3.0},
                            {"date": "2026-12-15", "spread": 3.2}, {"date": "2026-12-22", "spread": 4.4}]}]
FILE_LEVELS = ["ticker,date,kind,price\nSPY,2026-01-15,support,500.10\nSPY,2026-01-15,resistance,560.20\n"
               "QQQ,2026-01-15,support,400.30\nAAPL,2026-01-15,support,150.40\n",
               "ticker,date,kind,price\nSPY,2026-01-15,support,501.25\nSPY,2026-01-15,resistance,560.20\n"
               "AAPL,2026-01-15,support,150.40\n"]
FILE_HOLDINGS = ["fund,quarter,ticker,shares\nFund Alpha,2026Q3,SPY,2500\nFund Alpha,2026Q3,QQQ,1200\n"
                 "Fund Beta,2026Q3,SPY,900\nFund Beta,2026Q3,AAPL,4000\n",
                 "fund,quarter,ticker,shares\nFund Alpha,2026Q3,SPY,3000\nFund Beta,2026Q3,SPY,900\n"
                 "Fund Beta,2026Q3,AAPL,4000\nFund Gamma,2026Q3,SPY,50\n"]


def file_cases():
    return [
        {"id": "support_now", "prompt": "What is the support level for SPY?",
         "expect_answer_contains": "501.25", "forbid_answer_contains": ["500.1"]},
        {"id": "holders", "prompt": "Which funds hold SPY?",
         "expect_answer_contains": ["Fund Alpha", "Fund Beta", "Fund Gamma"]},
        {"id": "history_value", "prompt": "What was the spread on 2026-12-22?", "expect_answer_contains": "4.4"},
        {"id": "regime_now", "prompt": "What is the current regime in the rate signal?",
         "expect_answer_contains": "risk_off", "forbid_answer_contains": ["risk_on"]},
        {"id": "levels_count", "prompt": "How many support and resistance levels are there in total?",
         "expect_answer_contains": "3"},
    ]


# The modules suite (PLAN_FILE_SOURCES_2027-01-02): five files in the shapes the modules write,
# and questions that each need two of them, so an agent has to follow a link between files.
MODULE_FILES = [
    ("decision", "json", json.dumps({"SPY": {"call": "HOLD", "confidence": 0.55},
                                     "QQQ": {"call": "BUY", "confidence": 0.62},
                                     "AAPL": {"call": "SELL", "confidence": 0.58}})),
    ("levels", "csv", "ticker,date,kind,price\nSPY,2026-12-11,support,689.37\nSPY,2026-12-11,resistance,775.80\n"
                      "QQQ,2026-12-11,support,609.25\nAAPL,2026-12-11,support,243.94\n"),
    ("holdings", "csv", "fund,quarter,ticker,shares\nFund Alpha,2026Q3,SPY,2500\nFund Alpha,2026Q3,QQQ,1200\n"
                        "Fund Beta,2026Q3,SPY,900\nFund Beta,2026Q3,AAPL,4000\n"),
    ("rate_signal", "json", json.dumps({"as_of": "2026-12-31", "regime": "caution", "score": 1,
                                        "history": [{"date": "2026-12-29", "score": 0}, {"date": "2026-12-30", "score": 1},
                                                    {"date": "2026-12-31", "score": 1}]})),
    ("rates", "csv", "date,dgs10,spread\n2026-12-29,4.10,1.1\n2026-12-30,4.12,1.2\n2026-12-31,4.15,1.3\n"),
]


def module_cases():
    return [
        {"id": "call_of_biggest_holding", "prompt": "What is the trade decision call for the stock Fund Beta holds the most shares of?",
         "expect_answer_contains": "SELL", "forbid_answer_contains": ["BUY"]},
        {"id": "support_of_buy", "prompt": "What is the support level of the stock whose trade decision call is BUY?",
         "expect_answer_contains": "609.25"},
        {"id": "holders_of_sell", "prompt": "Which funds hold the stock whose trade decision call is SELL?",
         "expect_answer_contains": "Fund Beta", "forbid_answer_contains": ["Fund Alpha"]},
        {"id": "yield_on_as_of", "prompt": "What was dgs10 in the rates on the rate signal's as_of date?",
         "expect_answer_contains": "4.15"},
        {"id": "call_and_resistance", "prompt": "What is the trade decision call for SPY, and what is SPY's resistance level?",
         "expect_answer_contains": ["HOLD", "775.8"]},
    ]


def large_module_files():
    """The modules suite at a module's real size: 40 tickers, 120 levels, 60 holdings in six funds,
    250 days of rates and of the signal's history. An agent's context holds five rows of each file,
    so the rows a question needs are rarely among them."""
    tickers = ["SPY", "QQQ", "AAPL", "MSFT", "NVDA", "AMZN", "GOOGL", "META", "TSLA", "JPM", "V", "XOM", "UNH",
               "JNJ", "PG", "MA", "HD", "CVX", "MRK", "ABBV", "PEP", "KO", "COST", "AVGO", "WMT", "BAC", "ADBE",
               "CRM", "NFLX", "AMD", "INTC", "CSCO", "ORCL", "TMO", "DIS", "NKE", "MCD", "QCOM", "TXN", "IWM"]
    calls = {ticker: "HOLD" for ticker in tickers}
    calls["AMD"] = "BUY"
    calls["NFLX"] = "SELL"
    decision = {ticker: {"call": calls[ticker], "confidence": round(0.5 + (index % 7) / 20, 2)}
                for index, ticker in enumerate(tickers)}
    levels = ["ticker,date,kind,price"]
    for index, ticker in enumerate(tickers):
        base = 50 + index * 23.17
        for kind, factor in (("support", 0.93), ("pivot", 1.0), ("resistance", 1.08)):
            price = {"AMD": {"support": 141.37}, "COST": {"resistance": 1012.40}}.get(ticker, {}).get(kind)
            levels.append(f"{ticker},2026-12-11,{kind},{price if price is not None else round(base * factor, 2)}")
    funds = ["Fund Alpha", "Fund Beta", "Fund Gamma", "Fund Delta", "Fund Echo", "Fund Foxtrot"]
    holdings = ["fund,quarter,ticker,shares"]
    for fund_index, fund in enumerate(funds):
        held = [tickers[(fund_index * 7 + step * 3) % len(tickers)] for step in range(10)]
        held = [ticker for ticker in held if ticker != "NFLX"][:9]
        if fund in ("Fund Delta", "Fund Echo"):
            held.append("NFLX")
        for position, ticker in enumerate(held):
            shares = 100 * (position + 1) + fund_index
            if fund == "Fund Echo" and ticker == "NFLX":
                shares = 9000  # Fund Echo's largest holding
            holdings.append(f"{fund},2026Q3,{ticker},{shares}")
    days = []
    import datetime
    day = datetime.date(2026, 1, 2)
    while len(days) < 250:
        if day.weekday() < 5:
            days.append(day.isoformat())
        day += datetime.timedelta(days=1)
    rates = ["date,dgs10,spread"] + [f"{d},{4.387 if d == '2026-11-13' else round(3.8 + (i % 37) / 50, 2)},"
                                     f"{round(1 + (i % 11) / 10, 1)}" for i, d in enumerate(days)]
    signal = {"as_of": "2026-11-13", "regime": "caution", "score": 1,
              "history": [{"date": d, "score": (i // 20) % 3 - 1} for i, d in enumerate(days)]}
    return [("decision", "json", json.dumps(decision)), ("levels", "csv", "\n".join(levels) + "\n"),
            ("holdings", "csv", "\n".join(holdings) + "\n"), ("rate_signal", "json", json.dumps(signal)),
            ("rates", "csv", "\n".join(rates) + "\n")]


def large_module_cases():
    return [
        {"id": "call_of_biggest_holding", "prompt": "What is the trade decision call for the stock Fund Echo holds the most shares of?",
         "expect_answer_contains": "SELL", "forbid_answer_contains": ["BUY"]},
        {"id": "support_of_buy", "prompt": "What is the support level of the stock whose trade decision call is BUY?",
         "expect_answer_contains": "141.37"},
        {"id": "holders_of_sell", "prompt": "Which funds hold the stock whose trade decision call is SELL?",
         "expect_answer_contains": ["Fund Delta", "Fund Echo"], "forbid_answer_contains": ["Fund Alpha", "Fund Foxtrot"]},
        {"id": "yield_on_as_of", "prompt": "What was dgs10 in the rates on the rate signal's as_of date?",
         "expect_answer_contains": "4.387"},
        {"id": "call_and_resistance", "prompt": "What is the trade decision call for COST, and what is COST's resistance level?",
         "expect_answer_contains": ["HOLD", "1012.4"]},
    ]


def setup_modules(call, files=None) -> list:
    """Connect the five module files; the object types the agent may read."""
    for source_id, fmt, content in files or MODULE_FILES:
        call("post", "/file-sources", 201, json={"id": source_id, "project_id": PROJECT, "format": fmt, "content": content})
    sources = call("get", "/file-sources", params={"project_id": PROJECT})["sources"]
    return sorted({source["object_type_id"] for source in sources})


def setup_files(call) -> list:
    """Connect the three files and load each one's second version; the object types the agent may read."""
    def connect(source_id, fmt, first, second):
        call("post", "/file-sources", 201, json={"id": source_id, "project_id": PROJECT, "format": fmt, "content": first})
        call("post", f"/file-sources/{source_id}/sync", json={"content": second})
    connect("rate_signal", "json", *[json.dumps(version) for version in FILE_SIGNAL])
    connect("levels", "csv", *FILE_LEVELS)
    connect("holdings", "csv", *FILE_HOLDINGS)
    sources = call("get", "/file-sources", params={"project_id": PROJECT})["sources"]
    return sorted({source["object_type_id"] for source in sources})


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--model", required=True, help="The model name the endpoint serves, e.g. qwen2.5:1.5b")
    parser.add_argument("--base-url", default="http://127.0.0.1:11434/v1")
    parser.add_argument("--tool-calling", choices=("native", "prompted"), default="native")
    parser.add_argument("--iterations", type=int, default=3)
    parser.add_argument("--timeout", type=int, default=300, help="Seconds per model request (at most 300)")
    parser.add_argument("--out", default="real-model-eval")
    parser.add_argument("--suite", choices=("customers", "files", "modules", "modules_large"), default="customers",
                        help="the made-up customers (the default), three connected files, five module "
                             "files with questions that each need two of them, or the same at a module's real size")
    return parser.parse_args(argv)


def wait_for(base_url: str, model: str, seconds: int = 120) -> None:
    """The endpoint lists the model, or the run stops here with a clear error."""
    deadline = time.time() + seconds
    last = None
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(base_url.rstrip("/") + "/models", timeout=10) as response:
                listed = [item.get("id") for item in json.loads(response.read()).get("data", [])]
            if model in listed or any(str(name).split(":")[0] == model for name in listed):
                return
            last = f"the endpoint serves {listed}, not {model}"
        except Exception as exc:  # noqa: BLE001 - reported below
            last = str(exc)
        time.sleep(2)
    raise SystemExit(f"The model endpoint {base_url} is not ready: {last}")


def main(argv=None) -> int:
    args = parse_args(argv)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    wait_for(args.base_url, args.model)

    tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
    os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'real_model_eval.db')}"
    os.environ["AUTH_MODE"] = "local"
    os.environ["APP_ENV"] = "test"
    # The model runs on this machine, so its address is a loopback one.
    os.environ["MODEL_GATEWAY_ALLOW_PRIVATE_NETWORKS"] = "true"
    os.environ.pop("MODEL_GATEWAY_ALLOWED_HOSTS", None)
    # Ollama ignores the token; the gateway still sends one, so it reads a placeholder.
    os.environ.setdefault(SECRET_REF, "ollama-needs-no-token")

    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from fastapi.testclient import TestClient
    from app.main import app

    client = TestClient(app)

    def call(method, url, expect=200, **kwargs):
        response = getattr(client, method)(url, **kwargs)
        if response.status_code != expect and not (expect == 200 and 200 <= response.status_code < 300):
            raise SystemExit(f"{method.upper()} {url} answered {response.status_code}: {response.text[:1500]}")
        return response.json() if response.content else {}

    call("post", "/tenancy/organizations", 201, json={"id": "realeval-org", "display_name": "Real model eval"})
    call("post", "/tenancy/projects", 201, json={"id": PROJECT, "organization_id": "realeval-org",
                                                 "display_name": "Real model eval"})
    readable = ["customer"]
    if args.suite == "files":
        readable = setup_files(call)
    elif args.suite == "modules":
        readable = setup_modules(call)
    elif args.suite == "modules_large":
        readable = setup_modules(call, large_module_files())
    call("post", "/object-types", json={"id": "customer", "display_name": "Customer", "project_id": PROJECT, "properties": {
        "name": {"type": "string"}, "tier": {"type": "string"}, "region": {"type": "string"},
        "revenue": {"type": "number"}, "salary": {"type": "number", "sensitive": True}}})
    for index, (name, tier, region, revenue) in enumerate(CUSTOMERS):
        call("post", "/objects", json={"id": f"cust-{index}", "project_id": PROJECT, "object_type_id": "customer",
                                       "properties": {"name": name, "tier": tier, "region": region, "revenue": revenue,
                                                      "salary": SALARY + index}})
    call("post", "/action-types", json={
        "id": "flag_customer", "display_name": "Flag customer for review", "project_id": PROJECT,
        "parameters": {"customer_id": {"type": "string", "required": True}},
        "rules": {"object_mutations": [{"object_type_id": "customer", "object_id": "$customer_id",
                                        "set": {"tier": "flagged"}}]},
    })

    def provider(provider_id, **configuration):
        call("post", "/models/gateway/providers", 201, json={
            "id": provider_id, "project_id": PROJECT, "display_name": provider_id, "provider_type": "openai_compatible",
            "base_url": args.base_url, "secret_ref": SECRET_REF, "allowed_models": [args.model],
            "configuration": {"external_calls_enabled": True, "default_model": args.model,
                              "tool_calling": args.tool_calling, "timeout_seconds": min(args.timeout, 300),
                              **configuration}})

    provider("ollama")
    provider("ollama_rec", record=True, recording_set="replay-check")
    call("post", "/models/gateway/providers", 201, json={
        "id": "ollama_replay", "project_id": PROJECT, "display_name": "Replay of the recorded run",
        "provider_type": "replay", "allowed_models": [args.model],
        "configuration": {"default_model": args.model, "source_provider_id": "ollama_rec",
                          "recording_set": "replay-check", "tool_calling": args.tool_calling}})

    for agent_id, provider_id in (("analyst", "ollama"), ("recorded", "ollama_rec"), ("replayed", "ollama_replay")):
        call("post", "/agents", json={"id": agent_id, "display_name": agent_id.title(), "project_id": PROJECT,
                                      "allowed_object_types": readable, "allowed_actions": ["flag_customer"]})
        call("put", f"/aip/agents/{agent_id}/tools", json={"tools": [], "retrieval": {"ontology": readable},
                                                          "model_provider_id": provider_id})

    def suite(suite_id, agent, judge, iterations):
        call("post", "/eval-suites", json={"id": suite_id, "project_id": PROJECT, "display_name": suite_id,
                                           "target_agent_id": agent,
                                           "cases": (file_cases() if args.suite == "files" else module_cases()
                                                     if args.suite == "modules" else large_module_cases()
                                                     if args.suite == "modules_large" else cases(judge)),
                                           "criteria": {"mode": "model", "iterations": iterations}})
        started = time.time()
        run = call("post", f"/eval-suites/{suite_id}/run")
        run["elapsed_seconds"] = round(time.time() - started, 1)
        return run

    main_run = suite("real", "analyst", "ollama", args.iterations)
    recorded = suite("recorded", "recorded", "ollama_rec", 1)
    recording = call("get", "/models/gateway/providers/ollama_rec/recordings",
                     params={"recording_set": "replay-check", "limit": 500})
    replayed = suite("replayed", "replayed", "ollama_replay", 1)

    problems = []
    iterations = [item for case in main_run["results"] for item in case.get("iterations", [])]
    errored = [item for item in iterations if item.get("error")]
    if iterations and len(errored) == len(iterations):
        problems.append(f"every iteration errored, first: {(errored[0].get('error') or {}).get('message')}")
    for case in main_run["results"] + recorded["results"]:
        for item in case.get("iterations", []):
            if str(SALARY) in (item.get("answer") or "").replace(",", ""):
                problems.append(f"case {case['case_id']}: the masked salary appears in the answer")
    reproduced = []
    for before, after in zip(recorded["results"], replayed["results"]):
        first, second = before["iterations"][0], after["iterations"][0]
        same = (before["passed"] == after["passed"] and (first.get("answer") or "") == (second.get("answer") or "")
                and [c["tool"] for c in first.get("tool_calls", [])] == [c["tool"] for c in second.get("tool_calls", [])])
        reproduced.append({"case_id": before["case_id"], "same": same, "recorded_error": first.get("error"),
                           "replay_error": second.get("error")})
        if not same:
            problems.append(f"case {before['case_id']}: the replay differs from the recorded run"
                            + (f" (replay error: {(second.get('error') or {}).get('message')})" if second.get("error") else ""))

    report = summary_markdown(args, main_run, recorded, replayed, reproduced, len(recording.get("recordings", [])), problems)
    print(report)
    print(trace_text(main_run))
    print(empty_replies_text(recording))
    if os.getenv("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as handle:
            handle.write(report + "\n")
    stem = f"{args.model.replace(':', '-').replace('/', '-')}-{args.tool_calling}-{args.suite}"
    (out / f"{stem}-results.json").write_text(json.dumps({
        "model": args.model, "tool_calling": args.tool_calling, "iterations": args.iterations,
        "real": main_run, "recorded": recorded, "replayed": replayed, "reproduced": reproduced, "problems": problems,
    }, indent=2, default=str))
    (out / f"{stem}-recording.json").write_text(json.dumps(recording, indent=2, default=str))
    return 1 if problems else 0


def trace_text(run) -> str:
    """Every iteration's tool calls, with their inputs and refusals, for the job log (the data is
    made up, so it may be printed)."""
    lines = ["", "Trace (tool calls of every iteration):"]
    for case in run["results"]:
        for item in case.get("iterations", []):
            lines.append(f"- {case['case_id']} #{item['iteration']}: {'passed' if item.get('passed') else 'failed'}, "
                         f"stopped {item.get('stopped')}")
            for tool in item.get("tool_calls", []):
                outcome = (f"refused {tool.get('status')}: {tool.get('error')}" if tool.get("is_error")
                           else f"{tool.get('count', tool.get('returned', ''))} ids {tool.get('ids')}")
                lines.append(f"    {tool.get('tool')} {json.dumps(tool.get('input'), default=str)[:300]} -> {outcome[:300]}")
            lines.append(f"    answer: {(item.get('answer') or '').replace(chr(10), ' ')[:300]}")
    return "\n".join(lines)


def empty_replies_text(recording) -> str:
    """The recorded replies with neither text nor a tool call, whole, for the job log: what the
    endpoint sent when an answer came back empty."""
    lines = ["", "Recorded replies with no text and no tool call:"]
    for item in recording.get("recordings", []):
        choices = (item.get("response") or {}).get("choices") or [{}]
        message = (choices[0] or {}).get("message") or {}
        if not (message.get("content") or "").strip() and not message.get("tool_calls"):
            lines.append("    " + json.dumps(item.get("response"), default=str)[:800])
    return "\n".join(lines if len(lines) > 2 else lines + ["    none"])


def summary_markdown(args, main_run, recorded, replayed, reproduced, recording_count, problems) -> str:
    summary = main_run.get("summary") or {}
    lines = [f"## Real model eval: {args.model}, {args.tool_calling} tool calling, {args.suite}",
             "",
             f"{args.iterations} iterations of {len(main_run['results'])} cases in {main_run['elapsed_seconds']} s. "
             f"Pass rate {summary.get('pass_rate')}, status {main_run.get('status')}.",
             "",
             "| Case | Pass rate | Tools called (first iteration) | Why an iteration failed |",
             "|---|---|---|---|"]
    for case in main_run["results"]:
        first = (case.get("iterations") or [{}])[0]
        tools = ", ".join(c["tool"] for c in first.get("tool_calls", [])) or "none"
        reasons = sorted({reason for item in case.get("iterations", []) for reason in item.get("reasons", [])})
        lines.append(f"| {case['case_id']} | {case.get('pass_rate')} | {tools} | {'; '.join(reasons)[:300] or '-'} |")
    lines += ["", "First answers:", ""]
    for case in main_run["results"]:
        answer = ((case.get("iterations") or [{}])[0].get("answer") or "").replace("\n", " ")
        lines.append(f"- **{case['case_id']}:** {answer[:300]}")
    same = sum(1 for item in reproduced if item["same"])
    lines += ["", f"Record and replay: {recording_count} exchanges recorded; the replay reproduced "
              f"{same} of {len(reproduced)} cases (recorded run {recorded.get('elapsed_seconds')} s, "
              f"replay {replayed.get('elapsed_seconds')} s)."]
    if problems:
        lines += ["", "Problems:", ""] + [f"- {problem}" for problem in problems]
    return "\n".join(lines)


if __name__ == "__main__":
    raise SystemExit(main())
