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
SHIPPING_PATH = os.getenv("SHIPPING_PATH", "data/shipping_dashboard.json")
INSURANCE_PATH = os.getenv("INSURANCE_PATH", "data/insurance_dashboard.json")

STOCK_NAMES_PATH = os.getenv("STOCK_NAMES_PATH", "data/stock_names.json")
STOCK_SECTORS_PATH = os.getenv("STOCK_SECTORS_PATH", "data/stock_sectors.json")

BOARD_PRIORITY = ("biotech", "robotics", "shipping", "insurance")

META_KEYS = {
    "index",
    "index_name",
    "as_of",
    "as_of_constituents",
    "updated_at",
    "updated_at_hkt",
    "flows_loaded",
    "summary",
    "total_weight_pct",
    "count",
    "source",
    "timezone",
    "stock_names",
    "stock_names_5digit",
    "sector_map",
    "constituents",
    "rows",
    "stocks",
    "watchlist",
    "items",
}


def normalize_code5(raw_sym: str = "", code_5: str = "", code_4: str = "") -> str:
    for val in (code_5, str(raw_sym or "").replace(".HK", "").replace(".hk", ""), code_4):
        s = str(val or "").strip().upper()
        if s.isdigit():
            return s.zfill(5)
    return ""


def normalize_hk_symbol(raw_sym: str = "", code_5: str = "", code_4: str = "") -> str:
    sym = str(raw_sym or "").strip().upper()
    if sym:
        if sym.endswith(".HK"):
            base = sym[:-3].strip()
            if base.isdigit():
                return f"{int(base):04d}.HK"
            return sym
        if sym.isdigit():
            return f"{int(sym):04d}.HK"
        return ""

    code5 = normalize_code5(raw_sym="", code_5=code_5, code_4=code_4)
    if code5:
        return f"{int(code5):04d}.HK"
    return ""


def load_scoped_override_map(path: str) -> tuple[dict[tuple[str, str], str], dict[str, str]]:
    """回傳 ((board, code5) -> value, code5 -> value)。"""
    scoped: dict[tuple[str, str], str] = {}
    global_map: dict[str, str] = {}
    if not os.path.exists(path):
        return scoped, global_map
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
        if not isinstance(raw, dict):
            return scoped, global_map
        for k, v in raw.items():
            if not v:
                continue
            key_str = str(k).strip()
            val_str = str(v).strip()
            if ":" in key_str:
                board_part, code_part = key_str.split(":", 1)
                board_norm = board_part.strip().lower()
                code5 = normalize_code5(raw_sym=code_part, code_5=code_part)
                if board_norm and code5:
                    scoped[(board_norm, code5)] = val_str
            else:
                code5 = normalize_code5(raw_sym=key_str, code_5=key_str)
                if code5:
                    global_map[code5] = val_str
    except Exception as e:
        print(f"[WARN] 讀取 {path} 失敗: {e}")
    return scoped, global_map


def load_json_watchlist(
    path: str,
    board: str,
    board_label: str,
    default_sector: str,
) -> tuple[list[dict], dict[str, str], dict[str, str]]:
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

    if isinstance(raw, dict) and isinstance(raw.get("data"), dict):
        raw = raw["data"]

    if isinstance(raw, dict):
        for k, v in (raw.get("stock_names_5digit") or {}).items():
            c5 = normalize_code5(code_5=str(k))
            if c5 and v:
                names[c5] = str(v).strip()

        for k, v in (raw.get("stock_names") or {}).items():
            c5 = normalize_code5(raw_sym=str(k))
            if c5 and v:
                names.setdefault(c5, str(v).strip())

        for k, v in (raw.get("sector_map") or {}).items():
            c5 = normalize_code5(raw_sym=str(k))
            if c5 and v:
                sectors[c5] = str(v).strip()

        constituents = (
            raw.get("constituents")
            or raw.get("rows")
            or raw.get("stocks")
            or raw.get("watchlist")
            or raw.get("items")
        )
        if isinstance(constituents, list):
            for c in constituents:
                if not isinstance(c, dict):
                    continue
                raw_sym = str(c.get("yf_ticker") or c.get("ticker") or c.get("symbol") or "").strip()
                c5 = str(c.get("code_5") or "").strip()
                c4 = str(c.get("code_4") or "").strip()
                code5 = normalize_code5(raw_sym=raw_sym, code_5=c5, code_4=c4)
                sym = normalize_hk_symbol(raw_sym=raw_sym, code_5=c5, code_4=c4)
                if not sym or not code5:
                    continue
                name = str(c.get("name") or names.get(code5) or code5).strip()
                sector = str(c.get("sector") or sectors.get(code5) or default_sector).strip()
                names.setdefault(code5, name)
                sectors.setdefault(code5, sector)
                items.append({
                    "symbol": sym,
                    "code5": code5,
                    "name": name,
                    "sector": sector,
                    "board": board,
                    "board_label": board_label,
                })
            return items, names, sectors

        for k, v in raw.items():
            key_norm = str(k).strip().lower()
            if key_norm in META_KEYS:
                continue
            code5 = normalize_code5(raw_sym=str(k))
            sym = normalize_hk_symbol(raw_sym=str(k))
            if not code5 or not sym:
                continue
            if isinstance(v, str):
                items.append({
                    "symbol": sym,
                    "code5": code5,
                    "name": v.strip() or code5,
                    "sector": sectors.get(code5, default_sector),
                    "board": board,
                    "board_label": board_label,
                })
            elif isinstance(v, dict):
                name = str(v.get("name") or names.get(code5) or code5).strip()
                sector = str(v.get("sector") or sectors.get(code5) or default_sector).strip()
                items.append({
                    "symbol": sym,
                    "code5": code5,
                    "name": name,
                    "sector": sector,
                    "board": board,
                    "board_label": board_label,
                })
    elif isinstance(raw, list):
        for c in raw:
            if not isinstance(c, dict):
                continue
            raw_sym = str(c.get("yf_ticker") or c.get("ticker") or c.get("symbol") or "").strip()
            c5 = str(c.get("code_5") or "").strip()
            c4 = str(c.get("code_4") or "").strip()
            code5 = normalize_code5(raw_sym=raw_sym, code_5=c5, code_4=c4)
            sym = normalize_hk_symbol(raw_sym=raw_sym, code_5=c5, code_4=c4)
            if not sym or not code5:
                continue
            items.append({
                "symbol": sym,
                "code5": code5,
                "name": str(c.get("name") or code5).strip(),
                "sector": str(c.get("sector") or default_sector).strip(),
                "board": board,
                "board_label": board_label,
            })

    return items, names, sectors


