import json
from datetime import datetime
from zoneinfo import ZoneInfo
import numpy as np
import pandas as pd
import yfinance as yf

TZ = ZoneInfo("Asia/Hong_Kong")

WATCHLIST = [
    {"symbol": "9880.HK", "name": "優必選"},
    {"symbol": "2692.HK", "name": "兆威機電"},
    {"symbol": "1177.HK", "name": "中國生物製藥"},
    {"symbol": "0697.HK", "name": "首程控股"},
    {"symbol": "1093.HK", "name": "石藥集團"},
]


def fetch_ohlcv(ticker: str, period: str, interval: str) -> pd.DataFrame:
    df = yf.download(
        ticker,
        period=period,
        interval=interval,
        progress=False,
        auto_adjust=True,
        multi_level_index=False,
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


def calc_tf(df: pd.DataFrame) -> dict:
    if df.empty or len(df) < 5:
        return {
            "price": 0.0,
            "channel": "無資料",
            "rs": 0.0,
            "volume": "一般",
            "signal": "觀望",
        }

    close = df["Close"]
    open_p = df["Open"]
    high = df["High"]
    low = df["Low"]
    vol = df["Volume"]

    ema_f1 = close.ewm(span=10, adjust=False).mean()
    ema_f2 = close.ewm(span=20, adjust=False).mean()
    ema_s1 = close.ewm(span=50, adjust=False).mean()
    ema_s2 = close.ewm(span=100, adjust=False).mean()

    sma_rs = close.rolling(20).mean()
    rs = (close - sma_rs) / sma_rs * 10
    rs_bull = (rs > 0) & (rs > rs.shift(1))

    macro_bull = (ema_s1 > ema_s2) & (ema_s2 >= ema_s2.shift(5))
    short_bull = ema_f1 > ema_f2
    vol_sma = vol.rolling(20).mean()
    vol_surge = vol > vol_sma * 1.2
    vol_dry = vol < vol_sma * 0.85
    green = close > open_p

    cross_up = (ema_f1 > ema_f2) & (ema_f1.shift(1) <= ema_f2.shift(1))
    cond_buy = cross_up & (close > ema_s1) & vol_surge & rs_bull & green
    cond_wave = (
        macro_bull
        & short_bull
        & (low <= ema_f2 * 1.01)
        & (close > ema_f1)
        & green
        & (rs > 0.05)
        & (~cond_buy)
    )
    cond_stab = (
        macro_bull
        & (close.shift(1) < ema_f2.shift(1))
        & (close > ema_f2)
        & green
        & (rs > 0.0)
        & (~cond_buy)
        & (~cond_wave)
    )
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

    vol_state = (
        "放量"
        if bool(vol_surge.iloc[i])
        else ("縮量" if bool(vol_dry.iloc[i]) else "一般")
    )

    rs_val = float(rs.iloc[i]) if not np.isnan(rs.iloc[i]) else 0.0

    return {
        "price": round(float(close.iloc[i]), 2),
        "channel": ch,
        "rs": round(rs_val, 2),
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
            .agg(
                {
                    "Open": "first",
                    "High": "max",
                    "Low": "min",
                    "Close": "last",
                    "Volume": "sum",
                }
            )
            .dropna()
        )
    else:
        df_4h = pd.DataFrame()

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
    now_hkt = datetime.now(TZ).strftime("%Y-%m-%d %H:%M HKT")
    items = [build_item(item) for item in WATCHLIST]

    # 保留最外層相容欄位（預設為第一檔 9880.HK），並附上 items 多檔清單
    first = items[0] if items else {"ticker": "9880.HK", "name": "優必選", "timeframes": []}

    payload = {
        "ticker": first["ticker"],
        "name": first["name"],
        "timezone": "Asia/Hong_Kong",
        "updated_at": now_hkt,
        "timeframes": first["timeframes"],
        "items": items,
    }

    with open("docs/data.json", "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    main()
