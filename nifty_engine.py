"""
NIFTY 50 Adaptive Options Bot — Live Engine + NSE Option Chain Radar + QuantDesk + ₹10L Paper Trading
Two Independent Bots with Separate Journals:
  1. nifty_h1_intraday   : H1 Intraday (09:15-15:15 IST, ZERO overnight gap risk | 2Y PF 1.23, PSR 98.3%, DSR 86.8%)
  2. nifty_1d_positional : 1D Positional NoBearCall (Uptrend=BullPutSpread, Sideways=VRP_Condor, Downtrend=CASH | OOS26 PF 1.88)
"""
import os
import json
import math
import time
import requests
import numpy as np
import pandas as pd
from datetime import datetime, timezone, timedelta
from scipy.stats import norm
from quantdesk import volatility as qd_vol, stat_arb as qd_sa, options as qd_opt

BASE = os.path.dirname(os.path.abspath(__file__))
IST = timezone(timedelta(hours=5, minutes=30))
YUA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36"}
NSE_HEADERS = {**YUA, "Accept": "application/json, text/plain, */*", "Referer": "https://www.nseindia.in/option-chain"}

BOTS = {
    "nifty_h1_intraday": {
        "id": "nifty_h1_intraday",
        "name": "Bot 1: NIFTY H1 Intraday (09:15-15:15 IST)",
        "short": "H1_Intraday",
        "tf": "1h",
        "intraday": True,
        "journal_file": "nifty_journal_h1.json",
        "badge": "2Y PF 1.23 | +18.2% | MaxDD 5.9% | PSR 98.3% | DSR 86.8% | ZERO Overnight Risk",
    },
    "nifty_1d_positional": {
        "id": "nifty_1d_positional",
        "name": "Bot 2: NIFTY 1D Positional (NoBearCall)",
        "short": "1D_NoBearCall",
        "tf": "1d",
        "intraday": False,
        "default_expiry": "AUTO",
        "hold_days": 5,
        "journal_file": "nifty_journal_1d.json",
        "badge": "5Y PF 1.33 | +12.9% | MaxDD 8.7% | OOS26 PF 2.26",
    },
    "nifty_next_weekly": {
        "id": "nifty_next_weekly",
        "name": "Bot 3: NIFTY Next-Weekly (14 DTE / 7d)",
        "short": "Next_Weekly",
        "tf": "1d",
        "intraday": False,
        "default_expiry": "NEXT",
        "hold_days": 7,
        "journal_file": "nifty_journal_next_weekly.json",
        "badge": "5Y PF 1.41 | +11.0% | MaxDD 6.5% | 2x Cost PF 1.19 | OOS26 PF 2.23",
    },
}


def is_nse_market_open(now_ist: datetime | None = None) -> bool:
    d = now_ist or datetime.now(IST)
    if d.weekday() >= 5:
        return False
    hm = d.hour * 60 + d.minute
    return (9 * 60 + 15) <= hm <= (15 * 60 + 30)


def get_nse_nifty_lot(dt: datetime | None = None) -> int:
    d = dt or datetime.now(IST)
    if d.year < 2024 or (d.year == 2024 and d.month < 4):
        return 50
    if d.year == 2024 and (d.month < 11 or (d.month == 11 and d.day < 21)):
        return 25
    if d.year < 2025 or (d.year == 2025 and (d.month < 12 or d.day < 31)):
        return 75
    return 65


def nse_option_charges(sell_px: float, buy_px: float, qty: int, legs: int = 2) -> float:
    brok = 40.0 * legs
    stt = 0.001 * (sell_px * qty)
    exch = 0.00055 * ((sell_px + buy_px) * qty)
    slip = 0.01 * ((sell_px + buy_px) * qty)
    return brok + stt + exch + slip


def bs_price(S: float, K: float, T: float, sigma: float, ot: str) -> float:
    if T <= 1e-6 or sigma <= 1e-6:
        return max(0.0, S - K) if ot == "C" else max(0.0, K - S)
    d1 = (math.log(S / K) + 0.5 * sigma * sigma * T) / (sigma * math.sqrt(T))
    d2 = d1 - sigma * math.sqrt(T)
    return float(S * norm.cdf(d1) - K * norm.cdf(d2)) if ot == "C" else float(K * norm.cdf(-d2) - S * norm.cdf(-d1))


def get_bot_cfg(bot_id: str = "nifty_h1_intraday") -> dict:
    return BOTS.get(bot_id, BOTS["nifty_h1_intraday"])


_PG_POOL = None


