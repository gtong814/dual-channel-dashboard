import json
import os
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from zoneinfo import ZoneInfo
import pandas as pd
import yfinance as yf

TZ = ZoneInfo("Asia/Hong_Kong")

MAX_STOCKS = int(os.getenv("MAX_STOCKS", "0"))  # 0 代表全量抓取
WORKERS = int(os.getenv("WORKERS", "3"))
REQUEST_DELAY = float(os.getenv("REQUEST_DELAY", "0.2"))

HSBIO_PATH = os.getenv("HSBIO_PATH", "data/hsbio.json")
ROBOTICS_PATH = os.getenv("ROBOTICS_PATH", "data/robotics_dashboard.json")

STOCK_NAMES_PATH = os.getenv("STOCK_NAMES_PATH", "data/stock_names.json")
STOCK_SECTORS_PATH = os.getenv("STOCK_SECTORS_PATH", "data/stock_sectors.json")


def normalize_hk_symbol(raw_sym: str, code_5: str = "", code_4: str = "") -> str:
    sym = str(raw_sym or "").strip().upper()
    if sym:
        if sym.endswith(".HK"):
            base = sym[:-3].strip()
            if base.isdigit():
                return f"{int(base):04d}.HK"
            return sym
        if sym.isdigit():
            return f"{int(sym):04d}.HK"
        return f"{sym}.HK"

    code = str(code_5 or code_4 or "").strip()
    if code.startswith("0") and len(code) == 5:
        code = code[1:]
    return f"{int(code):04d}.HK" if code.isdigit() else f"{code}.HK"


def normalize_code5(raw_sym: str = "", code_5: str = "", code_4: str = "") -> str:
    for val in (code_5, raw_sym.replace(".HK", ""), code_4):
        s = str(val or "").strip().upper()
        if s.isdigit():
            return s.zfill(5)
    return ""


def load_override_map(path: str) -> dict[str, str]:
    mapping: dict[str, str] = {}
    if not os.path.exists(path):
        return mapping
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
        if isinstance(raw, dict):
            for k, v in raw.items():
                code = str(k).upper().replace(".HK", "").strip()
                if code.isdigit():
                    code = code.zfill(5)
                if v:
                    mapping[code] = str(v).strip()
    except Exception as e:
        print(f"[WARN] 讀取 {path} 失敗: {e}")
    return mapping


def load_json_watchlist(path: str, default_sector: str) -> tuple[list[dict], dict[str, str], dict[str, str]]:
    items: list[dict] = []
    names: dict[str, str] = {}
    sectors: dict[str, str] = {}

    if not os.path.exists(path):
        print(f"[WARN] 找不到 {path}")
        return items, names, sectors

    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except Exception as e:
        print(f"[WARN] 讀取 {path} 失敗: {e}")
        return items, names, sectors

    if isinstance(raw, dict):
        for k, v in raw.get("stock_names_5digit", {}).items():
            if v:
                names[str(k).strip().zfill(5)] = str(v).strip()

        for k, v in raw.get("stock_names", {}).items():
            c5 = normalize_code5(raw_sym=str(k))
            if c5 and v:
                names.setdefault(c5, str(v).strip())

        for k, v in raw.get("sector_map", {}).items():
            c5 = normalize_code5(raw_sym=str(k))
            if c5 and v:
                sectors[c5] = str(v).strip()

        constituents = raw.get("constituents")
        if isinstance(constituents, list):
            for c in constituents:
                if not isinstance(c, dict):
                    continue
                raw_sym = str(c.get("yf_ticker") or c.get("ticker") or c.get("symbol") or "").strip()
                code5 = normalize_code5(
                    raw_sym=raw_sym,
                    code_5=str(c.get("code_5") or ""),
                    code_4=str(c.get("code_4") or ""),
                )
                sym = normalize_hk_symbol(raw_sym, str(c.get("code_5") or ""), str(c.get("code_4") or ""))
                if not sym:
                    continue
                name = str(c.get("name") or names.get(code5) or code5 or sym).strip()
                sector = str(c.get("sector") or sectors.get(code5) or default_sector).strip()
                if code5:
                    names.setdefault(code5, name)
                    sectors.setdefault(code5, sector)
                items.append({
                    "symbol": sym,
                    "code5": code5,
                    "name": name,
                    "sector": sector,
                })
            return items, names, sectors

        # 相容純字典格式 { "09880.HK": "優必選" }
        for k, v in raw.items():
            if k in ("index", "index_name", "as_of", "total_weight_pct", "stock_names", "stock_names_5digit", "sector_map"):
                continue
            if isinstance(v, str):
                code5 = normalize_code5(raw_sym=str(k))
                sym = normalize_hk_symbol(str(k))
                items.append({
                    "symbol": sym,
                    "code5": code5,
                    "name": v.strip(),
                    "sector": default_sector,
                })
    elif isinstance(raw, list):
        for c in raw:
            if isinstance(c, dict):
                raw_sym = str(c.get("yf_ticker") or c.get("ticker") or c.get("symbol") or "").strip()
                code5 = normalize_code5(raw_sym=raw_sym, code_5=str(c.get("code_5") or ""))
                sym = normalize_hk_symbol(raw_sym, str(c.get("code_5") or ""))
                if sym:
                    items.append({
                        "symbol": sym,
                        "code5": code5,
                        "name": str(c.get("name") or code5 or sym).strip(),
                        "sector": str(c.get("sector") or default_sector).strip(),
                    })

    return items, names, sectors


def build_watchlist() -> list[dict]:
    name_overrides = load_override_map(STOCK_NAMES_PATH)
    sector_overrides = load_override_map(STOCK_SECTORS_PATH)

    hsbio_items, hsbio_names, hsbio_sectors = load_json_watchlist(HSBIO_PATH, "生科醫藥 (HSBIO)")
    robotics_items, robotics_names, robotics_sectors = load_json_watchlist(ROBOTICS_PATH, "機器人")

    merged_names = {**hsbio_names, **robotics_names, **name_overrides}
    merged_sectors = {**hsbio_sectors, **robotics_sectors, **sector_overrides}

    seen = set()
    watchlist: list[dict] = []

    for item in hsbio_items + robotics_items:
        sym = item["symbol"].upper()
        if sym in seen:
            continue
        seen.add(sym)
        code5 = item.get("code5") or normalize_code5(raw_sym=sym)
        watchlist.append({
            "symbol": sym,
            "name": merged_names.get(code5, item["name"]),
            "sector": merged_sectors.get(code5, item.get("sector", "其他")),
        })

    if MAX_STOCKS > 0:
        watchlist = watchlist[:MAX_STOCKS]

    return watchlist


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
        "sector": item.get("sector", "其他"),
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
    first = items[0] if items else {"ticker": "6160.HK", "name": "百濟神州", "sector": "生科醫藥 (HSBIO)", "timeframes": []}

    payload = {
        "ticker": first["ticker"],
        "name": first["name"],
        "timezone": "Asia/Hong_Kong",
        "updated_at": now_hkt,
        "source": "data/hsbio.json + data/robotics_dashboard.json",
        "count": len(items),
        "timeframes": first["timeframes"],
        "items": items,
    }

    os.makedirs("docs", exist_ok=True)
    with open("docs/data.json", "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    main()
