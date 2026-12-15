"""Daily collection. Run without arguments for the complete universe."""
import asyncio
import logging
import os
import sys
from pathlib import Path

from app.financial_market import market
from app.market_archive import COMPANIES, collect, summarize


async def main(symbols):
    os.environ["MARKET_NEWS_HISTORY"] = "1"
    limit = asyncio.Semaphore(3)

    async def refresh(symbol):
        async with limit:
            try:
                from app.financial_market import CACHE
                CACHE.pop(symbol, None)
                snapshot = await market(symbol)
                collect(snapshot)
                prices = len((snapshot["quote"] or {}).get("points", []))
                news = len(snapshot["stories"] or []) + len(snapshot.get("archive") or [])
                logging.info("%s prices=%d news=%d", symbol, prices, news)
                return bool(prices and news and not snapshot.get("finbert_unavailable"))
            except Exception:
                logging.exception("%s collection failed", symbol)
                return False

    failed = list(symbols)
    for delay in (0, 15):
        if not failed:
            break
        await asyncio.sleep(delay)
        results = await asyncio.gather(*(refresh(s) for s in failed))
        failed = [s for s, ok in zip(failed, results) if not ok]
    summarize()
    logging.info("Finished %d symbols. Incomplete: %s", len(symbols), failed)
    return int(bool(failed))


if __name__ == "__main__":
    selected = sys.argv[1:] or list(COMPANIES)
    if set(selected) - COMPANIES.keys():
        raise SystemExit("Unsupported ticker")
    path = Path(os.environ["MARKET_DB"])
    path.parent.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(filename=path.with_suffix(".log"), level=logging.INFO,
                        format="%(asctime)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    sys.exit(asyncio.run(main(selected)))
