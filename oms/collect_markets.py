"""Run once per scheduled collection. Uses the public feed adapter only."""
import asyncio
import os
from app.financial_market import market
from app.market_archive import FILINGS, collect, report


async def main():
    os.environ["MARKET_NEWS_HISTORY"] = "1"
    for symbol in FILINGS:
        snapshot = await market(symbol)
        if not snapshot["quote"] and not snapshot["stories"] and not snapshot.get("archive"):
            print(symbol, "all feeds unavailable")
            continue
        collect(snapshot)
        data = report(symbol)
        print(symbol, data["count"], data["closes"], len(data["backfill"]["folds"]),
              data["backfill"]["hits"], data["backfill"]["majority"], flush=True)


if __name__ == "__main__":
    asyncio.run(main())
