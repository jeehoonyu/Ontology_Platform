"""Fusion formulas that used to crash the request now come back as cell errors.

Each case below raised an uncaught exception (RecursionError, OverflowError,
a complex number or inf that JSON cannot carry) or exhausted memory before the
limits in fusion_ops. Ordinary sheets still compute the same values.
"""
import os, tempfile, time
_tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(_tmp.name, 't.db')}"
from fastapi import FastAPI                       # noqa: E402
from fastapi.testclient import TestClient         # noqa: E402
from app.database import Base, engine             # noqa: E402
from app import models, models_action             # noqa: E402,F401
from app import fusion_ops as M                   # noqa: E402

Base.metadata.create_all(bind=engine)
api = FastAPI(); api.include_router(M.router)
client = TestClient(api, raise_server_exceptions=False)
passed = 0


def check(cond, label):
    global passed
    assert cond, f"CHECK FAILED: {label}"
    passed += 1


def ev(cells):
    try:
        return M.evaluate_cells(cells)
    except BaseException as exc:  # noqa: BLE001 - the old engine raised here
        raise AssertionError(f"evaluate_cells raised {type(exc).__name__} for {list(cells)[:3]}") from None


# --- numbers that are not cell values ---------------------------------------
check(ev({"A1": "=POW(10,400)"})["A1"] == "#NUM!", "overflowing POW is #NUM!")
check(ev({"A1": "=POW(-8,0.5)"})["A1"] == "#NUM!", "complex POW is #NUM!")
check(ev({"A1": "=POW(0,-1)"})["A1"] == "#DIV/0!", "POW(0,-1) is #DIV/0!")
check(ev({"A1": "=IFERROR(POW(10,400),7)"})["A1"] == 7, "IFERROR catches #NUM!")
r = ev({"A1": "1e308", "A2": "=A1*10", "A3": "=A2+1"})
check(r["A2"] == "#NUM!" and r["A3"] == "#NUM!", "inf product is #NUM! and propagates")
check(ev({"A1": "nan"})["A1"] == "nan", "'nan' literal stays text")
check(ev({"A1": "1e999"})["A1"] == "1e999", "'1e999' literal stays text")
check(ev({"A1": "=POW(2,10)"})["A1"] == 1024, "ordinary POW unchanged")

# --- nesting ----------------------------------------------------------------
check(ev({"A1": "=" + "(" * 3000 + "1" + ")" * 3000})["A1"] == "#ERR!", "3000 nested parens is #ERR!")
check(ev({"A1": "=" + "-" * 5000 + "1"})["A1"] == "#ERR!", "5000 unary signs is #ERR!")
check(ev({"A1": "=" + "(" * 50 + "2" + ")" * 50})["A1"] == 2, "50 nested parens still work")
check(ev({"A1": "=" + "ABS(" * 40 + "-3" + ")" * 40})["A1"] == 3, "40 nested calls still work")

# --- long sums and running totals --------------------------------------------
check(ev({"A1": "=" + "+".join(["1"] * 2000)})["A1"] == 2000, "2000-term sum computes")
check(ev({"A1": "=" + "*".join(["1"] * 1500) + "*3"})["A1"] == 3, "1500-term product computes")
check(ev({"A1": "=10-1-1-1"})["A1"] == 7, "subtraction stays left-to-right")
check(ev({"A1": "=8/2/2"})["A1"] == 2, "division stays left-to-right")
check(ev({"A1": "=1+2*3-4/2"})["A1"] == 5, "precedence unchanged")
n = 3000
cells = {"A1": "1"}
cells.update({f"A{i}": f"=A{i - 1}+1" for i in range(2, n + 1)})
r = ev(cells)
check(r[f"A{n}"] == n, f"running total down {n} rows computes")
cells = {f"B{i}": "2" for i in range(1, 501)}
cells.update({"C1": "=SUM(B1:B500)", "C2": "=C1*2"})
r = ev(cells)
check(r["C1"] == 1000 and r["C2"] == 2000, "range dependencies settle first")

# --- cycles -------------------------------------------------------------------
r = ev({"A1": "=A2", "A2": "=A1"})
check(r["A1"] == "#CYCLE!" and r["A2"] == "#CYCLE!", "short cycle still #CYCLE!")
cells = {f"D{i}": f"=D{i + 1}+1" for i in range(1, n)}
cells[f"D{n}"] = "=D1"
r = ev(cells)
check(all(v == "#CYCLE!" for v in r.values()), f"{n}-cell cycle is #CYCLE! everywhere")
r = ev({"A1": "=IFERROR(A2,5)", "A2": "=A1+1"})
check(r["A1"] == 5, "IFERROR around a short cycle unchanged")

# --- range size ----------------------------------------------------------------
started = time.perf_counter()
r = ev({"A1": "5", "B1": "=SUM(A1:ZZZ9999999)"})
check(r["B1"] == "#REF!", "huge range is #REF!")
check(time.perf_counter() - started < 5, "huge range refused quickly")
cells = {f"E{i}": str(i) for i in range(1, 1001)}
cells["F1"] = "=SUM(E1:E1000)"
check(ev(cells)["F1"] == 500500, "1000-cell range still sums")
check(ev({"A1": "=AND(A2:A3)", "A2": "TRUE"})["A1"] == "FALSE", "AND over a range keeps empty cells")

# --- through the API: every case answers 200 ---------------------------------
for formula, expected in [("=POW(10,400)", "#NUM!"), ("=POW(-8,0.5)", "#NUM!"),
                          ("=" + "(" * 3000 + "1" + ")" * 3000, "#ERR!"),
                          ("=SUM(A2:ZZZ9999999)", "#REF!")]:
    resp = client.post("/fusion/formula/evaluate", json={"cells": {"A1": formula}})
    check(resp.status_code == 200, f"API answers 200 for {formula[:20]} (got {resp.status_code})")
    check(resp.json()["values"]["A1"] == expected, f"API value for {formula[:20]}")
resp = client.post("/fusion/formula/evaluate", json={"cells": {"A1": "1e308", "A2": "=A1*10"}})
check(resp.status_code == 200 and resp.json()["values"]["A2"] == "#NUM!", "API answers 200 for inf")

check("#NUM!" in M.ERROR_TOKENS, "#NUM! is an error token")
print(f"fusion formula limits: {passed} checks passed")
