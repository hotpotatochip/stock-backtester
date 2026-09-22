# Monthly 12-month momentum backtest

Run `./run.ps1` from PowerShell in this folder to reproduce the cached experiment
and open `reports/report.html`. Run `./run.ps1 -Refresh` to download fresh data.
The launcher uses a temporary Python working directory and copies the completed
data and reports here because Python writes to Documents failed on this PC.
It installs missing requirements only when needed. No account is required.

On a normal Python installation, the equivalent commands are:

```powershell
python -m pip install -r requirements.txt
python download_data.py
python backtest.py --allow-incomplete
python -m unittest discover -p "test_*.py" -v
```

## Important interpretation

**This is an approximate free-data experiment, not a survivorship-bias-free result.**
Membership comes from a community reconstruction. Yahoo lacks numerous removed,
renamed and delisted stocks. The download audit marks all ticker identities as
unverified; ticker reuse and successor-company histories remain a risk even for
successfully downloaded symbols. Do not use these numbers as proof of factor alpha.

The script uses the S&P 500 membership snapshot dated on or before each signal,
never today's list for all years. For repeated snapshot dates, it takes the last
row in original source order. This explicit convention does not establish that
the source's effective dates are correct. Raw membership is preserved unchanged.
Only share-class punctuation is translated (for example BRK.B to BRK-B).
It does not guess mappings between renamed or acquired companies.

Missing history excludes a stock **before ranking** and is written to
`reports/exclusions.csv`. This changes the available universe and can bias the
test. There is no filter based on whether a stock survives until 2026.
All required trailing daily prices must be present; newer IPOs need a full year.

If a held price becomes unavailable, the default `--missing-policy stale` keeps
its last quote until a fresh quote arrives or the next rebalance sells it at that
stale quote. This is an accounting approximation, not a real executable exit.
Every such event is logged. `--missing-policy error` stops instead;
`--missing-policy zero` writes off the position at its first missing held quote
as a stress scenario, not as an estimate of actual loss. Available selections
are reweighted if a selected name lacks an execution-day quote; no replacement
from lower ranks is selected using execution-day information.

## Agreed strategy

- Main period: January 2006 through December 2025. 2026 YTD is separate.
- Download from December 2004 for the first December 2005 signal's warmup.
- Each month-end: total-return proxy `adjusted_close[t] / adjusted_close[t-12 months] - 1`.
  The latest month is **included**. Example: December 2004 close to December 2005 close
  determines January 2006 holdings.
- Rank eligible historical members by descending return; break ties by ticker.
- Select `ceil(eligible_count * 0.10)` stocks.
- For selected returns, `score = (return - minimum) / (maximum - minimum)`.
- `weight = score / sum(scores)`. The lowest selected stock gets zero weight.
  If all selected returns are identical, assign equal weights.
- The equal-weight comparison includes all selected stocks, including the one
  with zero weight in the momentum portfolio. This matches the agreed convention.
- Form signals after the last trading session of each month. Trade at the next
  trading session's close; existing holdings earn returns until that execution.
- Start at $100,000; fractional shares; fully invested after execution; no
  leverage, shorting or weight cap; no taxes or deposits. Weights drift between trades.
- Net versions charge 0.1% of dollars bought plus dollars sold. The engine solves
  post-cost portfolio equity so costs and target holdings are self-financing.
- Gross versions independently track identical target rules with zero costs.
- SPY and QQQ enter at the same first execution close and are then held. Their
  prices include dividend adjustments and embedded fund expenses; no extra
  benchmark entry/exit fee or strategy management fee is imposed.
- No terminal liquidation: final holdings are marked to market.

Adjusted prices are synthetic total-return units; they approximate immediate
dividend reinvestment, not literal historical cash/share bookkeeping.

## Outputs and metrics

`reports/report.html` is an interactive, offline report with bundled chart code:
equity, drawdown, annual returns, data coverage and concentration. Hover, zoom,
and legend toggles are available. Its tables include:

- Total return, CAGR, ending equity, annualized volatility, Sharpe and Sortino.
- Maximum drawdown, peak/trough/recovery dates, peak-to-recovery calendar days,
  longest underwater trading sessions, and Calmar ratio.
- SPY-relative beta, annualized regression alpha, tracking error and information ratio.
- Positive-month fraction, best/worst month, historical daily 95% VaR and CVaR.
- Annual two-way turnover, cumulative dollar costs, largest rebalance weight.

Sharpe uses daily excess returns and 252-session annualization. FRED DTB3 is a
discount-basis Treasury-bill quote. The script converts it using a 91-day bill
approximation and accrues over calendar-day gaps, using observations strictly
before the previous valuation date. It is a cash-rate proxy, not a realized
Treasury-bill total-return index. Sortino uses the same risk-free hurdle and all
days in its downside-deviation denominator. Alpha is a descriptive daily OLS
intercept against SPY, annualized by 252; no statistical significance is asserted.

2026 returns restart from the 2025 closing NAV, while ending dollar balances
continue the original investment. YTD CAGR/ratios are annualized partial-year
statistics. Drawdown recovery in each table is measured within that table's
period; the 2006-2025 table does not use later recovery dates.

CSV outputs retain daily NAV, annual returns, metrics, target selections, actual
rebalance holdings, trades, monthly coverage, exclusions and missing-price events.
`data/manifest.json` records URLs, parameters, retrieval time, library version,
and SHA-256 hashes of downloaded source and price files.

## Sources

- Membership: https://github.com/chinobing/historical_sp500_constituents
- Prices: https://ranaroussi.github.io/yfinance/
- Risk-free quote: https://fred.stlouisfed.org/series/DTB3

## Validation

Unit tests cover negative-return normalization, equal-score fallback, exact
transaction-cost accounting, execution timing, weight drift, missing held prices,
the 12-month window, future-data independence, and drawdown recovery.
