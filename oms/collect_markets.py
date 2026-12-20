"""Daily collection. Run without arguments for the complete universe."""
import asyncio
import json
import logging
import os
import sys
import time
from pathlib import Path

from app.financial_market import fetch_market as market
from app.market_archive import COMPANIES, collect, summarize
from app import market_ops as ops, market_graph
from app.market_backup import backup, digest


async def main(symbols, kind="manual", delay=15):
    symbols = list(dict.fromkeys(symbols))
    with ops.exclusive() as db:
        if kind == "retry":
            eligible = {row["symbol"] for row in ops.current(db) if row["issues"]
                        or (db.execute("SELECT max(day) FROM closes WHERE symbol=?", (row["symbol"],)).fetchone()[0] or 0)
                        < ops.session(int(time.time())//ops.DAY-1)}
            if not set(symbols) <= eligible:
                raise ValueError("Already recovered")
        run_id = ops.start(db, symbols, kind)
        state, error, saved = "failed", None, None
        started = time.monotonic()
        stage = "start"

        def checkpoint(name):
            nonlocal stage
            stage = name
            with db:
                db.execute("INSERT OR REPLACE INTO run_progress VALUES (?,?,?)",
                           (run_id, stage, int(time.time())))
            logging.info("run=%d db=%s stage=%s elapsed=%.2fs", run_id, ops.path().resolve(),
                         stage, time.monotonic()-started)

        try:
            checkpoint("collection")
            failed = await refresh_all(db, run_id, symbols, delay)
            checkpoint("freeze")
            model = Path(os.getenv("FINBERT_DIR", "")) / "model_quantized.onnx"
            identity = digest(model) if model.is_file() else None
            for symbol in symbols:
                if symbol not in failed:
                    ops.freeze(db, symbol, identity)
            checkpoint("graph")
            market_graph.sync(db, symbols)
            checkpoint("summary")
            await asyncio.to_thread(summarize)
            if kind == "scheduled" and os.getenv("MARKET_TRAIN") == "1":
                checkpoint("training")
                sys.path.append(str(ops.path().parent/"forecast-libs"))
                from train_forecasts import run as train
                train(db)
            checkpoint("commit")
            logging.info("run=%d processed=%d incomplete=%s", run_id, len(symbols), failed)
            state = "partial" if failed else "complete"
        except Exception as exc:
            db.rollback()
            error = f"{stage}: {type(exc).__name__}"
            logging.exception("run=%d failed at %s", run_id, stage)
        if kind != "retry":
            try:
                checkpoint("backup")
                saved = backup(ops.path()).name
            except Exception as exc:
                logging.exception("run=%d backup failed", run_id)
                state = "failed"
                error = (error + ", " if error else "") + f"backup: {type(exc).__name__}"
        with db:
            db.execute("UPDATE runs SET state=?,finished=?,backup=?,error=? WHERE id=?",
                       (state, int(time.time()), saved, error, run_id))
            db.execute("UPDATE run_progress SET stage=?,heartbeat=? WHERE run=?",
                       ("finished" if not error else "failed", int(time.time()), run_id))
        code = int(state != "complete")
        logging.info("run=%d state=%s backup=%s elapsed=%.2fs exit=%d", run_id, state,
                     saved, time.monotonic()-started, code)
        return code


async def refresh_all(db, run, symbols, delay):
    limit = asyncio.Semaphore(3)
    file = ops.path().with_suffix(".actions.json")
    actions = json.loads(file.read_text()) if file.exists() else {}

    async def refresh(symbol, attempt):
        async with limit:
            try:
                snapshot = await market(symbol, collecting=True)
                inserted = collect(snapshot)
                if snapshot.get("quote") and snapshot.get("splits"):
                    bars, events = actions.get(symbol) or [{},{}]
                    bars.update({str(int(t//ops.DAY)):v for t,v in snapshot["quote"]["points"]})
                    events.update(snapshot["splits"])
                    actions[symbol] = [bars, events]
            except Exception:
                logging.exception("%s collection failed", symbol)
                snapshot, inserted = {}, (0, 0)
            return ops.record(db, run, symbol, attempt, snapshot, inserted)

    failed = symbols
    for attempt in (1, 2):
        if not failed:
            break
        if attempt > 1:
            await asyncio.sleep(delay)
        results = await asyncio.gather(*(refresh(s, attempt) for s in failed))
        failed = [s for s, ok in zip(failed, results) if not ok]
    if actions:
        temp = file.with_suffix(".tmp")
        temp.write_text(json.dumps(actions))
        temp.replace(file)
    return failed


if __name__ == "__main__":
    selected = sys.argv[1:] or list(COMPANIES)
    if set(selected) - COMPANIES.keys():
        raise SystemExit("Unsupported ticker")
    path = Path(os.environ["MARKET_DB"])
    path.parent.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(filename=path.with_suffix(".log"), level=logging.INFO,
                        format="%(asctime)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    sys.exit(asyncio.run(main(selected, "scheduled" if os.getenv("MARKET_SCHEDULED") else "manual")))