def _pg_pool():
    """Thread-safe psycopg2 pool (lazy init, table created once)."""
    global _PG_POOL
    db_url = os.environ.get("DATABASE_URL", "").strip()
    if not db_url:
        return None
    if _PG_POOL is None:
        from psycopg2.pool import ThreadedConnectionPool
        _PG_POOL = ThreadedConnectionPool(1, 10, db_url)
        conn = _PG_POOL.getconn()
        ok = False
        try:
            with conn.cursor() as cur:
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS nifty_journals (
                        bot_id TEXT PRIMARY KEY,
                        data JSONB NOT NULL,
                        updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                    )
                """)
            conn.commit()
            ok = True
        finally:
            _PG_POOL.putconn(conn, close=not ok)
    return _PG_POOL


def _pg_conn():
    """Kept for compatibility - opens a plain connection (not pooled)."""
    db_url = os.environ.get("DATABASE_URL", "").strip()
    if not db_url:
        return None
    import psycopg2
    conn = psycopg2.connect(db_url)
    with conn.cursor() as cur:
        cur.execute("""
            CREATE TABLE IF NOT EXISTS nifty_journals (
                bot_id TEXT PRIMARY KEY,
                data JSONB NOT NULL,
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
        """)
    conn.commit()
    return conn


def storage_backend() -> str:
    return "PostgreSQL" if os.environ.get("DATABASE_URL", "").strip() else "Local JSON"


def load_journal(bot_id: str = "nifty_h1_intraday") -> dict:
    cfg = get_bot_cfg(bot_id)
    default_j = {
        "capital": 1000000.0,
        "auto_mode": False,
        "auto_lots": 0,
        "auto_expiry": cfg.get("default_expiry", "AUTO"),
        "open_pos": None,
        "closed": [],
    }
    pool = _pg_pool()
    if pool is not None:
        conn = pool.getconn()
        ok = False
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT data FROM nifty_journals WHERE bot_id = %s", (cfg["id"],))
                row = cur.fetchone()
            ok = True
            if row and row[0]:
                return row[0] if isinstance(row[0], dict) else json.loads(row[0])
            return default_j
        finally:
            pool.putconn(conn, close=not ok)
    p = os.path.join(BASE, cfg["journal_file"])
    if os.path.exists(p):
        with open(p, "r", encoding="utf-8") as f:
            return json.load(f)
    return default_j


def save_journal(data: dict, bot_id: str = "nifty_h1_intraday"):
    cfg = get_bot_cfg(bot_id)
    pool = _pg_pool()
    if pool is not None:
        conn = pool.getconn()
        ok = False
        try:
            payload = json.dumps(data, default=str)
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO nifty_journals (bot_id, data, updated_at)
                    VALUES (%s, %s::jsonb, NOW())
                    ON CONFLICT (bot_id) DO UPDATE SET data = EXCLUDED.data, updated_at = NOW()
                    """,
                    (cfg["id"], payload),
                )
            conn.commit()
            ok = True
            return
        finally:
            pool.putconn(conn, close=not ok)
    p = os.path.join(BASE, cfg["journal_file"])
    with open(p, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, default=str)


def get_bots_summary() -> list[dict]:
    out = []
    for bid, cfg in BOTS.items():
        j = load_journal(bid)
        closed = j.get("closed", [])
        realized = sum(t.get("pnl", 0.0) for t in closed)
        op = j.get("open_pos")
        unr = float(op.get("unrealized_pnl", 0.0)) if op else 0.0
        cap = float(j.get("capital", 1000000.0))
        out.append({
            "id": bid,
            "name": cfg["name"],
            "short": cfg["short"],
            "tf": cfg["tf"],
            "badge": cfg["badge"],
            "journal_file": cfg["journal_file"],
            "capital": round(cap, 2),
            "equity": round(cap + realized + unr, 2),
            "realized_pnl": round(realized, 2),
            "unrealized_pnl": round(unr, 2),
            "auto_mode": bool(j.get("auto_mode", False)),
            "open_strat": op.get("strat") if op else None,
            "closed_count": len(closed),
        })
    return out