def build_watchlist() -> list[dict]:
    scoped_names, global_names = load_scoped_override_map(STOCK_NAMES_PATH)
    scoped_sectors, global_sectors = load_scoped_override_map(STOCK_SECTORS_PATH)

    robotics_items, robotics_names, robotics_sectors = load_json_watchlist(
        ROBOTICS_PATH,
        board="robotics",
        board_label="機器人板塊",
        default_sector="機器人",
    )
    biotech_items, biotech_names, biotech_sectors = load_json_watchlist(
        HSBIO_PATH,
        board="biotech",
        board_label="醫藥科技板塊",
        default_sector="生科醫藥 (HSBIO)",
    )
    shipping_items, shipping_names, shipping_sectors = load_json_watchlist(
        SHIPPING_PATH,
        board="shipping",
        board_label="航運板塊",
        default_sector="航運/港口",
    )
    insurance_items, insurance_names, insurance_sectors = load_json_watchlist(
        INSURANCE_PATH,
        board="insurance",
        board_label="保險板塊",
        default_sector="保險",
    )

    board_bundles = [
        ("biotech", biotech_items, biotech_names, biotech_sectors),
        ("robotics", robotics_items, robotics_names, robotics_sectors),
        ("shipping", shipping_items, shipping_names, shipping_sectors),
        ("insurance", insurance_items, insurance_names, insurance_sectors),
    ]

    boards_by_sym: dict[str, list[str]] = {}
    for board, items, _, _ in board_bundles:
        for it in items:
            sym = it["symbol"].upper()
            boards_by_sym.setdefault(sym, [])
            if board not in boards_by_sym[sym]:
                boards_by_sym[sym].append(board)

    for sym, b_list in boards_by_sym.items():
        if len(b_list) > 1:
            print(f"[CONFLICT] {sym} 同時出現在 {b_list}，將依優先級 {BOARD_PRIORITY} 決定歸屬")

    seen_syms: set[str] = set()
    board_counts: dict[str, int] = {b: 0 for b in BOARD_PRIORITY}
    watchlist: list[dict] = []

    for board in BOARD_PRIORITY:
        bundle = next((b for b in board_bundles if b[0] == board), None)
        if not bundle:
            continue
        _, items, b_names, b_sectors = bundle
        for item in items:
            sym = item["symbol"].upper()
            if sym in seen_syms:
                continue
            seen_syms.add(sym)
            board_counts[board] = board_counts.get(board, 0) + 1
            code5 = item.get("code5") or normalize_code5(raw_sym=sym)

            name = (
                scoped_names.get((board, code5))
                or b_names.get(code5)
                or global_names.get(code5)
                or item["name"]
            )
            sector = (
                scoped_sectors.get((board, code5))
                or b_sectors.get(code5)
                or global_sectors.get(code5)
                or item.get("sector", "其他")
            )
            watchlist.append({
                "symbol": sym,
                "name": name,
                "sector": sector,
                "board": board,
                "board_label": item["board_label"],
            })

    if MAX_STOCKS > 0:
        watchlist = watchlist[:MAX_STOCKS]

    print(
        f"[INFO] 載入完成：機器人 {board_counts.get('robotics', 0)} 檔，"
        f"醫藥科技 {board_counts.get('biotech', 0)} 檔，"
        f"航運 {board_counts.get('shipping', 0)} 檔，"
        f"保險 {board_counts.get('insurance', 0)} 檔"
    )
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
    cond_wave = macro_bull & short_bull & (high >= ema_f2 * 0.99) & (close > ema_f1) & green & (~cond_buy)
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
        "price": round(float(close.iloc[i]), 3),
        "channel": ch,
        "volume": vol_state,
        "signal": sig,
    }


