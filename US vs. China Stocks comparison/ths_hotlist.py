"""Download and display the Tushare 同花顺热榜 (THS 热榜).

Examples:
    python ths_hotlist.py
    python ths_hotlist.py --date 20260826 --snapshots --output ths_hot_20260826.csv

Set TUSHARE_TOKEN in the environment, or put it in a local .env file.  The
token is never written to output files or printed by this script.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import sys
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


API_URL = "https://api.tushare.pro"
DEFAULT_FIELDS = (
    "trade_date,ts_code,ts_name,rank,pct_change,current_price,concept,"
    "rank_reason,hot,rank_time"
)


def configure_console_encoding() -> None:
    """Keep Chinese output usable in Windows terminals with legacy encodings."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")


def load_local_env(path: Path = Path(".env")) -> None:
    """Load simple KEY=VALUE entries without requiring python-dotenv."""
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def normalize_date(value: str) -> str:
    try:
        return datetime.strptime(value, "%Y%m%d").strftime("%Y%m%d")
    except ValueError as exc:
        raise argparse.ArgumentTypeError("日期格式必须为 YYYYMMDD，例如 20260826") from exc


def fetch_hot_list(
    token: str, trade_date: str, market: str, is_new: str
) -> list[dict[str, Any]]:
    payload = json.dumps(
        {
            "api_name": "ths_hot",
            "token": token,
            "params": {
                "trade_date": trade_date,
                "market": market,
                "is_new": is_new,
            },
            "fields": DEFAULT_FIELDS,
        }
    ).encode("utf-8")
    request = Request(
        API_URL,
        data=payload,
        headers={"Content-Type": "application/json", "User-Agent": "stock-backtester/1.0"},
        method="POST",
    )
    try:
        with urlopen(request, timeout=30) as response:
            body = json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        raise RuntimeError(f"Tushare 请求失败（HTTP {exc.code}）。") from exc
    except URLError as exc:
        raise RuntimeError("无法连接 Tushare，请检查网络后重试。") from exc

    if body.get("code", 0) != 0:
        raise RuntimeError(f"Tushare 返回错误 {body.get('code')}: {body.get('msg', '未知错误')}")

    data = body.get("data") or {}
    fields = data.get("fields") or []
    return [dict(zip(fields, item, strict=True)) for item in data.get("items") or []]


def print_rows(rows: list[dict[str, Any]]) -> None:
    if not rows:
        print("未返回数据：可能是非交易日、尚未采集，或账户没有该接口权限。")
        return
    print("排名  代码       名称          热度        采集时间")
    for row in sorted(rows, key=lambda item: (item.get("rank_time", ""), item.get("rank", 999999))):
        print(
            f"{str(row.get('rank', '')):>4}  "
            f"{str(row.get('ts_code', '')):<10} "
            f"{str(row.get('ts_name', '')):<12.12} "
            f"{str(row.get('hot', '')):>12}  "
            f"{row.get('rank_time', '')}"
        )


def write_csv(rows: list[dict[str, Any]], output: Path) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = DEFAULT_FIELDS.split(",")
    with output.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def main() -> int:
    configure_console_encoding()
    parser = argparse.ArgumentParser(description="下载 Tushare 同花顺热榜")
    parser.add_argument("--date", type=normalize_date, default=datetime.now().strftime("%Y%m%d"))
    parser.add_argument("--market", default="热股", help="热榜类型，默认：热股")
    parser.add_argument(
        "--snapshots",
        action="store_true",
        help="获取日内/盘后多个采集时点；默认只获取当天最终榜单",
    )
    parser.add_argument("--output", type=Path, help="可选：将原始数据导出为 CSV")
    args = parser.parse_args()

    load_local_env()
    token = os.environ.get("TUSHARE_TOKEN", "").strip()
    if not token:
        parser.error("未设置 TUSHARE_TOKEN。请复制 .env.example 为 .env 并填入 Token。")

    rows = fetch_hot_list(token, args.date, args.market, "N" if args.snapshots else "Y")
    print(f"同花顺热榜：{args.date} / {args.market} / {'全部快照' if args.snapshots else '最终榜单'}")
    print_rows(rows)
    if args.output:
        write_csv(rows, args.output)
        print(f"已导出：{args.output.resolve()}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except RuntimeError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        raise SystemExit(1) from exc
