"""Reusable, cache-first stock strategy backtester.

Examples:
    python3 backtest.py NVDA
    python3 backtest.py MU NVDA AAPL
    python3 backtest.py TSLA --refresh
    python3 backtest.py NVDA --offline
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
import sys
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd
import yfinance as yf


APP_VERSION = 1
DEFAULT_INVESTMENT = 10_000.0
DEFAULT_YEARS = 1
DEFAULT_CACHE_HOURS = 18.0
MARKET_TIMEZONE = ZoneInfo("America/New_York")
MARKET_CLOSE_BUFFER = time(16, 15)
TICKER_PATTERN = re.compile(r"^[A-Z0-9][A-Z0-9.^=-]{0,19}$")


@dataclass(frozen=True)
class BacktestRequest:
    ticker: str
    investment: float
    years: int
    cutoff_date: date
    output_path: Path

    @property
    def start_date(self) -> date:
        return (pd.Timestamp(self.cutoff_date) - pd.DateOffset(years=self.years)).date()

    @property
    def cache_key(self) -> str:
        return (
            f"v{APP_VERSION}|{self.ticker}|{self.years}|"
            f"{self.investment:.8f}|{self.cutoff_date.isoformat()}"
        )


def parse_arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
    description=(
        "Backtest buy-and-hold, open-to-close, close-to-next-open, and "
        "T+1-compatible open-to-next-close stock strategies."
    )
    )
    parser.add_argument("tickers", nargs="+", help="One or more ticker symbols, such as NVDA MU AAPL")
    parser.add_argument(
        "--investment",
        type=float,
        default=DEFAULT_INVESTMENT,
        help=f"Starting capital for each strategy (default: {DEFAULT_INVESTMENT:.0f})",
    )
    parser.add_argument(
        "--years",
        type=int,
        default=DEFAULT_YEARS,
        help=f"Calendar years of history (default: {DEFAULT_YEARS})",
    )
    parser.add_argument(
        "--cache-hours",
        type=float,
        default=DEFAULT_CACHE_HOURS,
        help=f"Reuse a generated workbook for this many hours (default: {DEFAULT_CACHE_HOURS:g})",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path(__file__).resolve().parent / "backtest_results",
        help="Folder containing every generated Excel workbook",
    )
    parser.add_argument(
        "--refresh",
        action="store_true",
        help="Ignore workbook freshness and refresh market data before rebuilding",
    )
    parser.add_argument(
        "--rebuild",
        action="store_true",
        help="Rebuild the workbook from cached prices without reusing its existing file",
    )
    parser.add_argument(
        "--offline",
        action="store_true",
        help="Never access the network; reuse the workbook or cached prices",
    )
    args = parser.parse_args()

    if args.refresh and args.offline:
        parser.error("--refresh and --offline cannot be used together")
    if args.investment <= 0:
        parser.error("--investment must be positive")
    if args.years <= 0:
        parser.error("--years must be positive")
    if args.cache_hours < 0:
        parser.error("--cache-hours cannot be negative")
    return args


def normalize_ticker(raw_ticker: str) -> str:
    ticker = raw_ticker.strip().upper()
    if not TICKER_PATTERN.fullmatch(ticker):
        raise ValueError(f"Unsupported ticker format: {raw_ticker!r}")
    return ticker


def latest_completed_market_cutoff(now_market: datetime | None = None) -> date:
    """Return the latest completed weekday in the market timezone.

    This deliberately handles weekends without introducing a separate exchange
    calendar dependency. Yahoo's returned bars remain the source of truth for
    exchange holidays.
    """
    if now_market is None:
        now_market = datetime.now(MARKET_TIMEZONE)
    elif now_market.tzinfo is None:
        raise ValueError("now_market must include timezone information")
    else:
        now_market = now_market.astimezone(MARKET_TIMEZONE)

    cutoff = now_market.date()
    if now_market.weekday() < 5 and now_market.time() < MARKET_CLOSE_BUFFER:
        cutoff -= timedelta(days=1)
    while cutoff.weekday() >= 5:
        cutoff -= timedelta(days=1)
    return cutoff


def investment_slug(investment: float) -> str:
    value = f"{investment:.2f}".rstrip("0").rstrip(".")
    return value.replace(".", "p")


def safe_identifier(value: str) -> str:
    """Return a filesystem- and Excel-table-safe identifier."""
    return re.sub(r"[^A-Z0-9_]", "_", value.upper())


def workbook_path(output_dir: Path, ticker: str, years: int, investment: float) -> Path:
    ticker_slug = safe_identifier(ticker)
    request_identity = f"{ticker}|{years}|{investment:.8f}"
    fingerprint = hashlib.sha256(request_identity.encode("utf-8")).hexdigest()[:10]
    return output_dir / (
        f"{ticker_slug}_{years}y_{investment_slug(investment)}_{fingerprint}_strategy.xlsx"
    )


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def parse_utc(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def is_recent(timestamp: str, cache_hours: float) -> bool:
    age = utc_now() - parse_utc(timestamp)
    return age <= timedelta(hours=cache_hours)


class CacheStore:
    """SQLite index for O(log n) ticker/date lookup without directory scans."""

    def __init__(self, output_dir: Path) -> None:
        self.cache_dir = output_dir / ".cache"
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.database_path = self.cache_dir / "backtest_cache.sqlite3"
        self.connection = sqlite3.connect(self.database_path)
        self.connection.row_factory = sqlite3.Row
        self._create_schema()

    def __enter__(self) -> CacheStore:
        return self

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> None:
        self.connection.close()

    def _create_schema(self) -> None:
        self.connection.executescript(
            """
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS prices (
                ticker TEXT NOT NULL,
                trade_date TEXT NOT NULL,
                open REAL NOT NULL,
                high REAL NOT NULL,
                low REAL NOT NULL,
                close REAL NOT NULL,
                adjusted_close REAL NOT NULL,
                volume INTEGER NOT NULL,
                dividends REAL NOT NULL,
                stock_splits REAL NOT NULL,
                PRIMARY KEY (ticker, trade_date)
            );
            CREATE INDEX IF NOT EXISTS prices_ticker_date
                ON prices (ticker, trade_date);

            CREATE TABLE IF NOT EXISTS price_refreshes (
                ticker TEXT PRIMARY KEY,
                refreshed_at TEXT NOT NULL,
                cutoff_date TEXT NOT NULL,
                first_date TEXT NOT NULL,
                last_date TEXT NOT NULL,
                row_count INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS workbook_runs (
                cache_key TEXT PRIMARY KEY,
                ticker TEXT NOT NULL,
                output_path TEXT NOT NULL,
                generated_at TEXT NOT NULL,
                cutoff_date TEXT NOT NULL,
                data_start TEXT NOT NULL,
                data_end TEXT NOT NULL,
                row_count INTEGER NOT NULL,
                summary_json TEXT NOT NULL
            );
            """
        )
        self.connection.commit()

    def workbook_run(self, cache_key: str) -> sqlite3.Row | None:
        return self.connection.execute(
            "SELECT * FROM workbook_runs WHERE cache_key = ?", (cache_key,)
        ).fetchone()

    def record_workbook(
        self,
        request: BacktestRequest,
        generated_at: str,
        data: pd.DataFrame,
        summary: list[dict[str, Any]],
    ) -> None:
        self.connection.execute(
            """
            INSERT INTO workbook_runs (
                cache_key, ticker, output_path, generated_at, cutoff_date,
                data_start, data_end, row_count, summary_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(cache_key) DO UPDATE SET
                output_path = excluded.output_path,
                generated_at = excluded.generated_at,
                cutoff_date = excluded.cutoff_date,
                data_start = excluded.data_start,
                data_end = excluded.data_end,
                row_count = excluded.row_count,
                summary_json = excluded.summary_json
            """,
            (
                request.cache_key,
                request.ticker,
                str(request.output_path),
                generated_at,
                request.cutoff_date.isoformat(),
                data.index.min().date().isoformat(),
                data.index.max().date().isoformat(),
                len(data),
                json.dumps(summary),
            ),
        )
        self.connection.commit()

    def refresh_metadata(self, ticker: str) -> sqlite3.Row | None:
        return self.connection.execute(
            "SELECT * FROM price_refreshes WHERE ticker = ?", (ticker,)
        ).fetchone()

    def save_prices(self, ticker: str, cutoff_date: date, history: pd.DataFrame) -> None:
        rows = []
        for timestamp, row in history.iterrows():
            rows.append(
                (
                    ticker,
                    timestamp.date().isoformat(),
                    float(row["Open"]),
                    float(row["High"]),
                    float(row["Low"]),
                    float(row["Close"]),
                    float(row["Adj Close"]),
                    int(row["Volume"]),
                    float(row.get("Dividends", 0.0)),
                    float(row.get("Stock Splits", 0.0)),
                )
            )

        with self.connection:
            self.connection.executemany(
                """
                INSERT INTO prices (
                    ticker, trade_date, open, high, low, close, adjusted_close,
                    volume, dividends, stock_splits
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(ticker, trade_date) DO UPDATE SET
                    open = excluded.open,
                    high = excluded.high,
                    low = excluded.low,
                    close = excluded.close,
                    adjusted_close = excluded.adjusted_close,
                    volume = excluded.volume,
                    dividends = excluded.dividends,
                    stock_splits = excluded.stock_splits
                """,
                rows,
            )
            self.connection.execute(
                """
                INSERT INTO price_refreshes (
                    ticker, refreshed_at, cutoff_date, first_date, last_date, row_count
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(ticker) DO UPDATE SET
                    refreshed_at = excluded.refreshed_at,
                    cutoff_date = excluded.cutoff_date,
                    first_date = excluded.first_date,
                    last_date = excluded.last_date,
                    row_count = excluded.row_count
                """,
                (
                    ticker,
                    utc_now().isoformat(),
                    cutoff_date.isoformat(),
                    history.index.min().date().isoformat(),
                    history.index.max().date().isoformat(),
                    len(history),
                ),
            )

    def load_prices(self, ticker: str, start_date: date, end_date: date) -> pd.DataFrame:
        records = self.connection.execute(
            """
            SELECT trade_date, open, high, low, close, adjusted_close,
                   volume, dividends, stock_splits
            FROM prices
            WHERE ticker = ? AND trade_date BETWEEN ? AND ?
            ORDER BY trade_date
            """,
            (ticker, start_date.isoformat(), end_date.isoformat()),
        ).fetchall()
        if not records:
            return pd.DataFrame()

        frame = pd.DataFrame([dict(record) for record in records])
        frame["trade_date"] = pd.to_datetime(frame["trade_date"])
        frame = frame.set_index("trade_date")
        frame.index.name = "Date"
        return frame.rename(
            columns={
                "open": "Open",
                "high": "High",
                "low": "Low",
                "close": "Close",
                "adjusted_close": "Adj Close",
                "volume": "Volume",
                "dividends": "Dividends",
                "stock_splits": "Stock Splits",
            }
        )


def cache_covers_request(metadata: sqlite3.Row | None, request: BacktestRequest) -> bool:
    if metadata is None:
        return False
    earliest_acceptable = request.start_date + timedelta(days=7)
    return (
        metadata["cutoff_date"] == request.cutoff_date.isoformat()
        and date.fromisoformat(metadata["first_date"]) <= earliest_acceptable
        and int(metadata["row_count"]) > 0
    )


def download_prices(request: BacktestRequest) -> pd.DataFrame:
    history = yf.Ticker(request.ticker).history(
        start=request.start_date.isoformat(),
        end=(request.cutoff_date + timedelta(days=1)).isoformat(),
        interval="1d",
        auto_adjust=False,
        actions=True,
        repair=True,
    )
    if history.empty:
        raise RuntimeError(f"No historical data was returned for {request.ticker}.")

    history.index = pd.to_datetime(history.index).tz_localize(None)
    history = history.sort_index()
    required = ["Open", "High", "Low", "Close", "Adj Close", "Volume"]
    missing = [column for column in required if column not in history.columns]
    if missing:
        raise RuntimeError(f"Missing required columns: {', '.join(missing)}")

    for column in ("Dividends", "Stock Splits"):
        if column not in history.columns:
            history[column] = 0.0

    history = history.dropna(subset=["Open", "Close", "Adj Close"])
    history = history[~history.index.duplicated(keep="last")]
    history = history.loc[history.index.date <= request.cutoff_date]
    if history.empty:
        raise RuntimeError(f"No completed daily bars were returned for {request.ticker}.")
    return history


def get_price_history(
    store: CacheStore,
    request: BacktestRequest,
    cache_hours: float,
    refresh: bool,
    offline: bool,
) -> tuple[pd.DataFrame, str]:
    metadata = store.refresh_metadata(request.ticker)
    cache_usable = cache_covers_request(metadata, request)
    cache_fresh = cache_usable and is_recent(metadata["refreshed_at"], cache_hours)

    if not refresh and cache_fresh:
        source = "indexed price cache"
    elif offline:
        if not cache_usable:
            raise RuntimeError(
                f"No usable offline price cache exists for {request.ticker}. "
                "Run once without --offline."
            )
        source = "stale indexed price cache (offline mode)"
    else:
        history = download_prices(request)
        store.save_prices(request.ticker, request.cutoff_date, history)
        source = "Yahoo Finance refresh"

    cached = store.load_prices(request.ticker, request.start_date, request.cutoff_date)
    if cached.empty:
        raise RuntimeError(f"The price cache contains no rows for {request.ticker}.")
    return cached, source


def calculate_strategies(history: pd.DataFrame, investment: float) -> pd.DataFrame:
    results = history.copy()
    adjustment_factor = results["Adj Close"].div(results["Close"])
    results["Adj Open"] = results["Open"].mul(adjustment_factor)
    if (results[["Adj Open", "Adj Close"]] <= 0).any().any():
        raise RuntimeError("Adjusted prices must be positive.")

    results["Open to Close Return"] = results["Adj Close"].div(results["Adj Open"]).sub(1)
    results["Close to Next Open Return"] = (
        results["Adj Open"].div(results["Adj Close"].shift(1)).sub(1)
    )
    open_to_next_close = results["Adj Close"].shift(-1).div(results["Adj Open"]).sub(1)
    entry_days = pd.Series(range(len(results)), index=results.index).mod(2).eq(0)
    results["Open to Next Close Return"] = open_to_next_close.where(
        entry_days & open_to_next_close.notna()
    )

    shares = investment / results["Adj Open"].iloc[0]
    results["Buy and Hold Value"] = shares * results["Adj Close"]
    results["Open to Close Value"] = (
        investment * results["Open to Close Return"].add(1).cumprod()
    )
    results["Close to Next Open Value"] = (
        investment
        * results["Close to Next Open Return"].fillna(0).add(1).cumprod()
    )

    # A T+1-compatible all-in strategy cannot open a new position each day
    # while the previous day's purchase is still held. It therefore makes
    # non-overlapping two-session trades: buy at an opening, sell at the next
    # close, then re-enter at the following opening.
    next_close_values: list[float] = []
    capital = investment
    row_number = 0
    while row_number < len(results):
        if row_number + 1 >= len(results):
            next_close_values.append(capital)
            break

        entry_open = float(results["Adj Open"].iloc[row_number])
        entry_close = float(results["Adj Close"].iloc[row_number])
        exit_close = float(results["Adj Close"].iloc[row_number + 1])
        next_close_values.append(capital * entry_close / entry_open)
        capital *= exit_close / entry_open
        next_close_values.append(capital)
        row_number += 2
    results["Open to Next Close Value"] = next_close_values
    return results


def annualized_return(final_value: float, investment: float, start: date, end: date) -> float:
    elapsed_days = max((end - start).days, 1)
    years = elapsed_days / 365.25
    return (final_value / investment) ** (1 / years) - 1


def summarize(results: pd.DataFrame, investment: float) -> list[dict[str, Any]]:
    start_date = results.index.min().date()
    end_date = results.index.max().date()
    definitions = [
        ("Buy and Hold", "Buy and Hold Value", 1),
        (
            "Open to Close",
            "Open to Close Value",
            int(results["Open to Close Return"].notna().sum()),
        ),
        (
            "Close to Next Open",
            "Close to Next Open Value",
            int(results["Close to Next Open Return"].notna().sum()),
        ),
        (
            "Open to Next Close (T+1)",
            "Open to Next Close Value",
            len(results) // 2,
        ),
    ]

    rows = []
    for strategy, value_column, trades in definitions:
        ending_value = float(results[value_column].iloc[-1])
        rows.append(
            {
                "strategy": strategy,
                "starting_value": investment,
                "ending_value": ending_value,
                "total_return": ending_value / investment - 1,
                "annualized_return": annualized_return(
                    ending_value, investment, start_date, end_date
                ),
                "completed_trades": trades,
            }
        )
    return rows


def verify_return_decomposition(summary: list[dict[str, Any]], investment: float) -> float:
    by_name = {row["strategy"]: row for row in summary}
    buy_hold = by_name["Buy and Hold"]["ending_value"]
    intraday = by_name["Open to Close"]["ending_value"]
    overnight = by_name["Close to Next Open"]["ending_value"]
    difference = buy_hold - intraday * overnight / investment
    if abs(difference) > 0.01:
        raise RuntimeError(f"Return decomposition failed by ${difference:,.4f}.")
    return difference


def require_excel_library() -> None:
    try:
        import openpyxl  # noqa: F401
    except ImportError as exc:
        raise RuntimeError(
            "Excel output requires openpyxl. Install dependencies with: "
            "python3 -m pip install -r requirements.txt"
        ) from exc


def write_workbook(
    request: BacktestRequest,
    results: pd.DataFrame,
    summary: list[dict[str, Any]],
    decomposition_difference: float,
    data_source: str,
    generated_at: str,
) -> None:
    require_excel_library()
    from openpyxl import Workbook
    from openpyxl.chart import LineChart, Reference
    from openpyxl.chart.axis import DateAxis
    from openpyxl.chart.series import SeriesLabel
    from openpyxl.formatting.rule import CellIsRule
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.worksheet.table import Table, TableStyleInfo

    workbook = Workbook()
    summary_sheet = workbook.active
    summary_sheet.title = "Summary"
    daily_sheet = workbook.create_sheet("Daily Results")
    metadata_sheet = workbook.create_sheet("_meta")
    metadata_sheet.sheet_state = "hidden"

    navy = "17365D"
    blue = "1F4E78"
    light_blue = "D9EAF7"
    white = "FFFFFF"
    red = "C00000"

    summary_sheet.sheet_view.showGridLines = False
    summary_sheet.merge_cells("A1:F1")
    title = summary_sheet["A1"]
    title.value = f"{request.ticker} — ${request.investment:,.0f} Strategy Backtest"
    title.fill = PatternFill("solid", fgColor=navy)
    title.font = Font(color=white, bold=True, size=18)
    title.alignment = Alignment(horizontal="center")
    summary_sheet.row_dimensions[1].height = 30

    metadata = [
        ("Ticker", request.ticker),
        ("Initial Investment", request.investment),
        ("Period Start", results.index.min().date()),
        ("Period End", results.index.max().date()),
        ("Trading Days", len(results)),
        ("Data Retrieval", data_source),
        ("Source", f"https://finance.yahoo.com/quote/{request.ticker}/history/"),
        (
            "Assumptions",
            "Fractional shares; full reinvestment; no fees, taxes, spread, or slippage. "
            "Open to Next Close uses non-overlapping T+1 trades.",
        ),
    ]
    for row_number, (label, value) in enumerate(metadata, start=3):
        summary_sheet.cell(row_number, 1, label)
        summary_sheet.cell(row_number, 2, value)
        summary_sheet.cell(row_number, 1).fill = PatternFill("solid", fgColor=light_blue)
        summary_sheet.cell(row_number, 1).font = Font(color=navy, bold=True)

    summary_sheet["B4"].number_format = '"$"#,##0.00'
    summary_sheet["B5"].number_format = "yyyy-mm-dd"
    summary_sheet["B6"].number_format = "yyyy-mm-dd"
    summary_sheet["B9"].font = Font(color=red)

    summary_header_row = 13
    headers = [
        "Strategy",
        "Starting Value",
        "Ending Value",
        "Total Return",
        "Annualized Return",
        "Completed Trades",
    ]
    for column, header in enumerate(headers, start=1):
        cell = summary_sheet.cell(summary_header_row, column, header)
        cell.fill = PatternFill("solid", fgColor=navy)
        cell.font = Font(color=white, bold=True)
        cell.alignment = Alignment(horizontal="center")

    for row_offset, item in enumerate(summary, start=1):
        row_number = summary_header_row + row_offset
        values = [
            item["strategy"],
            item["starting_value"],
            item["ending_value"],
            item["total_return"],
            item["annualized_return"],
            item["completed_trades"],
        ]
        for column, value in enumerate(values, start=1):
            summary_sheet.cell(row_number, column, value)
        summary_sheet.cell(row_number, 2).number_format = '"$"#,##0.00'
        summary_sheet.cell(row_number, 3).number_format = '"$"#,##0.00'
        summary_sheet.cell(row_number, 4).number_format = "0.0%;[Red](0.0%)"
        summary_sheet.cell(row_number, 5).number_format = "0.0%;[Red](0.0%)"
        summary_sheet.cell(row_number, 6).number_format = "#,##0"

    check_row = summary_header_row + len(summary) + 2
    summary_sheet.cell(check_row, 1, "Return Decomposition Check").font = Font(
        color=navy, bold=True
    )
    summary_sheet.cell(check_row, 2, decomposition_difference)
    summary_sheet.cell(check_row, 2).number_format = '"$"#,##0.00;[Red]("$"#,##0.00)'
    summary_sheet.cell(check_row, 3, "OK")
    summary_sheet.cell(check_row, 3).fill = PatternFill("solid", fgColor="C6EFCE")
    summary_sheet.cell(check_row, 3).font = Font(color="006100", bold=True)

    summary_sheet.column_dimensions["A"].width = 28
    summary_sheet.column_dimensions["B"].width = 58
    for column in "CDEF":
        summary_sheet.column_dimensions[column].width = 18

    daily_headers = [
        "Date",
        "Open",
        "High",
        "Low",
        "Close",
        "Adjusted Close",
        "Volume",
        "Dividends",
        "Stock Splits",
        "Adjusted Open",
        "Open→Close Return",
        "Close→Next Open Return",
        "Open→Next Close Return",
        "Buy & Hold Value",
        "Open→Close Value",
        "Close→Next Open Value",
        "Open→Next Close Value",
        "Buy & Hold Cumulative Return",
        "Open→Close Cumulative Return",
        "Close→Next Open Cumulative Return",
        "Open→Next Close Cumulative Return",
    ]
    daily_sheet.append(daily_headers)
    for timestamp, row in results.iterrows():
        daily_sheet.append(
            [
                timestamp.date(),
                float(row["Open"]),
                float(row["High"]),
                float(row["Low"]),
                float(row["Close"]),
                float(row["Adj Close"]),
                int(row["Volume"]),
                float(row["Dividends"]),
                float(row["Stock Splits"]),
                float(row["Adj Open"]),
                float(row["Open to Close Return"]),
                None
                if pd.isna(row["Close to Next Open Return"])
                else float(row["Close to Next Open Return"]),
                None
                if pd.isna(row["Open to Next Close Return"])
                else float(row["Open to Next Close Return"]),
                float(row["Buy and Hold Value"]),
                float(row["Open to Close Value"]),
                float(row["Close to Next Open Value"]),
                float(row["Open to Next Close Value"]),
                float(row["Buy and Hold Value"] / request.investment - 1),
                float(row["Open to Close Value"] / request.investment - 1),
                float(row["Close to Next Open Value"] / request.investment - 1),
                float(row["Open to Next Close Value"] / request.investment - 1),
            ]
        )

    for cell in daily_sheet[1]:
        cell.fill = PatternFill("solid", fgColor=blue)
        cell.font = Font(color=white, bold=True)
        cell.alignment = Alignment(horizontal="center", wrap_text=True)
    daily_sheet.freeze_panes = "A2"
    daily_sheet.sheet_view.showGridLines = False

    daily_table = Table(
        displayName=f"{safe_identifier(request.ticker)}_Strategy_Daily",
        ref=daily_sheet.dimensions,
    )
    daily_table.tableStyleInfo = TableStyleInfo(
        name="TableStyleMedium2",
        showFirstColumn=False,
        showLastColumn=False,
        showRowStripes=True,
        showColumnStripes=False,
    )
    daily_sheet.add_table(daily_table)

    for row in daily_sheet.iter_rows(min_row=2):
        row[0].number_format = "yyyy-mm-dd"
        for column_index in (1, 2, 3, 4, 5, 9, 13, 14, 15):
            row[column_index].number_format = '"$"#,##0.00'
        row[6].number_format = "#,##0"
        for column_index in (10, 11, 12):
            row[column_index].number_format = "0.00%;[Red](0.00%)"
        for column_index in (16, 17, 18, 19):
            row[column_index].number_format = "0.00%;[Red](0.00%)"

    positive_fill = PatternFill("solid", fgColor="E2F0D9")
    negative_fill = PatternFill("solid", fgColor="FCE4D6")
    last_excel_row = len(results) + 1
    daily_sheet.conditional_formatting.add(
        f"K2:M{last_excel_row}", CellIsRule(operator="greaterThan", formula=["0"], fill=positive_fill)
    )
    daily_sheet.conditional_formatting.add(
        f"K2:M{last_excel_row}", CellIsRule(operator="lessThan", formula=["0"], fill=negative_fill)
    )

    widths = [13, 13, 13, 13, 13, 16, 15, 13, 13, 16, 19, 23, 23, 19, 19, 23, 23, 22, 22, 26, 28]
    for column_number, width in enumerate(widths, start=1):
        letter = daily_sheet.cell(1, column_number).column_letter
        daily_sheet.column_dimensions[letter].width = width
    daily_sheet.row_dimensions[1].height = 32

    chart = LineChart()
    chart.title = f"{request.ticker}: Cumulative Return on ${request.investment:,.0f}"
    chart.y_axis.title = "Cumulative Return"
    chart.y_axis.numFmt = "0%"
    chart.x_axis = DateAxis()
    chart.x_axis.axPos = "b"
    chart.x_axis.crossAx = chart.y_axis.axId
    chart.y_axis.crossAx = chart.x_axis.axId
    chart.x_axis.title = "Date"
    chart.x_axis.number_format = "mmm-yy"
    chart.x_axis.majorTimeUnit = "days"
    chart.height = 9
    chart.width = 18
    chart.add_data(
        Reference(
            daily_sheet,
            min_col=18,
            max_col=21,
            min_row=1,
            max_row=last_excel_row,
        ),
        titles_from_data=True,
    )
    chart.set_categories(
        Reference(daily_sheet, min_col=1, min_row=2, max_row=last_excel_row)
    )
    chart.series[0].tx = SeriesLabel(v="Buy and Hold")
    chart.series[1].tx = SeriesLabel(v="Open to Close")
    chart.series[2].tx = SeriesLabel(v="Close to Next Open")
    chart.series[3].tx = SeriesLabel(v="Open to Next Close (T+1)")
    summary_sheet.add_chart(chart, "H3")

    metadata_rows = {
        "cache_key": request.cache_key,
        "ticker": request.ticker,
        "investment": request.investment,
        "years": request.years,
        "generated_at": generated_at,
        "cutoff_date": request.cutoff_date.isoformat(),
        "data_start": results.index.min().date().isoformat(),
        "data_end": results.index.max().date().isoformat(),
        "row_count": len(results),
        "summary_json": json.dumps(summary),
    }
    for row_number, (key, value) in enumerate(metadata_rows.items(), start=1):
        metadata_sheet.cell(row_number, 1, key)
        metadata_sheet.cell(row_number, 2, value)

    request.output_path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = request.output_path.with_suffix(".tmp.xlsx")
    workbook.save(temporary_path)
    temporary_path.replace(request.output_path)


def read_embedded_metadata(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        require_excel_library()
        from openpyxl import load_workbook

        workbook = load_workbook(path, read_only=True, data_only=True)
        if "_meta" not in workbook.sheetnames:
            workbook.close()
            return None
        sheet = workbook["_meta"]
        metadata = {
            str(row[0].value): row[1].value
            for row in sheet.iter_rows(min_col=1, max_col=2)
            if row[0].value is not None
        }
        workbook.close()
        if "summary_json" in metadata:
            metadata["summary"] = json.loads(metadata["summary_json"])
        return metadata
    except Exception:
        return None


def reusable_workbook(
    store: CacheStore,
    request: BacktestRequest,
    cache_hours: float,
    offline: bool,
) -> tuple[Path, list[dict[str, Any]], str] | None:
    """Check one deterministic path and its index; never glob the output folder."""
    indexed = store.workbook_run(request.cache_key)
    if indexed is not None:
        indexed_path = Path(indexed["output_path"])
        fresh = is_recent(indexed["generated_at"], cache_hours)
        if indexed_path.is_file() and (offline or fresh):
            return indexed_path, json.loads(indexed["summary_json"]), "SQLite workbook index"

    embedded = read_embedded_metadata(request.output_path)
    same_parameters = bool(
        embedded
        and embedded.get("ticker") == request.ticker
        and int(embedded.get("years", -1)) == request.years
        and abs(float(embedded.get("investment", -1)) - request.investment) < 0.000001
    )
    if embedded and (
        embedded.get("cache_key") == request.cache_key or (offline and same_parameters)
    ):
        fresh = is_recent(str(embedded["generated_at"]), cache_hours)
        if offline or fresh:
            return request.output_path, embedded["summary"], "embedded workbook metadata"
    return None


def print_summary(ticker: str, summary: list[dict[str, Any]]) -> None:
    print(f"\n{ticker}")
    print("Strategy                 Ending Value    Total Return    Annualized")
    for item in summary:
        print(
            f"{item['strategy']:<24}"
            f"${item['ending_value']:>12,.2f}"
            f"{item['total_return']:>15.2%}"
            f"{item['annualized_return']:>14.2%}"
        )


def run_backtest(
    request: BacktestRequest,
    store: CacheStore,
    cache_hours: float,
    refresh: bool,
    offline: bool,
    rebuild: bool,
) -> Path:
    if not refresh and not rebuild:
        reusable = reusable_workbook(store, request, cache_hours, offline)
        if reusable:
            path, summary, lookup_source = reusable
            print(f"[{request.ticker}] workbook cache hit via {lookup_source}; no download needed.")
            print_summary(request.ticker, summary)
            print(f"Workbook: {path}")
            return path

    history, data_source = get_price_history(
        store, request, cache_hours, refresh=refresh, offline=offline
    )
    results = calculate_strategies(history, request.investment)
    summary = summarize(results, request.investment)
    difference = verify_return_decomposition(summary, request.investment)
    generated_at = utc_now().isoformat()

    write_workbook(
        request,
        results,
        summary,
        difference,
        data_source,
        generated_at,
    )
    store.record_workbook(request, generated_at, results, summary)
    print(f"[{request.ticker}] built from {data_source} ({len(results)} trading days).")
    print_summary(request.ticker, summary)
    print(f"Workbook: {request.output_path}")
    return request.output_path


def main() -> int:
    args = parse_arguments()
    output_dir = args.output_dir.expanduser().resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    cutoff_date = latest_completed_market_cutoff()
    failures = 0

    with CacheStore(output_dir) as store:
        # Keep yfinance's cookie/timezone cache beside the project's own cache.
        # This avoids failures on systems where the default user cache is not writable.
        yf.set_tz_cache_location(str(store.cache_dir))
        for raw_ticker in args.tickers:
            try:
                ticker = normalize_ticker(raw_ticker)
                request = BacktestRequest(
                    ticker=ticker,
                    investment=args.investment,
                    years=args.years,
                    cutoff_date=cutoff_date,
                    output_path=workbook_path(
                        output_dir, ticker, args.years, args.investment
                    ),
                )
                run_backtest(
                    request,
                    store,
                    cache_hours=args.cache_hours,
                    refresh=args.refresh,
                    offline=args.offline,
                    rebuild=args.rebuild,
                )
            except Exception as exc:
                failures += 1
                print(f"[{raw_ticker}] ERROR: {exc}", file=sys.stderr)

    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