def calc_rs_score(df_1d: pd.DataFrame) -> float | None:
    if df_1d is None or df_1d.empty or len(df_1d) < 63:
        return None
    close = df_1d["Close"].dropna()
    if len(close) < 63:
        return None

    last = float(close.iloc[-1])

    def ret_n(days: int) -> float:
        base = float(close.iloc[-(days + 1)]) if len(close) > days else float(close.iloc[0])
        return (last / base - 1.0) if base > 0 else 0.0

    r_3m = ret_n(63)
    r_6m = ret_n(126)
    r_9m = ret_n(189)
    r_12m = ret_n(252)
    return 0.4 * r_3m + 0.2 * r_6m + 0.2 * r_9m + 0.2 * r_12m


def build_item(item: dict) -> tuple[dict, float | None]:
    ticker = item["symbol"]
    df_5m = fetch_ohlcv(ticker, "5d", "5m")
    df_1h = fetch_ohlcv(ticker, "60d", "60m")
    df_1d = fetch_ohlcv(ticker, "2y", "1d")
    df_1w = fetch_ohlcv(ticker, "5y", "1wk")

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

    rs_score = calc_rs_score(df_1d)
    payload_item = {
        "ticker": ticker,
        "name": item["name"],
        "sector": item.get("sector", "其他"),
        "board": item.get("board", "biotech"),
        "board_label": item.get("board_label", "醫藥科技板塊"),
        "rs_rating": None,
        "rs_score_pct": round(rs_score * 100, 2) if rs_score is not None else None,
        "timeframes": [
            {"tf": "5 分鐘", **calc_tf(df_5m)},
            {"tf": "4 小時", **calc_tf(df_4h)},
            {"tf": "日線", **calc_tf(df_1d)},
            {"tf": "週線", **calc_tf(df_1w)},
        ],
    }
    return payload_item, rs_score


def attach_rs_ratings(records: list[tuple[dict, float | None]]) -> None:
    valid = [(item, score) for item, score in records if score is not None]
    if not valid:
        return
    ordered = sorted(valid, key=lambda x: x[1])
    n = len(ordered)
    for idx, (item, _) in enumerate(ordered):
        pct = (idx + 1) / n
        item["rs_rating"] = max(1, min(99, int(round(pct * 99))))


def main():
    watchlist = build_watchlist()
    now_hkt = datetime.now(TZ).strftime("%Y-%m-%d %H:%M HKT")
    records_by_sym: dict[str, tuple[dict, float | None]] = {}

    with ThreadPoolExecutor(max_workers=WORKERS) as executor:
        futures = {
            executor.submit(build_item, w): w["symbol"]
            for w in watchlist
        }
        done = 0
        for fut in as_completed(futures):
            sym = futures[fut]
            done += 1
            try:
                records_by_sym[sym] = fut.result()
            except Exception as e:
                print(f"[ERR] {done}/{len(watchlist)} {sym}: {e}")

    ordered_records = [
        records_by_sym[w["symbol"]]
        for w in watchlist
        if w["symbol"] in records_by_sym
    ]
    attach_rs_ratings(ordered_records)

    items = [item for item, _ in ordered_records]
    robotics_items = [x for x in items if x.get("board") == "robotics"]
    biotech_items = [x for x in items if x.get("board") == "biotech"]
    shipping_items = [x for x in items if x.get("board") == "shipping"]
    insurance_items = [x for x in items if x.get("board") == "insurance"]

    first = items[0] if items else {
        "ticker": "9880.HK",
        "name": "優必選",
        "sector": "本體",
        "board": "robotics",
        "board_label": "機器人板塊",
        "timeframes": [],
    }

    payload = {
        "ticker": first["ticker"],
        "name": first["name"],
        "timezone": "Asia/Hong_Kong",
        "updated_at": now_hkt,
        "source": (
            "data/robotics_dashboard.json + data/hsbio.json + "
            "data/shipping_dashboard.json + data/insurance_dashboard.json"
        ),
        "count": len(items),
        "robotics_count": len(robotics_items),
        "biotech_count": len(biotech_items),
        "shipping_count": len(shipping_items),
        "insurance_count": len(insurance_items),
        "timeframes": first["timeframes"],
        "boards": {
            "robotics": robotics_items,
            "biotech": biotech_items,
            "shipping": shipping_items,
            "insurance": insurance_items,
        },
        "items": items,
    }

    os.makedirs("docs", exist_ok=True)
    with open("docs/data.json", "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    main()
