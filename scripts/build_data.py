import json
import os
import re
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from zoneinfo import ZoneInfo
import pandas as pd
import yfinance as yf

TZ = ZoneInfo("Asia/Hong_Kong")

CCASS_REPO = os.getenv("CCASS_REPO", "gtong814/hk-ccass-dashboard")
CCASS_BRANCH = os.getenv("CCASS_BRANCH", "main")
MAX_STOCKS = int(os.getenv("MAX_STOCKS", "80"))  # 0 代表全量，建議先用 80~150
WORKERS = int(os.getenv("WORKERS", "3"))
REQUEST_DELAY = float(os.getenv("REQUEST_DELAY", "0.2"))

CORE_WATCHLIST = [
    {"symbol": "9880.HK", "name": "優必選"},
    {"symbol": "2692.HK", "name": "兆威機電"},
    {"symbol": "1177.HK", "name": "中國生物製藥"},
    {"symbol": "0697.HK", "name": "首程控股"},
    {"symbol": "1093.HK", "name": "石藥集團"},
    {"symbol": "2800.HK", "name": "盈富基金"},
]


def code_to_hk_symbol(code5: str) -> str:
    c = code5.strip()
    if c.startswith("0") and len(c) == 5:
        c = c[1:]
    return f"{int(c):04d}.HK" if c.isdigit() else f"{c}.HK"


def fetch_ccass_codes() -> list[dict]:
    url = f"https://api.github.com/repos/{CCASS_REPO}/git/trees/{CCASS_BRANCH}?recursive=1"
    headers = {"User-Agent": "dual-channel-dashboard"}
    token = os.getenv("GITHUB_TOKEN") or os.getenv("GH_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"

    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=25) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except Exception as e:
        print(f"[WARN] 無法讀取 {CCASS_REPO} 清單: {e}")
        return []

    pattern = re.compile(r"^data/(\d{5})_ccass\.csv$")
    codes = sorted({
        m.group(1)
        for node in payload.get("tree", [])
        if (m := pattern.match(node.get("path", "")))
    })
    return [{"symbol": code_to_hk_symbol(c), "name": c} for c in codes]


def build_watchlist() -> list[dict]:
    ccass_list = fetch_ccass_codes()
    seen = set()
    merged = []
    for item in CORE_WATCHLIST + ccass_list:
        sym = item["symbol"].upper()
        if sym not in seen:
            seen.add(sym)
            merged.append({"symbol": sym, "name": item["name"]})

    if MAX_STOCKS > 0:
        core_syms = {x["symbol"].upper() for x in CORE_WATCHLIST}
        core = [x for x in merged if x["symbol"] in core_syms]
        rest = [x for x in merged if x["symbol"] not in core_syms]
        merged = core + rest[: max(0, MAX_STOCKS - len(core))]
    return merged


def fetch_ohlcv(ticker: str, period: str, interval: str) -> pd.DataFrame:
    for attempt in range(2):
        try:
            df = yf.download(
                ticker,
                period=period,
                interval=interval,
                progress=False,
                auto_adjust=True,
                multi_level_index=False,
                threads=False,
            )
            if df is None or df.empty:
                return pd.DataFrame()
            if isinstance(df.columns, pd.MultiIndex):
                df.columns = df.columns.get_level_values(0)
            df.columns = [str(c).strip().capitalize() for c in df.columns]
            if df.index.tz is None:
                df.index = df.index.tz_localize("UTC").tz_convert(TZ)
            else:
                df.index = df.index.tz_convert(TZ)
            return df.dropna()
        except Exception:
            if attempt == 0:
                time.sleep(1.0)
    return pd.DataFrame()


