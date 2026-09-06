import unittest
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from xml.etree import ElementTree
from zipfile import ZipFile
from zoneinfo import ZoneInfo

import pandas as pd

from backtest import (
    BacktestRequest,
    calculate_strategies,
    latest_completed_market_cutoff,
    summarize,
    workbook_path,
    write_workbook,
)


NEW_YORK = ZoneInfo("America/New_York")


class LatestCompletedMarketCutoffTests(unittest.TestCase):
    def test_monday_before_close_rolls_back_to_friday(self) -> None:
        now = datetime(2026, 8, 24, 10, 0, tzinfo=NEW_YORK)

        self.assertEqual(latest_completed_market_cutoff(now).isoformat(), "2026-08-21")

    def test_weekend_rolls_back_to_friday(self) -> None:
        saturday = datetime(2026, 8, 22, 18, 0, tzinfo=NEW_YORK)
        sunday = datetime(2026, 8, 23, 18, 0, tzinfo=NEW_YORK)

        self.assertEqual(latest_completed_market_cutoff(saturday).isoformat(), "2026-08-21")
        self.assertEqual(latest_completed_market_cutoff(sunday).isoformat(), "2026-08-21")

    def test_weekday_after_close_uses_today(self) -> None:
        now = datetime(2026, 8, 24, 16, 15, tzinfo=NEW_YORK)

        self.assertEqual(latest_completed_market_cutoff(now).isoformat(), "2026-08-24")

    def test_naive_datetime_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            latest_completed_market_cutoff(datetime(2026, 8, 24, 10, 0))


class WorkbookPathTests(unittest.TestCase):
    def test_ticker_slug_collisions_get_distinct_paths(self) -> None:
        output_dir = Path("results")

        dotted = workbook_path(output_dir, "BRK.B", 1, 10_000.0)
        dashed = workbook_path(output_dir, "BRK-B", 1, 10_000.0)

        self.assertNotEqual(dotted, dashed)

    def test_close_investments_get_distinct_paths(self) -> None:
        output_dir = Path("results")

        first = workbook_path(output_dir, "AAPL", 1, 10_000.001)
        second = workbook_path(output_dir, "AAPL", 1, 10_000.002)

        self.assertNotEqual(first, second)

    def test_same_request_has_stable_path(self) -> None:
        output_dir = Path("results")

        first = workbook_path(output_dir, "AAPL", 1, 10_000.0)
        second = workbook_path(output_dir, "AAPL", 1, 10_000.0)

        self.assertEqual(first, second)


class OpenToNextCloseTests(unittest.TestCase):
    def test_t_plus_one_strategy_uses_non_overlapping_two_session_trades(self) -> None:
        history = pd.DataFrame(
            {
                "Open": [100.0, 110.0, 120.0, 130.0, 140.0],
                "High": [106.0, 116.0, 126.0, 136.0, 146.0],
                "Low": [99.0, 109.0, 119.0, 129.0, 139.0],
                "Close": [105.0, 115.0, 125.0, 135.0, 145.0],
                "Adj Close": [105.0, 115.0, 125.0, 135.0, 145.0],
                "Volume": [1_000_000] * 5,
                "Dividends": [0.0] * 5,
                "Stock Splits": [0.0] * 5,
            },
            index=pd.to_datetime(
                ["2025-01-02", "2025-01-03", "2025-01-06", "2025-01-07", "2025-01-08"]
            ),
        )
        results = calculate_strategies(history, 10_000.0)
        summary = summarize(results, 10_000.0)

        self.assertAlmostEqual(results["Open to Next Close Value"].iloc[-1], 12_937.5)
        t_plus_one = next(row for row in summary if row["strategy"] == "Open to Next Close (T+1)")
        self.assertEqual(t_plus_one["completed_trades"], 2)
        self.assertAlmostEqual(t_plus_one["total_return"], 0.29375)


class WorkbookCompatibilityTests(unittest.TestCase):
    def test_table_and_chart_xml_have_no_excel_repair_conflicts(self) -> None:
        history = pd.DataFrame(
            {
                "Open": [100.0, 101.0, 102.0],
                "High": [102.0, 103.0, 104.0],
                "Low": [99.0, 100.0, 101.0],
                "Close": [101.0, 102.0, 103.0],
                "Adj Close": [101.0, 102.0, 103.0],
                "Volume": [1_000_000, 1_100_000, 1_200_000],
                "Dividends": [0.0, 0.0, 0.0],
                "Stock Splits": [0.0, 0.0, 0.0],
            },
            index=pd.to_datetime(["2025-01-02", "2025-01-03", "2025-01-06"]),
        )
        history.index.name = "Date"
        results = calculate_strategies(history, 10_000.0)
        summary = summarize(results, 10_000.0)

        with TemporaryDirectory() as directory:
            output = Path(directory) / "NVDA.xlsx"
            request = BacktestRequest(
                ticker="NVDA",
                investment=10_000.0,
                years=1,
                cutoff_date=datetime(2025, 1, 6).date(),
                output_path=output,
            )
            write_workbook(request, results, summary, 0.0, "test", "2025-01-06T00:00:00+00:00")

            namespaces = {"c": "http://schemas.openxmlformats.org/drawingml/2006/chart"}
            with ZipFile(output) as archive:
                daily_sheet = ElementTree.fromstring(archive.read("xl/worksheets/sheet2.xml"))
                chart = ElementTree.fromstring(archive.read("xl/charts/chart1.xml"))
                table = ElementTree.fromstring(archive.read("xl/tables/table1.xml"))

            self.assertIsNone(
                daily_sheet.find("{http://schemas.openxmlformats.org/spreadsheetml/2006/main}autoFilter")
            )
            self.assertIsNotNone(
                table.find("{http://schemas.openxmlformats.org/spreadsheetml/2006/main}autoFilter")
            )
            date_axis = chart.find(".//c:dateAx", namespaces)
            value_axis = chart.find(".//c:valAx", namespaces)
            self.assertIsNotNone(date_axis)
            self.assertIsNotNone(value_axis)

            def axis_value(axis: ElementTree.Element, tag: str) -> str:
                element = axis.find(f"c:{tag}", namespaces)
                self.assertIsNotNone(element)
                return str(element.attrib["val"])

            self.assertEqual(axis_value(date_axis, "crossAx"), axis_value(value_axis, "axId"))
            self.assertEqual(axis_value(value_axis, "crossAx"), axis_value(date_axis, "axId"))
            self.assertEqual(axis_value(date_axis, "axPos"), "b")


if __name__ == "__main__":
    unittest.main()
