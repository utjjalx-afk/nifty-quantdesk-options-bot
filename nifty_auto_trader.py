"""
NIFTY 50 Dual Auto Paper-Trader Daemon:
  - nifty_h1_intraday   : Enters during NSE hours (09:15-14:45 IST), force-closes at 15:15 IST (ZERO overnight risk)
  - nifty_1d_positional : Checks TP/SL once per closed 1D bar + 5-day max hold
"""
import os
import re
import threading
import time
from datetime import datetime
import nifty_engine as ne

INTERVAL = int(os.getenv("NIFTY_AUTO_INTERVAL_SEC", "60"))
BASE = os.path.dirname(os.path.abspath(__file__))
LOG_PATH = os.path.join(BASE, "nifty_auto_trader.log")

_state = {"running": False, "ticks": 0, "entries": 0, "exits": 0, "last_tick": None, "last_error": None, "bots": {}}


def _log(msg: str):
    line = f"{datetime.now(ne.IST).isoformat()} {msg}"
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def _parse_rule(rule: str):
    if not rule:
        return None
    m = re.search(r"([+-]?\d+(?:\.\d+)?)\s*%", str(rule).lower())
    if m:
        return abs(float(m.group(1))) / 100.0
    m = re.search(r"(\d+(?:\.\d+)?)\s*x", str(rule).lower())
    return abs(float(m.group(1))) if m else None


def _is_nse_open(now_ist: datetime) -> bool:
    if now_ist.weekday() >= 5:
        return False
    hm = now_ist.hour * 60 + now_ist.minute
    return (9 * 60 + 15) <= hm <= (15 * 60 + 25)


def tick_bot(bot_id: str) -> dict:
    cfg = ne.get_bot_cfg(bot_id)
    j = ne.load_journal(bot_id)
    if not j.get("auto_mode"):
        return {"action": "SKIP_AUTO_OFF", "bot": bot_id}

    now_ist = datetime.now(ne.IST)
    st = ne.get_live_state(cfg["tf"], bot_id=bot_id)
    bar = st.get("bar_time")
    op = st.get("open_pos")

    if op:
        pnl = float(op.get("unrealized_pnl") or 0.0)
        credit = -float(op.get("entry_net_val") or 0.0)
        tp_f = _parse_rule(op.get("tp_rule")) or 0.65
        sl_m = _parse_rule(op.get("sl_rule")) or 1.75
        hm = now_ist.hour * 60 + now_ist.minute
        reason = None
        if cfg["intraday"] and hm >= (15 * 60 + 15):
            reason = "AUTO_EOD_1515"
        elif credit > 0 and pnl >= tp_f * credit:
            reason = "AUTO_TP"
        elif credit > 0 and pnl <= -sl_m * credit:
            reason = "AUTO_SL"
        if reason:
            r = ne.close_paper_trade(reason, f"auto[{bot_id}]: pnl={pnl:.2f}", bot_id=bot_id)
            _state["exits"] += 1
            _log(f"[{bot_id}] EXIT {reason} pnl={r.get('pnl')}")
            return {"action": "EXIT", "bot": bot_id, "reason": reason, "pnl": r.get("pnl")}
        return {"action": "HOLD", "bot": bot_id, "pnl": round(pnl, 2)}

    if not _is_nse_open(now_ist):
        return {"action": "MARKET_CLOSED", "bot": bot_id}
    if cfg["intraday"] and (now_ist.hour * 60 + now_ist.minute) >= (14 * 60 + 45):
        return {"action": "SKIP_LATE_INTRADAY", "bot": bot_id}
    if j.get("auto_last_bar") == bar:
        return {"action": "WAIT_NEW_BAR", "bot": bot_id, "bar": bar}

    lots_cfg = int(j.get("auto_lots", 0))
    exp_cfg = j.get("auto_expiry") or cfg.get("default_expiry", "AUTO")
    r = ne.open_paper_trade(lots_cfg, bot_id=bot_id, expiry=exp_cfg)
    if r.get("ok"):
        j = ne.load_journal(bot_id)
        j["auto_last_bar"] = bar
        ne.save_journal(j, bot_id)
        _state["entries"] += 1
        _log(f"[{bot_id}] ENTRY bar={bar} strat={r['open_pos']['strat']}")
        return {"action": "ENTRY", "bot": bot_id, "strat": r["open_pos"]["strat"]}
    return {"action": "ENTRY_SKIPPED", "bot": bot_id, "msg": r.get("msg")}


def tick() -> dict:
    out = {}
    for bid in ("nifty_h1_intraday", "nifty_1d_positional", "nifty_next_weekly"):
        res = tick_bot(bid)
        out[bid] = res
        _state["bots"][bid] = res
    return out


def loop():
    _state["running"] = True
    while True:
        try:
            _state["ticks"] += 1
            _state["last_tick"] = datetime.now(ne.IST).isoformat()
            tick()
            _state["last_error"] = None
        except Exception as e:
            _state["last_error"] = f"{type(e).__name__}: {e}"
            _log(f"ERROR {_state['last_error']}")
        time.sleep(max(INTERVAL, 15))


def start():
    if _state["running"]:
        return
    threading.Thread(target=loop, name="nifty-auto-trader", daemon=True).start()
    _log("NIFTY dual auto-trader started")


def status() -> dict:
    return dict(_state)