def _add_indicators(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    c, h, l = df["close"], df["high"], df["low"]
    df["ema20"] = c.ewm(span=20, adjust=False).mean()
    df["ema50"] = c.ewm(span=50, adjust=False).mean()
    df["ema200"] = c.ewm(span=200, adjust=False).mean()
    pc = c.shift(1)
    tr = pd.concat([h - l, (h - pc).abs(), (l - pc).abs()], axis=1).max(axis=1)
    df["atr14"] = tr.ewm(alpha=1.0 / 14, adjust=False).mean()
    df["atr50"] = tr.ewm(alpha=1.0 / 50, adjust=False).mean()
    up, dn = h.diff(), -l.diff()
    pdm = pd.Series(np.where((up > dn) & (up > 0), up, 0.0), index=df.index)
    ndm = pd.Series(np.where((dn > up) & (dn > 0), dn, 0.0), index=df.index)
    a = df["atr14"].replace(0, np.nan)
    pdi = 100.0 * pdm.ewm(alpha=1.0 / 14, adjust=False).mean() / a
    ndi = 100.0 * ndm.ewm(alpha=1.0 / 14, adjust=False).mean() / a
    dx = 100.0 * (pdi - ndi).abs() / (pdi + ndi).replace(0, np.nan)
    df["adx14"] = dx.ewm(alpha=1.0 / 14, adjust=False).mean().fillna(20.0)
    df["er21"] = ((c - c.shift(21)).abs() / c.diff().abs().rolling(21).sum().replace(0, np.nan)).fillna(0.20)

    # Supertrend (10, 3.0)
    hv, lv, cv, av = h.values, l.values, c.values, df["atr14"].fillna(c.iloc[0] * 0.01).values
    hl2 = (hv + lv) * 0.5
    ub, lb = hl2 + 3.0 * av, hl2 - 3.0 * av
    fub, flb = ub.copy(), lb.copy()
    st = np.ones(len(df), dtype=int)
    for i in range(1, len(df)):
        fub[i] = ub[i] if (ub[i] < fub[i - 1] or cv[i - 1] > fub[i - 1]) else fub[i - 1]
        flb[i] = lb[i] if (lb[i] > flb[i - 1] or cv[i - 1] < flb[i - 1]) else flb[i - 1]
        st[i] = (-1 if cv[i] < flb[i] else 1) if st[i - 1] == 1 else (1 if cv[i] > fub[i] else -1)
    df["st"] = st
    return df


_TTL_CACHE: dict = {}


def _ttl_cached(key, ttl: float, fn, force: bool = False):
    """Small in-process TTL cache: one NSE/Yahoo round trip serves all 3 bots + UI polls."""
    now = time.time()
    hit = _TTL_CACHE.get(key)
    if not force and hit is not None and (now - hit[0]) < ttl:
        return hit[1]
    try:
        val = fn()
    except Exception:
        if hit is not None:
            return hit[1]          # stale-while-error: keep serving last good data
        raise
    _TTL_CACHE[key] = (now, val)
    return val


def _candles_args(interval: str) -> tuple[str, str]:
    return {"5m": ("60d", "5m"), "15m": ("60d", "15m"), "30m": ("60d", "30m"),
            "1h": ("730d", "1h"), "1d": ("5y", "1d")}.get(interval, ("730d", "1h"))


def _fetch_nifty_candles_uncached(interval: str = "1h") -> tuple[pd.DataFrame, float]:
    rng, yint = _candles_args(interval)
    r = requests.get(
        "https://query1.finance.yahoo.com/v8/finance/chart/%5ENSEI",
        params={"range": rng, "interval": yint},
        headers=YUA,
        timeout=15,
    )
    r.raise_for_status()
    res = r.json()["chart"]["result"][0]
    ts = res["timestamp"]
    q = res["indicators"]["quote"][0]
    df = pd.DataFrame({
        "timestamp": pd.to_datetime(ts, unit="s", utc=True).tz_convert("Asia/Kolkata").tz_localize(None),
        "open": q["open"], "high": q["high"], "low": q["low"], "close": q["close"], "volume": q["volume"],
    }).dropna(subset=["open", "high", "low", "close"]).reset_index(drop=True)

    vix_val = 0.14
    try:
        rv = requests.get(
            "https://query1.finance.yahoo.com/v8/finance/chart/%5EINDIAVIX",
            params={"range": "1mo", "interval": "1d"},
            headers=YUA,
            timeout=8,
        )
        if rv.status_code == 200:
            v_closes = [x for x in rv.json()["chart"]["result"][0]["indicators"]["quote"][0]["close"] if x]
            if v_closes:
                vix_val = max(min(float(v_closes[-1]) / 100.0, 0.60), 0.08)
    except Exception:
        pass

    return _add_indicators(df), vix_val


def fetch_nifty_candles(interval: str = "1h") -> tuple[pd.DataFrame, float]:
    ttl = 20.0 if interval in ("5m", "15m", "30m", "1h") else 45.0
    return _ttl_cached(("candles", interval), ttl, lambda: _fetch_nifty_candles_uncached(interval))


def _resolve_expiry(exps: list[str], choice: str | None) -> str | None:
    if not exps:
        return None
    if not choice or choice in ("AUTO", "NEAREST"):
        return exps[0]
    if choice == "NEXT":
        return exps[1] if len(exps) > 1 else exps[0]
    if choice == "MONTHLY":
        by_m = {}
        today = datetime.now(IST).date()
        for e in exps:
            try:
                dt = datetime.strptime(e, "%d-%b-%Y").date()
                by_m[(dt.year, dt.month)] = max(by_m.get((dt.year, dt.month), dt), dt)
            except Exception:
                continue
        for dt in sorted(by_m.values()):
            if (dt - today).days >= 5:
                return dt.strftime("%d-%b-%Y")
        return exps[0]
    return choice if choice in exps else exps[0]


def _fetch_nse_chain_radar_uncached(spot: float, vix: float, expiry: str | None = None) -> dict:
    """Fetch live NSE NIFTY Option Chain PCR, Put/Call Walls, ATM IV, Expiries, and near-ATM OI bars."""
    out = {"pcr": None, "put_wall": None, "call_wall": None, "atm_iv_pct": round(vix * 100.0, 2),
           "expiry": None, "expiries": [], "dte": 7, "oi_near_atm": [], "chain_grid": {}}
    try:
        s = requests.Session()
        s.headers.update(NSE_HEADERS)
        s.get("https://www.nseindia.in/", timeout=10)
        cinfo = s.get("https://www.nseindia.in/api/option-chain-contract-info", params={"symbol": "NIFTY"}, timeout=10).json()
        exps = cinfo.get("expiryDates") or []
        if not exps:
            return out
        out["expiries"] = exps
        chosen = _resolve_expiry(exps, expiry)
        out["expiry"] = chosen
        try:
            out["dte"] = max((datetime.strptime(chosen, "%d-%b-%Y").date() - datetime.now(IST).date()).days, 1)
        except Exception:
            out["dte"] = 7
        rec = s.get("https://www.nseindia.in/api/option-chain-v3", params={"type": "Indices", "symbol": "NIFTY", "expiry": chosen}, timeout=12).json().get("records", {})
        call_oi, put_oi, grid = {}, {}, {}
        for row in rec.get("data") or []:
            k = row.get("strikePrice")
            if k is None:
                continue
            ce, pe = row.get("CE") or {}, row.get("PE") or {}
            grid[float(k)] = {"ce": ce, "pe": pe}
            call_oi[float(k)] = float(ce.get("openInterest") or 0.0)
            put_oi[float(k)] = float(pe.get("openInterest") or 0.0)
        tot_c, tot_p = sum(call_oi.values()), sum(put_oi.values())
        if tot_c > 0:
            out["pcr"] = round(tot_p / tot_c, 2)
        low_p = {k: v for k, v in put_oi.items() if k <= spot}
        high_c = {k: v for k, v in call_oi.items() if k >= spot}
        if low_p:
            out["put_wall"] = int(max(low_p, key=low_p.get))
        if high_c:
            out["call_wall"] = int(max(high_c, key=high_c.get))
        if grid:
            atm = min(grid.keys(), key=lambda k: abs(k - spot))
            civ = float(grid[atm]["ce"].get("impliedVolatility") or 0.0)
            piv = float(grid[atm]["pe"].get("impliedVolatility") or 0.0)
            if civ > 0 and piv > 0:
                out["atm_iv_pct"] = round(0.5 * (civ + piv), 2)
            near_strikes = sorted(sorted(grid.keys(), key=lambda k: abs(k - spot))[:11])
            out["oi_near_atm"] = [
                {
                    "strike": int(k),
                    "ce_oi": int(call_oi.get(k, 0)),
                    "pe_oi": int(put_oi.get(k, 0)),
                    "is_atm": (k == atm),
                    "is_call_wall": (int(k) == out["call_wall"]),
                    "is_put_wall": (int(k) == out["put_wall"]),
                }
                for k in near_strikes
            ]
        out["chain_grid"] = grid
    except Exception:
        pass
    return out


def compute_market_view(df: pd.DataFrame, spot: float, radar: dict) -> dict:
    """Ported from options-strategy-radar: compute Detected Market View, Confidence%, and reasons."""
    latest = df.iloc[-1]
    e20, e50 = float(latest["ema20"]), float(latest["ema50"])
    c = df["close"]
    d = c.diff()
    ag = d.clip(lower=0).ewm(alpha=1.0 / 14, adjust=False).mean().iloc[-1]
    al = (-d.clip(upper=0)).ewm(alpha=1.0 / 14, adjust=False).mean().iloc[-1]
    rsi14 = round(100.0 - 100.0 / (1.0 + ag / max(al, 1e-9)), 1)

    dir_score, vol_score, why = 0.0, 0.0, []
    pcr = radar.get("pcr")
    if pcr is not None:
        if pcr >= 1.30: dir_score += 2.0; why.append(f"PCR {pcr}: put writers dominate (bullish bias)")
        elif pcr >= 1.10: dir_score += 1.0; why.append(f"PCR {pcr}: mildly bullish positioning")
        elif pcr <= 0.70: dir_score -= 2.0; why.append(f"PCR {pcr}: call writers dominate (bearish bias)")
        elif pcr <= 0.90: dir_score -= 1.0; why.append(f"PCR {pcr}: mildly bearish positioning")
    pw, cw = radar.get("put_wall"), radar.get("call_wall")
    if pw and cw and cw > pw:
        pos = (spot - pw) / (cw - pw)
        if pos > 0.82: dir_score -= 1.0; why.append(f"Spot near {cw:,} Call-Wall resistance")
        elif pos < 0.18: dir_score += 1.0; why.append(f"Spot near {pw:,} Put-Wall support")

    if spot > e20 > e50: dir_score += 2.0; why.append("Price above 20/50 EMA — uptrend intact")
    elif spot < e20 < e50: dir_score -= 2.0; why.append("Price below 20/50 EMA — downtrend intact")
    elif spot > e50: dir_score += 1.0; why.append("Price holding above 50 EMA")
    else: dir_score -= 1.0; why.append("Price below 50 EMA")

    if rsi14 >= 68: dir_score -= 0.5; why.append(f"RSI {rsi14}: overbought, chase risk")
    elif rsi14 >= 55: dir_score += 0.5; why.append(f"RSI {rsi14}: positive momentum")
    elif rsi14 <= 32: dir_score += 0.5; why.append(f"RSI {rsi14}: oversold, fresh shorts risky")
    elif rsi14 <= 45: dir_score -= 0.5; why.append(f"RSI {rsi14}: weak momentum")

    atm_iv = float(radar.get("atm_iv_pct") or 14.0)
    iv_low, iv_high = atm_iv < 12.5, atm_iv > 16.5
    if iv_high: vol_score += 1.5; why.append(f"ATM IV {atm_iv}%: premiums rich (selling regime)")
    elif iv_low: vol_score -= 1.0; why.append(f"ATM IV {atm_iv}%: premiums cheap")
    else: why.append(f"ATM IV {atm_iv}%: balanced volatility")

    if iv_low and abs(dir_score) <= 1.5:
        view, view_label = "volatile", "Low IV / Neutral — Breakout Candidate"
    elif dir_score >= 1.8:
        view, view_label = "bullish", "Bullish"
    elif dir_score <= -1.8:
        view, view_label = "bearish", "Bearish"
    elif iv_high:
        view, view_label = "neutral", "Range-bound with rich premiums"
    elif dir_score > 0.4:
        view, view_label = "bullish", "Mildly Bullish"
    elif dir_score < -0.4:
        view, view_label = "bearish", "Mildly Bearish"
    else:
        view, view_label = "neutral", "Neutral / Mixed Signals"

    conf = round(min(vol_score / 3.0, 1.0) * 100) if view == "volatile" else round(min(abs(dir_score) / 4.5, 1.0) * 100)
    indicators = {
        "ema20": round(e20, 2),
        "ema50": round(e50, 2),
        "ema200": round(float(latest["ema200"]), 2),
        "supertrend": "BULL" if int(latest["st"]) == 1 else "BEAR",
        "rsi14": float(rsi14),
        "adx14": round(float(latest["adx14"]), 1),
        "er21": round(float(latest["er21"]), 2),
        "atr14": round(float(latest["atr14"]), 1),
        "pcr": pcr,
        "atm_iv": round(atm_iv, 2),
    }
    return {"view": view, "view_label": view_label, "confidence": conf, "dir_score": round(dir_score, 1), "rsi14": float(rsi14), "indicators": indicators, "why": why}


def select_nifty_strategy(row: pd.Series, vix: float, cfg: dict) -> dict:
    """
    Backtest-Proven NIFTY Regime Router:
      - Uptrend   -> Bull_Put_Spread (5Y PF 1.27, WR 66.3%)
      - Sideways  -> VRP_Iron_Condor (5Y PF 1.47-2.21, WR 69.4%)
      - Downtrend -> NO_TRADE_CASH (Bear Call & Bear Put bled on NIFTY)
    """
    S = float(row["close"])
    adxv, er = float(row["adx14"]), float(row["er21"])
    st, e200 = int(row["st"]), float(row["ema200"])
    hv = (vix >= 0.16) or (float(row["atr14"]) > 1.25 * float(row["atr50"]))
    hold_days = int(cfg.get("hold_days") or (1 if cfg["intraday"] else 5))

    if st == 1 and S > e200 and 0.09 <= vix <= 0.35 and adxv >= 18.0:
        Ks = round(S * (0.997 if cfg["intraday"] else 0.99) / 50) * 50
        Kl = Ks - (250 if cfg["intraday"] else 300)
        return {
            "regime": "UPTREND", "strat": "Bull_Put_Spread", "hold_days": hold_days,
            "action": f"SELL {Ks:,} PE / BUY {Kl:,} PE",
            "tp": "65% credit", "sl": "1.75x credit",
            "switch_next": "If Supertrend flips DOWN -> Exit & wait in CASH (no Bear Call on NIFTY)",
        }
    if hv and adxv < 22.0 and er < 0.20:
        w = 0.015 if cfg["intraday"] else 0.025
        Kcs, Kcl = round(S * (1 + w) / 50) * 50, round(S * (1 + w + 0.015) / 50) * 50
        Kps, Kpl = round(S * (1 - w) / 50) * 50, round(S * (1 - w - 0.015) / 50) * 50
        return {
            "regime": "SIDEWAYS_CHOP", "strat": "VRP_Iron_Condor", "hold_days": hold_days,
            "action": f"SELL {Kps:,}P/{Kcs:,}C (wings {Kpl:,}P/{Kcl:,}C)",
            "tp": "55% credit", "sl": "1.60x credit",
            "switch_next": "If ADX >= 22 -> Switch to Bull Put Spread or CASH",
        }
    if st == -1 and S < e200:
        return {
            "regime": "DOWNTREND_CASH", "strat": "NO_TRADE_CASH", "hold_days": 0,
            "action": "WAIT IN CASH — Bear Call/Put disabled on NIFTY (bled -8.6% to -17.5% in 5Y backtest)",
            "tp": "-", "sl": "-",
            "switch_next": "Wait for Uptrend (Bull Put Spread) or High-Vol Sideways (VRP Condor)",
        }
    return {
        "regime": "TRANSITION_WAIT", "strat": "NO_TRADE_CASH", "hold_days": 0,
        "action": "WAIT IN CASH — No clean NIFTY regime edge active",
        "tp": "-", "sl": "-",
        "switch_next": "Wait for Uptrend (ADX>=18) or Sideways Chop (HV & ADX<22 & ER<0.20)",
    }


def _opt_px(grid: dict, spot: float, K: float, T: float, iv: float, ot: str, side: int) -> float:
    cell = grid.get(float(K), {}).get("ce" if ot == "C" else "pe") if grid else None
    if cell:
        px = float(cell.get("bidprice" if side == -1 else "askPrice") or cell.get("lastPrice") or 0.0)
        if px > 0.5:
            return px
    return max(bs_price(spot, K, T, iv, ot), 2.0)


def build_nifty_legs(dec: dict, spot: float, iv: float, now_ts: datetime, qty: int, cfg: dict,
                     grid: dict, dte_override: int | None = None, expiry_label: str | None = None) -> list[dict]:
    sid = dec["strat"]
    if sid == "NO_TRADE_CASH":
        return []
    hold = max(int(dec.get("hold_days") or 1), 1)
    dte_days = float(dte_override) if dte_override else (3.0 if cfg["intraday"] else 7.0)
    if expiry_label:
        try:
            exp_dt = datetime.strptime(expiry_label, "%d-%b-%Y").replace(hour=15, minute=30)
            exp_iso = exp_dt.isoformat()
        except Exception:
            exp_iso = (now_ts + timedelta(days=hold)).isoformat()
    else:
        exp_iso = (now_ts + timedelta(days=hold)).isoformat()
    T = max(dte_days, 1.0) / 252.0

    def mk(side: int, ot: str, K: float) -> dict:
        px = _opt_px(grid, spot, K, T, iv, ot, side)
        return {"side": side, "type": ot, "strike": float(K), "expiry_iso": exp_iso, "qty": int(qty), "entry_px": round(px, 2)}

    if sid == "Bull_Put_Spread":
        Ks = round(spot * (0.997 if cfg["intraday"] else 0.99) / 50) * 50
        Kl = Ks - (250 if cfg["intraday"] else 300)
        return [mk(-1, "P", Ks), mk(1, "P", Kl)]
    if sid == "VRP_Iron_Condor":
        w = 0.015 if cfg["intraday"] else 0.025
        Kcs, Kcl = round(spot * (1 + w) / 50) * 50, round(spot * (1 + w + 0.015) / 50) * 50
        Kps, Kpl = round(spot * (1 - w) / 50) * 50, round(spot * (1 - w - 0.015) / 50) * 50
        return [mk(-1, "C", Kcs), mk(1, "C", Kcl), mk(-1, "P", Kps), mk(1, "P", Kpl)]
    return []


def compute_nifty_lots(legs_unit: list[dict], equity: float, lot_size: int, risk_pct: float = 0.03) -> int:
    if not legs_unit:
        return 1
    calls = sorted([l["strike"] for l in legs_unit if l["type"] == "C"])
    puts = sorted([l["strike"] for l in legs_unit if l["type"] == "P"])
    width = 300.0
    if len(puts) >= 2:
        width = abs(puts[-1] - puts[0])
    elif len(calls) >= 2:
        width = abs(calls[-1] - calls[0])
    cr_pt = sum(-l["side"] * l["entry_px"] for l in legs_unit)
    max_loss_lot = max((width - cr_pt) * lot_size, 3000.0)
    return min(max(int((equity * risk_pct) // max_loss_lot), 1), 6)


def fetch_nse_chain_radar(spot: float, vix: float, expiry: str | None = None) -> dict:
    return _ttl_cached(("radar", str(expiry or "AUTO")), 15.0,
                       lambda: _fetch_nse_chain_radar_uncached(spot, vix, expiry))


def price_legs(legs: list[dict], spot: float, iv: float, now_ts: datetime, grid: dict) -> float:
    total = 0.0
    for leg in legs:
        exp = datetime.fromisoformat(leg["expiry_iso"])
        rem_t = max((exp - now_ts).total_seconds() / (252.0 * 86400.0), 1e-5)
        px = _opt_px(grid, spot, leg["strike"], rem_t, iv, leg["type"], -leg["side"])
        total += leg["side"] * px * leg["qty"]
    return total


def compute_quantdesk_nifty(df: pd.DataFrame, spot: float, iv: float, open_pos: dict | None, now_ts: datetime, tf: str) -> dict:
    bars_yr = {"5m": 252 * 75, "15m": 252 * 25, "30m": 252 * 13, "1h": 252 * 7}.get(tf, 252)
    w = df.tail(30)
    pk = float(qd_vol.parkinson_vol(w["high"].values, w["low"].values, periods=bars_yr))
    gk = float(qd_vol.garman_klass_vol(w["open"].values, w["high"].values, w["low"].values, w["close"].values, periods=bars_yr))
    vrp = float(qd_vol.variance_risk_premium(iv, gk))
    hurst = float(qd_sa.hurst_exponent(np.log(df["close"].tail(120).values), max_lag=20))
    net_g = {"delta": 0.0, "gamma": 0.0, "vega": 0.0, "theta": 0.0}
    if open_pos and open_pos.get("legs"):
        for leg in open_pos["legs"]:
            T = max((datetime.fromisoformat(leg["expiry_iso"]) - now_ts).total_seconds() / (252.0 * 86400.0), 1.0 / 252.0)
            g = qd_opt.bs_greeks(spot, float(leg["strike"]), T, 0.07, iv, kind=("call" if leg["type"] == "C" else "put"))
            w_qty = float(leg["side"]) * float(leg["qty"])
            for k in net_g:
                net_g[k] += float(g[k]) * w_qty
    return {
        "parkinson_vol_pct": round(pk * 100.0, 2),
        "garman_klass_vol_pct": round(gk * 100.0, 2),
        "vrp_var_pts": round(vrp * 100.0, 2),
        "hurst": round(hurst, 3),
        "hurst_regime": "MEAN_REVERT" if hurst < 0.48 else ("TRENDING" if hurst > 0.55 else "RANDOM_WALK"),
        "portfolio_greeks": {k: round(v, 2) for k, v in net_g.items()},
    }


_TICK_ANCHOR: dict = {}


def _fetch_spot_live_uncached() -> float:
    r = requests.get("https://query1.finance.yahoo.com/v8/finance/chart/%5ENSEI",
                     params={"range": "1d", "interval": "1m"}, headers=YUA, timeout=8)
    r.raise_for_status()
    res = r.json()["chart"]["result"][0]
    md = res.get("meta") or {}
    px = md.get("regularMarketPrice")
    if px is None:
        closes = [c for c in res["indicators"]["quote"][0]["close"] if c is not None]
        px = closes[-1] if closes else 0.0
    return float(px)


def fetch_spot_live() -> float:
    return _ttl_cached(("spot_live",), 2.0, _fetch_spot_live_uncached)


def fast_tick(bot_id: str = "nifty_h1_intraday") -> dict:
    """Live ticker mark: anchor from last full state + delta*spot move (cheap, ~ms)."""
    cfg = get_bot_cfg(bot_id)
    journal = load_journal(cfg["id"])
    capital = float(journal.get("capital", 1000000.0))
    realized = sum(t.get("pnl", 0.0) for t in journal.get("closed", []))
    op = journal.get("open_pos")
    now_ist = datetime.now(IST).replace(tzinfo=None)
    out = {"bot_id": cfg["id"], "ts": now_ist.strftime("%H:%M:%S")}
    try:
        spot_live = fetch_spot_live()
    except Exception:
        spot_live = None
    out["spot"] = round(spot_live, 2) if spot_live else None
    if not op:
        out.update({"open": False, "unrealized_pnl": 0.0, "equity": round(capital + realized, 2)})
        return out
    a = _TICK_ANCHOR.get(cfg["id"])
    if a and spot_live:
        dS = spot_live - a["spot"]
        unreal = a["unreal"] + a["delta"] * dS + 0.5 * a["gamma"] * dS * dS
    else:
        unreal = float(op.get("unrealized_pnl") or 0.0)
    out.update({"open": True, "unrealized_pnl": round(unreal, 2),
                "equity": round(capital + realized + unreal, 2)})
    return out


def warm_caches() -> None:
    """Force-refresh the shared candles/radar caches so API + UI always answer from memory."""
    c1 = _fetch_nifty_candles_uncached("1h")
    _TTL_CACHE[("candles", "1h")] = (time.time(), c1)
    c2 = _fetch_nifty_candles_uncached("1d")
    _TTL_CACHE[("candles", "1d")] = (time.time(), c2)
    df, vix = c1
    spot = float(df.iloc[-1]["close"])
    exps = {"AUTO", "NEXT", "MONTHLY"}
    for bid in BOTS:
        try:
            j = load_journal(bid)
            op = j.get("open_pos") or {}
            lb = op.get("expiry_label")
            if lb:
                exps.add(lb)
        except Exception:
            pass
    for e in exps:
        try:
            r = _fetch_nse_chain_radar_uncached(spot, vix, e)
            _TTL_CACHE[("radar", str(e))] = (time.time(), r)
        except Exception:
            pass


def get_chart(tf: str = "1h") -> dict:
    """Chart-only candles for any supported timeframe (does not affect bot decision)."""
    tf = tf if tf in ("5m", "15m", "30m", "1h", "1d") else "1h"
    df, vix = fetch_nifty_candles(tf)
    tail = df.tail(600)
    candles = [
        {"time": int(pd.Timestamp(t).timestamp()), "open": float(o), "high": float(h),
         "low": float(lo), "close": float(c), "ema50": round(float(e50), 2), "ema200": round(float(e200), 2)}
        for t, o, h, lo, c, e50, e200 in zip(
            tail["timestamp"], tail["open"], tail["high"], tail["low"],
            tail["close"], tail["ema50"], tail["ema200"])
    ]
    return {"tf": tf, "candles": candles, "spot": round(float(df.iloc[-1]["close"]), 2)}


def get_live_state(interval: str | None = None, bot_id: str = "nifty_h1_intraday", expiry: str | None = None) -> dict:
    cfg = get_bot_cfg(bot_id)
    interval = interval or cfg["tf"]
    t0 = time.time()
    df, vix = fetch_nifty_candles(interval=interval)
    latest = df.iloc[-1]
    spot = float(latest["close"])
    journal = load_journal(cfg["id"])
    open_pos = journal.get("open_pos")
    exp_choice = expiry or (open_pos.get("expiry_label") if open_pos else None) or journal.get("auto_expiry") or cfg.get("default_expiry", "AUTO")
    radar = fetch_nse_chain_radar(spot, vix, expiry=exp_choice)
    live_iv = max(radar["atm_iv_pct"] / 100.0, 0.08)
    dec = select_nifty_strategy(latest, live_iv, cfg)
    latency_ms = int((time.time() - t0) * 1000)
    now_ts = datetime.now(IST).replace(tzinfo=None)

    if open_pos:
        cur_val = price_legs(open_pos["legs"], spot, live_iv, now_ts, radar["chain_grid"])
        entry_val = open_pos["entry_net_val"]
        entry_fees = open_pos.get("entry_fees", 0.0)
        est_exit_fees = 40.0 * len(open_pos["legs"])
        open_pos["cur_net_val"] = round(cur_val, 2)
        open_pos["est_exit_fees"] = round(est_exit_fees, 2)
        open_pos["total_est_cost"] = round(entry_fees + est_exit_fees, 2)
        open_pos["unrealized_pnl"] = round(cur_val - entry_val - entry_fees - est_exit_fees, 2)
        open_pos["spot_now"] = round(spot, 2)
        open_pos["iv_now"] = round(live_iv * 100.0, 2)
        try:
            save_journal(journal, cfg["id"])
        except Exception:
            pass

    closed = journal.get("closed", [])
    realized = sum(t.get("pnl", 0.0) for t in closed)
    total_fees = sum(t.get("fees", 0.0) for t in closed) + (open_pos.get("entry_fees", 0.0) if open_pos else 0.0)
    unrealized = open_pos["unrealized_pnl"] if open_pos else 0.0
    capital = float(journal.get("capital", 1000000.0))
    equity = capital + realized + unrealized
    qd = compute_quantdesk_nifty(df, spot, live_iv, open_pos, now_ts, interval)
    try:
        if open_pos:
            _TICK_ANCHOR[cfg["id"]] = {"spot": spot, "unreal": float(open_pos.get("unrealized_pnl") or 0.0),
                                        "delta": float(qd["portfolio_greeks"]["delta"]),
                                        "gamma": float(qd["portfolio_greeks"]["gamma"])}
        else:
            _TICK_ANCHOR.pop(cfg["id"], None)
    except Exception:
        pass
    market_view = compute_market_view(df, spot, radar)
    tail = df.tail(600)
    candles = [
        {"time": int(pd.Timestamp(t).timestamp()), "open": float(o), "high": float(h),
         "low": float(lo), "close": float(c), "ema50": round(float(e50), 2), "ema200": round(float(e200), 2)}
        for t, o, h, lo, c, e50, e200 in zip(
            tail["timestamp"], tail["open"], tail["high"], tail["low"],
            tail["close"], tail["ema50"], tail["ema200"])
    ]
    radar_clean = {k: v for k, v in radar.items() if k != "chain_grid"}
    return {
        "bot_id": cfg["id"], "bot_cfg": cfg, "bots_summary": get_bots_summary(), "tf": interval,
        "storage": storage_backend(), "feed_ok": True, "market_open": is_nse_market_open(), "latency_ms": latency_ms, "bot_working": True,
        "spot": round(spot, 2), "vix_pct": round(vix * 100.0, 2), "live_iv_pct": round(live_iv * 100.0, 2),
        "lot_size": get_nse_nifty_lot(), "adx14": round(float(latest["adx14"]), 1), "er21": round(float(latest["er21"]), 2),
        "supertrend": int(latest["st"]), "bar_time": str(latest["timestamp"]),
        "decision": dec, "market_view": market_view, "quantdesk": qd, "radar": radar_clean,
        "capital": round(capital, 2), "equity": round(equity, 2),
        "realized_pnl": round(realized, 2), "unrealized_pnl": round(unrealized, 2),
        "total_fees_paid": round(total_fees, 2), "auto_mode": journal.get("auto_mode", False),
        "open_pos": open_pos, "closed": list(reversed(closed[-50:])), "candles": candles,
    }


def set_paper_capital(capital: float, reset_journal: bool = False, bot_id: str = "nifty_h1_intraday") -> dict:
    j = load_journal(bot_id)
    j["capital"] = max(float(capital), 50000.0)
    if reset_journal:
        j["open_pos"] = None
        j["closed"] = []
    save_journal(j, bot_id)
    return {"ok": True, "bot_id": bot_id, "capital": j["capital"]}


def open_paper_trade(lots: int = 0, bot_id: str = "nifty_h1_intraday", expiry: str | None = None) -> dict:
    cfg = get_bot_cfg(bot_id)
    if not is_nse_market_open():
        return {"ok": False, "msg": "NSE Market is CLOSED (Mon–Fri 09:15–15:30 IST). Paper entries are blocked outside market hours."}
    j = load_journal(cfg["id"])
    if j.get("open_pos"):
        return {"ok": False, "msg": f"[{cfg['short']}] Already have an open position. Close it first."}
    df, vix = fetch_nifty_candles(cfg["tf"])
    latest = df.iloc[-1]
    spot = float(latest["close"])
    exp_choice = expiry or j.get("auto_expiry") or cfg.get("default_expiry", "AUTO")
    radar = fetch_nse_chain_radar(spot, vix, expiry=exp_choice)
    iv = max(radar["atm_iv_pct"] / 100.0, 0.08)
    dec = select_nifty_strategy(latest, iv, cfg)
    if dec["strat"] == "NO_TRADE_CASH":
        return {"ok": False, "msg": f"[{cfg['short']}] {dec['regime']}: {dec['action']}"}
    now_ts = datetime.now(IST).replace(tzinfo=None)
    lot_sz = get_nse_nifty_lot()
    if lots <= 0:
        unit_legs = build_nifty_legs(dec, spot, iv, now_ts, lot_sz, cfg, radar["chain_grid"], radar["dte"], radar["expiry"])
        lots = compute_nifty_lots(unit_legs, float(j.get("capital", 1000000.0)), lot_sz, risk_pct=0.03)
    qty = lots * lot_sz
    legs = build_nifty_legs(dec, spot, iv, now_ts, qty, cfg, radar["chain_grid"], radar["dte"], radar["expiry"])
    entry_val = sum(l["side"] * l["entry_px"] * l["qty"] for l in legs)
    sell_px = sum(l["entry_px"] for l in legs if l["side"] == -1)
    buy_px = sum(l["entry_px"] for l in legs if l["side"] == 1)
    fees = nse_option_charges(sell_px, buy_px, qty, legs=len(legs))
    j["open_pos"] = {
        "id": int(time.time()), "bot_id": cfg["id"],
        "entry_ts": now_ts.strftime("%Y-%m-%d %H:%M IST"), "expiry_label": radar["expiry"],
        "regime": dec["regime"], "strat": dec["strat"], "action": f"{lots}L ({qty}) | {radar['expiry'] or 'Wk'} | {dec['action']}",
        "tp_rule": dec["tp"], "sl_rule": dec["sl"], "hold_days": dec["hold_days"],
        "entry_spot": round(spot, 2), "entry_iv_pct": round(iv * 100.0, 2),
        "entry_net_val": round(entry_val, 2), "entry_fees": round(fees, 2),
        "cur_net_val": round(entry_val, 2), "unrealized_pnl": round(-fees, 2), "legs": legs,
    }
    save_journal(j, cfg["id"])
    return {"ok": True, "bot_id": cfg["id"], "open_pos": j["open_pos"]}


def close_paper_trade(reason: str = "MANUAL", notes: str = "", bot_id: str = "nifty_h1_intraday") -> dict:
    cfg = get_bot_cfg(bot_id)
    j = load_journal(cfg["id"])
    op = j.get("open_pos")
    if not op:
        return {"ok": False, "msg": f"[{cfg['short']}] No open position to close."}
    df, vix = fetch_nifty_candles(cfg["tf"])
    spot = float(df.iloc[-1]["close"])
    radar = fetch_nse_chain_radar(spot, vix, expiry=op.get("expiry_label"))
    iv = max(radar["atm_iv_pct"] / 100.0, 0.08)
    now_ts = datetime.now(IST).replace(tzinfo=None)
    cur_val = price_legs(op["legs"], spot, iv, now_ts, radar["chain_grid"])
    exit_fees = 40.0 * len(op["legs"])
    pnl = cur_val - op["entry_net_val"] - op.get("entry_fees", 0.0) - exit_fees
    j["closed"].append({
        "id": op["id"], "bot_id": cfg["id"], "entry_ts": op["entry_ts"],
        "exit_ts": now_ts.strftime("%Y-%m-%d %H:%M IST"),
        "regime": op["regime"], "strat": op["strat"], "action": op["action"],
        "entry_spot": op["entry_spot"], "exit_spot": round(spot, 2),
        "fees": round(op.get("entry_fees", 0.0) + exit_fees, 2),
        "pnl": round(pnl, 2), "reason": reason, "notes": notes,
    })
    j["open_pos"] = None
    save_journal(j, cfg["id"])
    return {"ok": True, "bot_id": cfg["id"], "pnl": round(pnl, 2)}
