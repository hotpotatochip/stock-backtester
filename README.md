# Stock Strategy Backtester

How much of a stock's return comes during market hours? This repository contains two Python experiments with separate datasets and entry points.

## [Trading sessions](./US%20vs.%20China%20Stocks%20comparison)

Compare buy-and-hold, open-to-close, close-to-next-open and open-to-next-close strategies on adjusted price data. Run from the repository root with Python 3.11 or later.

```bash
cd "US vs. China Stocks comparison"
python -m pip install -r requirements.txt
python backtest.py NVDA
```

The first run downloads prices with yfinance and writes an Excel workbook. Repeat with `--offline` to use the SQLite cache or `--refresh` to request fresh prices.

**Validation** — Compounding the intraday and overnight growth factors should reproduce buy-and-hold wealth to within one cent. This check catches timing and adjustment errors.

## [Monthly momentum](./12%20month%20momentum%20factor)

This experiment ranks stocks by trailing 12-month returns and rebalances monthly. The [experiment notes](./12%20month%20momentum%20factor/README.md) cover data collection, testing and HTML report generation.
