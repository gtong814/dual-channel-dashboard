import csv
import io
import json
import time
import urllib.request
from datetime import datetime
from zoneinfo import ZoneInfo
import pandas as pd
import yfinance as yf

TZ = ZoneInfo("Asia/Hong_Kong")

# 1. 核心置頂自選股（永遠包含）
CORE_WATCHLIST = [
    {"symbol": "9880.HK", "name": "優必選"},
    {"symbol": "2692.HK", "name": "兆威機電"},
    {"symbol": "1177.HK", "name": "中國生物製藥"},
    {"symbol": "0697.HK", "name": "首程控股"},
    {"symbol": "1093.HK", "name": "石藥集團"},
    {"symbol": "2800.HK", "name": "盈富基金"},
]

# 2. 港股通名單來源（可放你自己的 CSV URL，或本地 data/ggt_list.csv）
# CSV 格式只需包含 code（例如 00700 或 700.HK）與 name（選填）欄位
GGT_CSV_URL = ""  # 例如: "https://raw.githubusercontent.com/gtong814/你的repo/main/data/ggt_list.csv"
GGT_LOCAL_CSV = "data/ggt_list.csv"

# 避免 yfinance 限流的單次抓取上限（0 代表不限制，建議先設 80~120 測試）
MAX_STOCKS = 100
REQUEST_DELAY = 0.25  # 每檔間隔秒數


def normalize_hk_symbol(code: str) -> str:
    c = str(code).strip().upper().replace(".HK", "")
    if c.isdigit():
        return f"{int(c):04d}.HK"
    return f"{c}.HK"


def load_ggt_from_csv_text(csv_text: str) -> list[dict]:
    items = []
    reader = csv.DictReader(io.StringIO(csv_text))
    for row in reader:
        raw_code = (
            row.get("code")
            or row.get("Code")
            or row.get("symbol")
            or row.get("Symbol")
            or ""
        ).strip()
        if not raw_code:
            continue
        name = (row.get("name") or row.get("Name") or raw_code).strip()
        items.append({"symbol": normalize_hk_symbol(raw_code), "name": name})
    return items


def load_watchlist() -> list[dict]:
    combined = list(CORE_WATCHLIST)

    # 嘗試從遠端 GitHub CSV 讀取港股通名單
    if GGT_CSV_URL:
        try:
            with urllib.request.urlopen(GGT_CSV_URL, timeout=15) as resp:
                text = resp.read().decode("utf-8-sig")
                combined.extend(load_ggt_from_csv_text(text))
                print(f"已從遠端載入港股通名單: {GGT_CSV_URL}")
        except Exception as e:
            print(f"遠端港股通名單讀取失敗 ({e})，改查本地檔案")

    # 嘗試從本地 data/ggt_list.csv 讀取
    try:
        with open(GGT_LOCAL_CSV, "r", encoding="utf-8-sig") as f:
            combined.extend(load_ggt_from_csv_text(f.read()))
            print(f"已從本地載入港股通名單: {GGT_LOCAL_CSV}")
    except FileNotFoundError:
        pass

    # 去重
    seen = set()
    result = []
    for item in combined:
        sym = item["symbol"].upper()
        if sym not in seen:
            seen.add(sym)
            result.append({"symbol": sym, "name": item["name"]})

    if MAX_STOCKS > 0:
        return result[:MAX_STOCKS]
    return result