def calc_tf(df: pd.DataFrame) -> dict:
    if df.empty or len(df) < 5:
        return {"price": 0.0, "channel": "無資料", "volume": "一般", "signal": "觀望"}

    close = df["Close"]
    open_p = df["Open"]
    high = df["High"]
    low = df["Low"]
    vol = df["Volume"]

    ema_f1 = close.ewm(span=10, adjust=False).mean()
    ema_f2 = close.ewm(span=20, adjust=False).mean()
    ema_s1 = close.ewm(span=50, adjust=False).mean()
    ema_s2 = close.ewm(span=100, adjust=False).mean()

    macro_bull = (ema_s1 > ema_s2) & (ema_s2 >= ema_s2.shift(5))
    short_bull = ema_f1 > ema_f2
    vol_sma = vol.rolling(20).mean()
    vol_surge = vol > vol_sma * 1.2
    vol_dry = vol < vol_sma * 0.85
    green = close > open_p

    cross_up = (ema_f1 > ema_f2) & (ema_f1.shift(1) <= ema_f2.shift(1))
    cond_buy = cross_up & (close > ema_s1) & vol_surge & green
    cond_wave = macro_bull & short_bull & (low <= ema_f2 * 1.01) & (close > ema_f1) & green & (~cond_buy)
    cond_stab = macro_bull & (close.shift(1) < ema_f2.shift(1)) & (close > ema_f2) & green & (~cond_buy) & (~cond_wave)
    over_ext = (close > ema_f1 * 1.15) & (high == high.rolling(10).max())

    i = -1
    if bool(cond_buy.iloc[i]):
        sig = "買"
    elif bool(cond_wave.iloc[i]):
        sig = "衍浪"
    elif bool(cond_stab.iloc[i]):
        sig = "企穩"
    elif bool(over_ext.iloc[i]):
        sig = "過熱"
    else:
        sig = "觀望"

    if bool(macro_bull.iloc[i] and short_bull.iloc[i]):
        ch = "雙多"
    elif bool(macro_bull.iloc[i]):
        ch = "中多"
    elif bool(short_bull.iloc[i]):
        ch = "短多"
    else:
        ch = "偏空"

    vol_state = "放量" if bool(vol_surge.iloc[i]) else ("縮量" if bool(vol_dry.iloc[i]) else "一般")

    return {
        "price": round(float(close.iloc[i]), 2),
        "channel": ch,
        "volume": vol_state,
        "signal": sig,
    }


def build_item(item: dict) -> dict:
    ticker = item["symbol"]
    df_5m = fetch_ohlcv(ticker, "5d", "5m")
    df_1h = fetch_ohlcv(ticker, "60d", "60m")
    df_1d = fetch_ohlcv(ticker, "2y", "1d")

    if not df_1h.empty:
        df_4h = (
            df_1h.resample("4h")
            .agg({"Open": "first", "High": "max", "Low": "min", "Close": "last", "Volume": "sum"})
            .dropna()
        )
    else:
        df_4h = pd.DataFrame()

    if REQUEST_DELAY > 0:
        time.sleep(REQUEST_DELAY)

    return {
        "ticker": ticker,
        "name": item["name"],
        "timeframes": [
            {"tf": "5 分鐘", **calc_tf(df_5m)},
            {"tf": "4 小時", **calc_tf(df_4h)},
            {"tf": "日線", **calc_tf(df_1d)},
        ],
    }


def main():
    watchlist = build_watchlist()
    now_hkt = datetime.now(TZ).strftime("%Y-%m-%d %H:%M HKT")
    items_by_sym = {}

    with ThreadPoolExecutor(max_workers=WORKERS) as executor:
        futures = {executor.submit(build_item, w): w["symbol"] for w in watchlist}
        done = 0
        for fut in as_completed(futures):
            sym = futures[fut]
            done += 1
            try:
                items_by_sym[sym] = fut.result()
            except Exception as e:
                print(f"[ERR] {done}/{len(watchlist)} {sym}: {e}")

    items = [items_by_sym[w["symbol"]] for w in watchlist if w["symbol"] in items_by_sym]
    first = items[0] if items else {"ticker": "9880.HK", "name": "優必選", "timeframes": []}

    payload = {
        "ticker": first["ticker"],
        "name": first["name"],
        "timezone": "Asia/Hong_Kong",
        "updated_at": now_hkt,
        "source": f"{CCASS_REPO}/data/*_ccass.csv",
        "count": len(items),
        "timeframes": first["timeframes"],
        "items": items,
    }

    os.makedirs("docs", exist_ok=True)
    with open("docs/data.json", "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    main()
