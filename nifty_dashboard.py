"""
NIFTY 50 QuantDesk + Option Strategy Radar Live Paper-Trading Dashboard (₹10,00,000 Capital)
Runs on http://127.0.0.1:8642
"""
import os
import json
import hmac
import hashlib
import secrets
from fastapi import FastAPI, Request, HTTPException, Depends
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel
import nifty_engine as ne
import nifty_auto_trader as nat

app = FastAPI(title="NIFTY QuantDesk Bot (₹10L Paper Trading)")
from fastapi.middleware.gzip import GZipMiddleware
app.add_middleware(GZipMiddleware, minimum_size=1024)
AUTH_PATH = os.path.join(os.path.dirname(__file__), "auth_config.json")
COOKIE_NAME = "nifty_session"


def _load_auth() -> dict:
    cfg = {
        "email": os.environ.get("NIFTY_AUTH_EMAIL", "utjjalx@gmail.com"),
        "salt": os.environ.get("NIFTY_AUTH_SALT", ""),
        "password_hash": os.environ.get("NIFTY_AUTH_HASH", ""),
        "secret": os.environ.get("NIFTY_SESSION_SECRET", ""),
    }
    if os.path.exists(AUTH_PATH):
        with open(AUTH_PATH, "r", encoding="utf-8") as f:
            file_cfg = json.load(f)
            for k in ("email", "salt", "password_hash", "secret"):
                if not cfg[k] and file_cfg.get(k):
                    cfg[k] = file_cfg[k]
    if not cfg["secret"]:
        cfg["secret"] = secrets.token_hex(32)
    return cfg


def _sign_token(email: str, secret: str) -> str:
    sig = hmac.new(secret.encode(), email.encode(), hashlib.sha256).hexdigest()
    return f"{email}|{sig}"


def _verify_token(token: str | None) -> str | None:
    if not token or "|" not in token:
        return None
    cfg = _load_auth()
    email, sig = token.rsplit("|", 1)
    expected = hmac.new(cfg["secret"].encode(), email.encode(), hashlib.sha256).hexdigest()
    if hmac.compare_digest(sig, expected) and email.lower() == cfg.get("email", "").lower():
        return email
    return None


def require_auth(request: Request):
    user = _verify_token(request.cookies.get(COOKIE_NAME))
    if not user:
        raise HTTPException(status_code=401, detail="Unauthorized")
    return user


class LoginReq(BaseModel):
    email: str
    password: str


class OpenReq(BaseModel):
    lots: int = 0
    bot_id: str = "nifty_h1_intraday"
    expiry: str | None = None


class ExpReq(BaseModel):
    bot_id: str = "nifty_h1_intraday"
    expiry: str = "AUTO"


class CapReq(BaseModel):
    capital: float = 1000000.0
    reset_journal: bool = False
    bot_id: str = "nifty_h1_intraday"


class CloseReq(BaseModel):
    reason: str = "MANUAL"
    notes: str = ""
    bot_id: str = "nifty_h1_intraday"


_LWC_JS = os.path.join(os.path.dirname(__file__), "static", "lightweight-charts.standalone.production.js")


@app.get("/static/lwc.js")
def lwc_js():
    from fastapi.responses import FileResponse
    return FileResponse(_LWC_JS, media_type="application/javascript",
                        headers={"Cache-Control": "public, max-age=31536000, immutable"})


def _warm_loop():
    """Keep the NSE/Yahoo caches hot so /api/state answers from memory (~ms)."""
    import time as _t
    while True:
        try:
            ne.warm_caches()
        except Exception:
            pass
        _t.sleep(15)


@app.on_event("startup")
def _startup():
    nat.start()
    import threading as _th
    _th.Thread(target=_warm_loop, daemon=True).start()


@app.post("/api/auth/login")
def api_login(req: LoginReq):
    cfg = _load_auth()
    env_pw = os.environ.get("NIFTY_AUTH_PASSWORD")
    valid_email = hmac.compare_digest(req.email.strip().lower(), cfg.get("email", "").strip().lower())
    if env_pw is not None:
        valid_pw = hmac.compare_digest(req.password, env_pw)
    else:
        cand_hash = hashlib.sha256((cfg.get("salt", "") + req.password).encode()).hexdigest()
        valid_pw = bool(cfg.get("password_hash")) and hmac.compare_digest(cand_hash, cfg["password_hash"])
    if not (valid_email and valid_pw):
        return JSONResponse({"ok": False, "msg": "Invalid email or password"}, status_code=401)
    resp = JSONResponse({"ok": True})
    resp.set_cookie(COOKIE_NAME, _sign_token(cfg["email"], cfg["secret"]), httponly=True, samesite="lax", max_age=86400 * 7)
    return resp


@app.post("/api/auth/logout")
def api_logout():
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(COOKIE_NAME)
    return resp


@app.get("/api/state")
def api_state(tf: str | None = None, bot: str = "nifty_h1_intraday", expiry: str | None = None, user: str = Depends(require_auth)):
    return ne.get_live_state(tf, bot_id=bot, expiry=expiry)


@app.get("/api/chart")
def api_chart(tf: str = "1h", bot: str = "nifty_h1_intraday", user: str = Depends(require_auth)):
    return ne.get_chart(tf)


@app.get("/api/tick")
def api_tick(bot: str = "nifty_h1_intraday", user: str = Depends(require_auth)):
    return ne.fast_tick(bot)


@app.get("/api/auto/status")
def api_auto_status(user: str = Depends(require_auth)):
    return nat.status()


@app.post("/api/paper/open")
def api_open(req: OpenReq, user: str = Depends(require_auth)):
    return ne.open_paper_trade(req.lots, bot_id=req.bot_id, expiry=req.expiry)


@app.post("/api/paper/set_expiry")
def api_set_expiry(req: ExpReq, user: str = Depends(require_auth)):
    j = ne.load_journal(req.bot_id)
    j["auto_expiry"] = req.expiry
    ne.save_journal(j, req.bot_id)
    return {"ok": True, "bot_id": req.bot_id, "auto_expiry": req.expiry}


@app.post("/api/paper/close")
def api_close(req: CloseReq, user: str = Depends(require_auth)):
    return ne.close_paper_trade(req.reason, req.notes, bot_id=req.bot_id)


@app.post("/api/paper/set_capital")
def api_set_cap(req: CapReq, user: str = Depends(require_auth)):
    return ne.set_paper_capital(req.capital, req.reset_journal, bot_id=req.bot_id)


@app.post("/api/paper/toggle_auto")
def api_toggle_auto(bot: str = "nifty_h1_intraday", user: str = Depends(require_auth)):
    j = ne.load_journal(bot)
    j["auto_mode"] = not j.get("auto_mode", False)
    ne.save_journal(j, bot)
    return {"bot_id": bot, "auto_mode": j["auto_mode"]}


HTML_PAGE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>NIFTY QuantDesk Bot | ₹10L Paper Trading & Option Radar</title>
<script src="/static/lwc.js"></script>
<style>
  :root{
    --bg:#05070f; --panel:rgba(13,20,36,.86); --panel2:#080d17;
    --border:rgba(148,163,184,.14); --border2:rgba(148,163,184,.28);
    --text:#e6edf7; --muted:#8b9bb4;
    --cyan:#22d3ee; --green:#10b981; --red:#f43f5e; --amber:#f59e0b; --indigo:#818cf8;
    --radius:16px;
  }
  *{box-sizing:border-box;margin:0;padding:0;}
  body{
    background:
      radial-gradient(900px 600px at 85% -10%, rgba(34,211,238,.10), transparent 60%),
      radial-gradient(700px 500px at -10% 110%, rgba(129,140,248,.10), transparent 60%),
      var(--bg);
    color:var(--text); font-family:Inter,system-ui,-apple-system,"Segoe UI",sans-serif;
    padding:16px; min-height:100vh; -webkit-font-smoothing:antialiased;
  }
  .wrap{max-width:1480px;margin:0 auto;}

  /* ---------- top bar ---------- */
  .topbar{display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:12px;
    padding:12px 18px;background:var(--panel);border:1px solid var(--border);border-radius:var(--radius);
    backdrop-filter:blur(14px);box-shadow:0 12px 32px rgba(0,0,0,.35);margin-bottom:10px;}
  .brand{display:flex;align-items:center;gap:12px;}
  .logo{width:38px;height:38px;border-radius:11px;display:flex;align-items:center;justify-content:center;
    background:linear-gradient(135deg,rgba(34,211,238,.22),rgba(16,185,129,.18));
    border:1px solid rgba(34,211,238,.4);box-shadow:0 0 18px rgba(34,211,238,.22);
    font-weight:900;color:var(--cyan);font-size:15px;}
  .title{font-size:18px;font-weight:800;letter-spacing:.3px;}
  .title em{font-style:normal;background:linear-gradient(90deg,#22d3ee,#10b981);-webkit-background-clip:text;background-clip:text;-webkit-text-fill-color:transparent;}
  .sub{font-size:11.5px;color:var(--muted);margin-top:2px;}
  .badge{font-size:11px;font-weight:700;padding:5px 11px;border-radius:999px;display:inline-flex;align-items:center;gap:6px;white-space:nowrap;}
  .badge-live{background:rgba(16,185,129,.12);color:var(--green);border:1px solid rgba(16,185,129,.32);}
  .badge-regime{background:rgba(245,158,11,.12);color:var(--amber);border:1px solid rgba(245,158,11,.32);}
  .dot-pulse{width:8px;height:8px;border-radius:50%;background:var(--green);box-shadow:0 0 10px var(--green);animation:pulseGlow 1.4s infinite;}
  @keyframes pulseGlow{0%,100%{opacity:1;transform:scale(1)}50%{opacity:.3;transform:scale(.7)}}
  .barline{font-size:11.5px;color:var(--muted);margin:0 4px 12px;}
  .ctrlrow{display:flex;gap:8px;align-items:center;flex-wrap:wrap;}
  .topbar select{width:auto;padding:7px 9px;font-size:12px;}
  .topbar select#tfSel{width:70px;}
  .topbar select#expSel{width:140px;}

  /* ---------- tabs ---------- */
  .tabs{display:flex;gap:6px;margin-bottom:14px;background:rgba(13,20,36,.72);border:1px solid var(--border);
    border-radius:12px;padding:5px;width:fit-content;max-width:100%;overflow-x:auto;}
  .tab-btn{background:transparent;border:none;color:var(--muted);padding:8px 16px;border-radius:8px;cursor:pointer;
    font-weight:700;font-size:13px;white-space:nowrap;transition:all .18s;}
  .tab-btn:hover{color:var(--text);background:rgba(148,163,184,.08);}
  .tab-btn.active{color:#042f37;background:linear-gradient(90deg,rgba(34,211,238,.92),rgba(16,185,129,.92));box-shadow:0 4px 18px rgba(34,211,238,.25);}
  .tab-sec{display:none;}
  .tab-sec.active{display:block;animation:fadeUp .28s ease;}
  @keyframes fadeUp{from{opacity:0;transform:translateY(6px)}to{opacity:1;transform:none}}

  /* ---------- cards ---------- */
  .card{background:linear-gradient(165deg,rgba(17,25,45,.92),rgba(9,14,27,.92));border:1px solid var(--border);
    border-radius:var(--radius);padding:16px;box-shadow:0 10px 28px rgba(0,0,0,.28);transition:border-color .2s;}
  .card:hover{border-color:var(--border2);}
  .card-hd{font-size:13px;font-weight:800;letter-spacing:.4px;text-transform:uppercase;color:#cbd5e1;
    margin-bottom:12px;display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;}
  .card-hd small{text-transform:none;letter-spacing:0;font-weight:600;}

  /* ---------- bot cards ---------- */
  .bot-strip{display:grid;grid-template-columns:repeat(3,1fr);gap:12px;margin-bottom:14px;}
  .bot-card{background:linear-gradient(165deg,rgba(17,25,45,.92),rgba(9,14,27,.92));border:1px solid var(--border);
    border-radius:14px;padding:14px 16px;cursor:pointer;transition:all .2s;}
  .bot-card:hover{transform:translateY(-2px);border-color:var(--border2);}
  .bot-card.active{border-color:var(--cyan);background:linear-gradient(165deg,rgba(34,211,238,.13),rgba(9,14,27,.92));
    box-shadow:0 0 24px rgba(34,211,238,.16);}

  /* ---------- kpis ---------- */
  .kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:12px;margin-bottom:14px;}
  .kpi{background:linear-gradient(165deg,rgba(17,25,45,.92),rgba(9,14,27,.92));border:1px solid var(--border);
    border-radius:14px;padding:12px 14px;transition:border-color .2s;}
  .kpi:hover{border-color:var(--border2);}
  .kpi .lbl{font-size:10.5px;color:var(--muted);text-transform:uppercase;letter-spacing:.7px;}
  .kpi .val{font-size:21px;font-weight:800;margin-top:5px;font-variant-numeric:tabular-nums;letter-spacing:.2px;}
  .kpi .sub{font-size:11px;color:var(--muted);margin-top:3px;}
  .val.flash{animation:flashVal .55s ease;}
  @keyframes flashVal{0%{filter:brightness(2.1)}100%{filter:brightness(1)}}

  /* ---------- regime pills ---------- */
  .regime-strip{display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:10px;margin-bottom:14px;}
  .r-pill{background:linear-gradient(165deg,rgba(17,25,45,.92),rgba(9,14,27,.92));border:1px solid var(--border);
    border-radius:12px;padding:11px 13px;font-size:12px;color:var(--muted);transition:all .2s;}
  .r-pill b{display:block;color:var(--text);font-size:13px;margin-bottom:2px;}
  .r-pill.active{border-color:var(--green);background:linear-gradient(165deg,rgba(16,185,129,.16),rgba(9,14,27,.92));
    box-shadow:0 0 18px rgba(16,185,129,.18);}

  /* ---------- layout ---------- */
  .main-grid{display:grid;grid-template-columns:2fr 1.1fr;gap:16px;margin-bottom:16px;}
  .signal-box{background:rgba(34,211,238,.06);border:1px solid rgba(34,211,238,.28);border-radius:12px;padding:14px;}

  /* ---------- controls ---------- */
  .btn{padding:8px 14px;border-radius:9px;border:none;cursor:pointer;font-weight:700;font-size:12.5px;transition:all .16s;}
  .btn:hover{transform:translateY(-1px);filter:brightness(1.08);}
  .btn-green{background:linear-gradient(135deg,#10b981,#059669);color:#042f2e;}
  .btn-red{background:linear-gradient(135deg,#f43f5e,#be123c);color:#fff;}
  .btn-ghost{background:rgba(30,41,59,.85);color:var(--text);border:1px solid #334155;}
  input,select{background:#080d17;color:var(--text);border:1px solid var(--border);border-radius:9px;padding:8px 10px;font-size:12.5px;width:100%;transition:border-color .16s;}
  input:focus,select:focus{outline:none;border-color:var(--cyan);}
  .row{display:flex;gap:8px;align-items:center;margin-top:10px;flex-wrap:wrap;}

  /* ---------- table ---------- */
  .tblwrap{overflow-x:auto;}
  table{width:100%;border-collapse:collapse;font-size:12px;margin-top:8px;min-width:760px;}
  th,td{padding:9px 10px;border-bottom:1px solid var(--border);text-align:left;}
  tbody tr{transition:background .15s;}
  tbody tr:hover{background:rgba(148,163,184,.05);}
  th{color:var(--muted);font-size:10.5px;text-transform:uppercase;letter-spacing:.6px;}
  .pos{color:var(--green);} .neg{color:var(--red);}

  /* ---------- modal ---------- */
  .bot-modal{position:fixed;inset:0;background:rgba(5,7,15,.88);backdrop-filter:blur(10px);display:flex;align-items:center;justify-content:center;z-index:9999;padding:20px;}
  .bot-modal-box{max-width:1020px;width:100%;background:linear-gradient(165deg,rgba(17,25,45,.98),rgba(9,14,27,.98));
    border:1px solid rgba(16,185,129,.35);border-radius:18px;padding:26px;box-shadow:0 30px 80px rgba(0,0,0,.6);}
  .bot-modal-box .bot-card{position:relative;}
  .bot-modal-box .bot-card:hover{border-color:var(--cyan);box-shadow:0 0 22px rgba(34,211,238,.18);}
  .sel-cta{display:inline-block;margin-top:10px;font-size:11px;font-weight:800;color:var(--cyan);}
  footer{margin:20px 0 6px;display:flex;justify-content:space-between;flex-wrap:wrap;gap:8px;font-size:11px;color:var(--muted);}

  @media(max-width:1050px){
    .main-grid,.bot-strip{grid-template-columns:1fr;}
    body{padding:10px;}
    .topbar{padding:10px 12px;}
    .title{font-size:16px;}
    .kpis{grid-template-columns:repeat(auto-fit,minmax(150px,1fr));}
  }
  @media(max-width:560px){
    .kpi .val{font-size:18px;}
    .brand .logo{width:32px;height:32px;}
  }
</style>
</head>
<body>

<div class="bot-modal" id="botModal">
  <div class="bot-modal-box">
    <div style="font-size:19px;font-weight:800;background:linear-gradient(90deg,#10b981,#22d3ee);-webkit-background-clip:text;background-clip:text;-webkit-text-fill-color:transparent;">Select Active NIFTY 50 Bot (₹10,00,000 Paper Trading)</div>
    <div style="font-size:12.5px;color:var(--muted);margin-top:5px;">Teeno NIFTY bots apni separate persistent journal par parallel chal sakte hain. Pehle view/control ke liye bot select karo:</div>
    <div class="bot-strip" style="margin-top:16px;margin-bottom:0;">
      <div class="bot-card" onclick="pickBot('nifty_h1_intraday', true)">
        <div style="font-weight:800;font-size:15px;color:var(--green)">Bot 1: NIFTY H1 Intraday (09:15-15:15 IST)</div>
        <div style="font-size:12px;color:var(--muted);margin-top:4px;">ZERO Overnight Gap Risk | Auto EOD Exit 15:15 IST | 3% Risk</div>
        <div style="font-size:11.5px;color:var(--cyan);margin-top:8px;">2Y PF 1.23 | +18.2% | MaxDD 5.9% | PSR 98.3% | DSR 86.8%</div>
        <span class="sel-cta">Select →</span>
      </div>
      <div class="bot-card" onclick="pickBot('nifty_1d_positional', true)">
        <div style="font-weight:800;font-size:15px;color:var(--amber)">Bot 2: NIFTY 1D Positional (NoBearCall)</div>
        <div style="font-size:12px;color:var(--muted);margin-top:4px;">Nearest Weekly (7 DTE / 5d) | Uptrend + Sideways | Down=CASH</div>
        <div style="font-size:11.5px;color:var(--cyan);margin-top:8px;">5Y PF 1.33 | +12.9% | MaxDD 8.7% | OOS26 PF 2.26</div>
        <span class="sel-cta">Select →</span>
      </div>
      <div class="bot-card" onclick="pickBot('nifty_next_weekly', true)">
        <div style="font-weight:800;font-size:15px;color:var(--cyan)">Bot 3: NIFTY Next-Weekly (14 DTE / 7d)</div>
        <div style="font-size:12px;color:var(--muted);margin-top:4px;">Next Weekly (+1) Expiry | Lower DD & Higher PF | 3% Risk</div>
        <div style="font-size:11.5px;color:var(--green);margin-top:8px;">5Y PF 1.41 | +11.0% | MaxDD 6.5% | 2x Cost PF 1.19 | OOS26 PF 2.23</div>
        <span class="sel-cta">Select →</span>
      </div>
    </div>
  </div>
</div>

<div class="wrap">

<div class="topbar">
  <div class="brand">
    <div class="logo">NQ</div>
    <div>
      <div class="title">NIFTY <em>QUANTDESK</em> <span class="badge badge-regime" id="regimeBadge">LOADING</span></div>
      <div class="sub">NSE Options Radar &amp; ₹10L Paper Bot · Paper trading only</div>
    </div>
  </div>
  <div class="ctrlrow">
    <span class="badge badge-live" id="liveBadge"><span class="dot-pulse" id="liveDot"></span><span id="liveTxt">DATA LIVE</span></span>
    <span class="badge badge-regime" id="mktBadge">NSE CHECK</span>
    <select id="tfSel" onchange="refresh()" title="Signal timeframe">
      <option value="1h" selected>H1</option><option value="1d">D1</option>
    </select>
    <select id="expSel" onchange="setExpiry()" title="Option Expiry">
      <option value="AUTO" selected>Nearest Expiry</option>
      <option value="NEXT">Next Weekly (+1)</option>
      <option value="MONTHLY">Monthly Expiry</option>
    </select>
    <button class="btn btn-ghost" onclick="refresh()">Sync Live</button>
    <button class="btn btn-ghost" id="autoBtn" onclick="toggleAuto()">Auto-Paper: OFF</button>
    <button class="btn btn-ghost" onclick="logout()" style="border-color:rgba(244,63,94,.4);color:#fda4af;">Logout</button>
  </div>
</div>
<div class="barline" id="barTime">Data: NSE India Option Chain + Yahoo ^NSEI / ^INDIAVIX</div>

<nav class="tabs">
  <button class="tab-btn active" data-tab="desk" onclick="showTab('desk')">Desk</button>
  <button class="tab-btn" data-tab="chart" onclick="showTab('chart')">Chart &amp; Router</button>
  <button class="tab-btn" data-tab="journal" onclick="showTab('journal')">Journal</button>
</nav>

<!-- ============ TAB: DESK ============ -->
<section class="tab-sec active" id="tab-desk">

  <div class="bot-strip">
    <div class="bot-card active" id="card_nifty_h1_intraday" onclick="pickBot('nifty_h1_intraday', false)">
      <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;">
        <b style="color:var(--green)">Bot 1: NIFTY H1 Intraday (09:15-15:15)</b>
        <span class="badge badge-regime" id="bstat_nifty_h1_intraday">AUTO: OFF</span>
      </div>
      <div class="sub" id="bsub_nifty_h1_intraday">Journal: nifty_journal_h1.json | Eq: ₹10,00,000</div>
    </div>
    <div class="bot-card" id="card_nifty_1d_positional" onclick="pickBot('nifty_1d_positional', false)">
      <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;">
        <b style="color:var(--amber)">Bot 2: NIFTY 1D Positional (Nearest)</b>
        <span class="badge badge-regime" id="bstat_nifty_1d_positional">AUTO: OFF</span>
      </div>
      <div class="sub" id="bsub_nifty_1d_positional">Journal: nifty_journal_1d.json | Eq: ₹10,00,000</div>
    </div>
    <div class="bot-card" id="card_nifty_next_weekly" onclick="pickBot('nifty_next_weekly', false)">
      <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;">
        <b style="color:var(--cyan)">Bot 3: Next-Weekly (14 DTE / 7d)</b>
        <span class="badge badge-regime" id="bstat_nifty_next_weekly">AUTO: OFF</span>
      </div>
      <div class="sub" id="bsub_nifty_next_weekly">Journal: nifty_journal_next_weekly.json | Eq: ₹10,00,000</div>
    </div>
  </div>

  <div class="kpis">
    <div class="kpi"><div class="lbl">NIFTY Spot (^NSEI)</div><div class="val" id="kSpot">--</div><div class="sub" id="kLotSub">Lot: 65</div></div>
    <div class="kpi"><div class="lbl">NSE ATM IV / India VIX</div><div class="val" id="kIV">--</div></div>
    <div class="kpi"><div class="lbl">Paper Equity (₹10L Cap)</div><div class="val" id="kEq">₹10,00,000</div><div class="sub" id="kCapSub">Capital: ₹10,00,000</div></div>
    <div class="kpi"><div class="lbl">Floating P&amp;L (Net Cost) <span id="tickLive" style="color:#10b981;font-size:10px;">● LIVE</span></div><div class="val" id="kUnr">₹0.00</div><div class="sub" id="kFeeSub">Est Cost: ₹0.00</div></div>
    <div class="kpi"><div class="lbl">Realized P&amp;L (Net)</div><div class="val" id="kReal">₹0.00</div><div class="sub" id="kPaidSub">Fees Paid: ₹0.00</div></div>
  </div>

  <div class="card" style="margin-bottom:16px;padding:14px 16px;">
    <div class="card-hd" style="margin-bottom:10px;">
      <span>NIFTY QuantDesk &amp; NSE Option-Chain Radar</span>
      <small style="font-size:11px;color:var(--green)" id="qdBadge">H1 Intraday: PSR 98.3% | DSR 86.8% | MaxDD 5.9%</small>
    </div>
    <div class="kpis" style="margin-bottom:0;">
      <div class="kpi" style="background:var(--panel2)"><div class="lbl">Parkinson / GK Vol</div><div class="val" style="font-size:15px" id="qdVol">--</div></div>
      <div class="kpi" style="background:var(--panel2)"><div class="lbl">VRP (IV² - GK²)</div><div class="val" style="font-size:15px" id="qdVrp">--</div></div>
      <div class="kpi" style="background:var(--panel2)"><div class="lbl">Hurst Exponent</div><div class="val" style="font-size:15px" id="qdHurst">--</div><div class="sub" id="qdHurstReg">--</div></div>
      <div class="kpi" style="background:var(--panel2)"><div class="lbl">NSE Chain PCR</div><div class="val" style="font-size:15px" id="rdPcr">--</div></div>
      <div class="kpi" style="background:var(--panel2)"><div class="lbl">Put Wall / Call Wall</div><div class="val" style="font-size:14px" id="rdWalls">--</div></div>
      <div class="kpi" style="background:var(--panel2)"><div class="lbl">Net Delta / Theta</div><div class="val" style="font-size:14px" id="qdGreeks">--</div></div>
    </div>
  </div>

  <div class="regime-strip" id="regimeStrip">
    <div class="r-pill" data-s="Bull_Put_Spread"><b>Bull Put Spread</b>Uptrend (PF 1.27 | WR 66.3%)</div>
    <div class="r-pill" data-s="VRP_Iron_Condor"><b>VRP Iron Condor</b>Sideways Chop (PF 1.47–2.21)</div>
    <div class="r-pill" data-s="NO_TRADE_CASH"><b>CASH / WAIT</b>Downtrend Guard (No BearCall)</div>
  </div>

  <div class="main-grid">
    <div class="card">
      <div class="card-hd">
        <span>Detected Market View</span>
        <span class="badge badge-regime" id="mvConf">--% CONF</span>
      </div>
      <div style="display:flex;align-items:center;justify-content:space-between;gap:14px;flex-wrap:wrap;margin-bottom:10px;">
        <div>
          <div style="font-size:20px;font-weight:800;color:var(--cyan)" id="mvLabel">--</div>
          <div style="font-size:12px;color:var(--muted);margin-top:2px;" id="mvScore">Score: -- | RSI-14: --</div>
        </div>
        <div style="text-align:center;min-width:170px;">
          <svg viewBox="0 0 180 102" style="width:170px;height:96px;overflow:visible;">
            <defs>
              <linearGradient id="meterGrad" x1="0%" y1="0%" x2="100%" y2="0%">
                <stop offset="0%" stop-color="#f43f5e"/><stop offset="50%" stop-color="#f59e0b"/><stop offset="100%" stop-color="#10b981"/>
              </linearGradient>
            </defs>
            <path d="M 20 88 A 70 70 0 0 1 160 88" fill="none" stroke="#1e293b" stroke-width="14" stroke-linecap="round"/>
            <path d="M 20 88 A 70 70 0 0 1 160 88" fill="none" stroke="url(#meterGrad)" stroke-width="12" stroke-linecap="round"/>
            <text x="12" y="100" fill="#f43f5e" font-size="9" font-weight="700">BEAR</text>
            <text x="74" y="12" fill="#f59e0b" font-size="9" font-weight="700">NEUT</text>
            <text x="142" y="100" fill="#10b981" font-size="9" font-weight="700">BULL</text>
            <g id="mvNeedle" transform="rotate(0 90 88)" style="transition:transform 0.6s cubic-bezier(.25,.8,.3,1);">
              <line x1="90" y1="88" x2="90" y2="26" stroke="#e2e8f0" stroke-width="3" stroke-linecap="round"/>
              <circle cx="90" cy="88" r="6" fill="#22d3ee" stroke="#0f172a" stroke-width="2"/>
            </g>
          </svg>
          <div style="font-size:10.5px;color:var(--muted);margin-top:-6px;" id="mvMeterTxt">Meter: 0.0 / ±4.5</div>
        </div>
      </div>
      <div id="mvIndGrid" style="display:grid;grid-template-columns:repeat(4,1fr);gap:6px;margin-bottom:10px;"></div>
      <ul id="mvWhy" style="padding-left:18px;font-size:12.5px;color:var(--muted);line-height:1.6;"></ul>
    </div>

    <div class="card">
      <div class="card-hd">
        <span>Option Chain OI near ATM — <span style="color:var(--red)">Call OI ◀</span> | <span style="color:var(--green)">▶ Put OI</span></span>
        <small style="font-size:11px;color:var(--muted)" id="oiExpLbl">--</small>
      </div>
      <div id="oiChartBox" style="font-size:11.5px;">Loading OI...</div>
    </div>
  </div>
</section>

<!-- ============ TAB: CHART & ROUTER ============ -->
<section class="tab-sec" id="tab-chart">
  <div class="main-grid" style="margin-bottom:0;">
    <div class="card">
      <div class="card-hd">
        <span>NIFTY 50 Live Price Action <small style="color:var(--muted)">EMA50 Blue / EMA200 Amber</small></span>
        <span style="display:flex;gap:6px;align-items:center;">
          <select id="chartTf" onchange="loadChart()" title="Chart timeframe" style="width:64px;padding:5px 6px;font-size:11.5px">
            <option value="5m">5m</option><option value="15m">15m</option><option value="30m">30m</option>
            <option value="1h" selected>1h</option><option value="1d">1d</option>
          </select>
          <small style="font-size:11.5px;color:var(--cyan)" id="kMetrics">ADX: -- | ER: -- | ST: --</small>
        </span>
      </div>
      <div id="chart" style="height:380px;"></div>
    </div>
    <div class="card">
      <div class="card-hd"><span>Active NIFTY Regime Router</span><small style="font-size:11px;color:var(--green)">3% Risk Sizing</small></div>
      <div class="signal-box">
        <div style="font-size:16px;font-weight:800;color:var(--cyan)" id="sigStrat">--</div>
        <div style="font-size:13.5px;font-weight:600;margin-top:6px;" id="sigAction">--</div>
        <div style="font-size:12px;color:var(--muted);margin-top:8px;" id="sigRules">--</div>
        <div style="font-size:11.5px;color:var(--amber);margin-top:8px;" id="sigSwitch">--</div>
      </div>
      <div class="row">
        <label style="font-size:11px;color:var(--muted)">Lots:</label>
        <select id="lotsIn" style="width:158px">
          <option value="0" selected>Auto (3% Risk)</option>
          <option value="1">1 Lot</option><option value="2">2 Lots</option><option value="3">3 Lots</option><option value="4">4 Lots</option>
        </select>
        <button class="btn btn-green" onclick="openTrade()">Open Paper</button>
        <button class="btn btn-red" onclick="closeTrade()">Close Open</button>
      </div>
      <div class="row" style="margin-top:8px;">
        <label style="font-size:11px;color:var(--muted)">Capital (₹):</label>
        <input id="capIn" type="number" value="1000000" style="width:115px" />
        <button class="btn btn-ghost" onclick="setCapital(false)">Set Cap</button>
        <button class="btn btn-ghost" onclick="setCapital(true)">Reset All</button>
      </div>
      <div style="margin-top:14px;padding:10px;background:var(--panel2);border:1px solid var(--border);border-radius:10px;font-size:12px;" id="openPosBox">No open paper position.</div>
    </div>
  </div>
</section>

<!-- ============ TAB: JOURNAL ============ -->
<section class="tab-sec" id="tab-journal">
  <div class="card">
    <div class="card-hd"><span>NIFTY Paper Trade Journal</span><small style="font-size:11px;color:var(--muted)">Saved per bot locally</small></div>
    <div class="tblwrap">
      <table>
        <thead><tr><th>Entry</th><th>Exit</th><th>Strategy</th><th>Action</th><th>Spot In/Out</th><th>Reason</th><th>P&amp;L (₹)</th></tr></thead>
        <tbody id="journalBody"></tbody>
      </table>
    </div>
  </div>
</section>

<footer>
  <span>NIFTY QUANTDESK · NSE public data · Paper trading only</span>
  <span>Educational &amp; paper trading only. Not financial advice.</span>
</footer>
</div>

<script>
let chart = null, candleSeries = null, ema50Series = null, ema200Series = null;

function ensureChart(){
  if(chart || !window.LightweightCharts) return;
  const el = document.getElementById('chart');
  if(!el || !el.clientWidth) return;
  try {
    chart = LightweightCharts.createChart(el, {
      layout:{ background:{color:'#0a1020'}, textColor:'#8b9bb4' },
      grid:{ vertLines:{color:'rgba(148,163,184,.07)'}, horzLines:{color:'rgba(148,163,184,.07)'} },
      timeScale:{ timeVisible:true, borderColor:'rgba(148,163,184,.22)' },
      rightPriceScale:{ borderColor:'rgba(148,163,184,.22)' },
      width: el.clientWidth, height: 380
    });
    candleSeries = chart.addCandlestickSeries({ upColor:'#10b981', downColor:'#f43f5e', borderVisible:false, wickUpColor:'#10b981', wickDownColor:'#f43f5e' });
    ema50Series = chart.addLineSeries({ color:'#3b82f6', lineWidth:1.5 });
    ema200Series = chart.addLineSeries({ color:'#f59e0b', lineWidth:1.5 });
    window._chartSig = null;
    try { new ResizeObserver(()=>{ if(chart && el.clientWidth) chart.applyOptions({width: el.clientWidth}); }).observe(el); } catch(e){}
  } catch(e){ chart = null; candleSeries = null; }
}

function fmtInr(v){ return (v>=0?'+₹':'-₹') + Math.abs(v).toLocaleString('en-IN', {minimumFractionDigits:2, maximumFractionDigits:2}); }

function _ssGet(k){ try { return sessionStorage.getItem(k) || ''; } catch(e){ return ''; } }
function _ssSet(k,v){ try { sessionStorage.setItem(k,v); } catch(e){} }

function setVal(id, txt, cls){
  const el = (typeof id === 'string') ? document.getElementById(id) : id;
  if(!el) return;
  const s = String(txt);
  if(el.dataset.v === s) return;
  el.dataset.v = s;
  el.textContent = s;
  if(cls !== undefined) el.className = cls;
  el.classList.remove('flash'); void el.offsetWidth; el.classList.add('flash');
}

let currentBot = _ssGet('nifty_bot');
if(currentBot){ document.getElementById('botModal').style.display = 'none'; }

function showTab(name){
  _ssSet('nifty_tab', name);
  document.querySelectorAll('.tab-btn').forEach(b => b.classList.toggle('active', b.dataset.tab === name));
  document.querySelectorAll('.tab-sec').forEach(s => s.classList.toggle('active', s.id === 'tab-' + name));
  if(name === 'chart'){ ensureChart(); loadChart(); }
}

function pickBot(bid, closeModal){
  currentBot = bid;
  if(closeModal){ document.getElementById('botModal').style.display = 'none'; }
  _ssSet('nifty_bot', bid);
  document.getElementById('tfSel').value = (bid === 'nifty_h1_intraday') ? '1h' : '1d';
  const _ctf = document.getElementById('chartTf'); if(_ctf){ _ctf.value = (bid === 'nifty_h1_intraday') ? '1h' : '1d'; }
  window._chartTfManual = null;
  document.getElementById('expSel').value = (bid === 'nifty_next_weekly') ? 'NEXT' : 'AUTO';
  document.getElementById('card_nifty_h1_intraday').classList.toggle('active', bid === 'nifty_h1_intraday');
  document.getElementById('card_nifty_1d_positional').classList.toggle('active', bid === 'nifty_1d_positional');
  document.getElementById('card_nifty_next_weekly').classList.toggle('active', bid === 'nifty_next_weekly');
  if(_ssGet('nifty_tab') === 'chart'){ loadChart(); }
  refresh();
}

let _reqSeq = 0;
async function refresh(){
  const seq = ++_reqSeq;
  const bot = currentBot || 'nifty_h1_intraday';
  const tf = document.getElementById('tfSel').value;
  const exp = document.getElementById('expSel').value;
  try {
    const _ctrl = new AbortController();
    const _tid = setTimeout(() => _ctrl.abort(), 20000);
    const res = await fetch(`/api/state?bot=${bot}&tf=${tf}&expiry=${encodeURIComponent(exp)}`, {cache:'no-store', signal:_ctrl.signal});
    clearTimeout(_tid);
    if(res.status === 401){ location.href = '/login'; return; }
    if(!res.ok) throw new Error('HTTP ' + res.status);
    const d = await res.json();
    if(seq !== _reqSeq) return;  // stale response (bot/refreshed switched again) -> drop
    if(d.radar && d.radar.expiries && d.radar.expiries.length){
      const sel = document.getElementById('expSel');
      const cur = sel.value;
      if(sel.options.length <= 3){
        d.radar.expiries.slice(0, 8).forEach(e => {
          const opt = document.createElement('option'); opt.value = e; opt.text = e; sel.appendChild(opt);
        });
        sel.value = cur;
      }
    }
    if(d.bots_summary){
      d.bots_summary.forEach(b => {
        const stEl = document.getElementById('bstat_' + b.id);
        const subEl = document.getElementById('bsub_' + b.id);
        if(stEl){ stEl.innerText = (b.auto_mode ? 'AUTO: ON' : 'AUTO: OFF') + (b.open_strat ? ' • OPEN' : ''); }
        if(subEl){ const fl = (b.unrealized_pnl && Math.abs(b.unrealized_pnl)>=0.005) ? ` | Float: ${fmtInr(b.unrealized_pnl)}` : ''; const s = `${b.journal_file} | Eq: ₹${b.equity.toLocaleString('en-IN')} | Trades: ${b.closed_count}${fl}`; if(subEl.innerText !== s){ subEl.innerText = s; } }
      });
    }
    document.getElementById('liveTxt').innerText = `DATA LIVE (${d.latency_ms}ms)`;
    const mb = document.getElementById('mktBadge');
    if(mb){
      mb.innerText = d.market_open ? 'NSE MARKET OPEN' : 'NSE CLOSED';
      mb.className = 'badge ' + (d.market_open ? 'badge-live' : 'badge-regime');
    }
    document.getElementById('regimeBadge').innerText = d.decision.regime;
    document.getElementById('barTime').innerText = `Bar: ${d.bar_time} IST | Lot: ${d.lot_size} | Expiry: ${d.radar?.expiry || 'Weekly BSM'}`;
    setVal('kSpot', '₹' + d.spot.toLocaleString('en-IN'), 'val');
    setVal('kLotSub', 'NSE Lot Size: ' + d.lot_size);
    setVal('kIV', d.live_iv_pct + '% / ' + d.vix_pct + '%', 'val');
    setVal('kEq', '₹' + d.equity.toLocaleString('en-IN'), 'val');
    setVal('kCapSub', 'Assigned Cap: ₹' + d.capital.toLocaleString('en-IN'));
    setVal('kUnr', fmtInr(d.unrealized_pnl), 'val ' + (d.unrealized_pnl>=0?'pos':'neg'));
    setVal('kFeeSub', 'Est Cost: ₹' + (d.open_pos ? d.open_pos.total_est_cost.toFixed(2) : '0.00'));
    setVal('kReal', fmtInr(d.realized_pnl), 'val ' + (d.realized_pnl>=0?'pos':'neg'));
    setVal('kPaidSub', 'Charges Paid: ₹' + d.total_fees_paid.toFixed(2));
    setVal('kMetrics', `ADX: ${d.adx14} | ER21: ${d.er21} | ST: ${d.supertrend===1?'UP':'DOWN'}`);
    document.getElementById('autoBtn').innerText = 'Auto-Paper: ' + (d.auto_mode ? 'ON' : 'OFF');

    if(d.quantdesk){
      const q = d.quantdesk;
      setVal('qdVol', q.parkinson_vol_pct + '% / ' + q.garman_klass_vol_pct + '%', 'val');
      setVal('qdVrp', (q.vrp_var_pts>=0?'+':'') + q.vrp_var_pts + ' pts', 'val ' + (q.vrp_var_pts>=0?'pos':'neg'));
      setVal('qdHurst', q.hurst, 'val'); setVal('qdHurstReg', q.hurst_regime);
      const g = q.portfolio_greeks || {};
      setVal('qdGreeks', `Δ ${g.delta ?? 0} | Θ ${g.theta ?? 0}`, 'val');
    }
    if(d.radar){
      setVal('rdPcr', d.radar.pcr !== null ? d.radar.pcr : 'N/A (Wknd)', 'val');
      setVal('rdWalls', `${d.radar.put_wall || '--'} / ${d.radar.call_wall || '--'}`, 'val');
      document.getElementById('oiExpLbl').innerText = d.radar.expiry ? ('Exp: ' + d.radar.expiry) : 'NSE Chain Offline (Weekend)';
      const rows = d.radar.oi_near_atm || [];
      if(rows.length){
        const maxOi = Math.max(...rows.map(r => Math.max(r.ce_oi, r.pe_oi)), 1);
        document.getElementById('oiChartBox').innerHTML = rows.map(r => {
          const cw = Math.round((r.ce_oi / maxOi) * 100);
          const pw = Math.round((r.pe_oi / maxOi) * 100);
          const tag = r.is_atm ? ' <b style="color:var(--cyan)">ATM</b>' : (r.is_call_wall ? ' <b style="color:var(--red)">CW</b>' : (r.is_put_wall ? ' <b style="color:var(--green)">PW</b>' : ''));
          return `<div style="display:grid;grid-template-columns:1fr 78px 1fr;align-items:center;gap:6px;margin:3px 0;">
            <div style="display:flex;justify-content:flex-end;align-items:center;gap:4px;">
              <span style="color:var(--muted);font-size:10px;">${(r.ce_oi/1e5).toFixed(1)}L</span>
              <div style="height:10px;width:${cw}%;background:linear-gradient(90deg,rgba(244,63,94,.55),var(--red));border-radius:3px 0 0 3px;min-width:2px;transition:width .4s ease;"></div>
            </div>
            <div style="text-align:center;font-weight:${r.is_atm?800:600};color:${r.is_atm?'var(--cyan)':'var(--text)'}">${r.strike}${tag}</div>
            <div style="display:flex;justify-content:flex-start;align-items:center;gap:4px;">
              <div style="height:10px;width:${pw}%;background:linear-gradient(90deg,var(--green),rgba(16,185,129,.55));border-radius:0 3px 3px 0;min-width:2px;transition:width .4s ease;"></div>
              <span style="color:var(--muted);font-size:10px;">${(r.pe_oi/1e5).toFixed(1)}L</span>
            </div>
          </div>`;
        }).join('');
      } else {
        document.getElementById('oiChartBox').innerHTML = '<div style="color:var(--muted);padding:14px 0;">Live NSE Option Chain OI will populate automatically during NSE market hours (Mon–Fri 09:15–15:30 IST).</div>';
      }
    }
    if(d.market_view){
      const mv = d.market_view;
      const lbl = document.getElementById('mvLabel');
      lbl.innerText = mv.view_label;
      lbl.style.color = mv.view==='bullish' ? 'var(--green)' : (mv.view==='bearish' ? 'var(--red)' : 'var(--amber)');
      document.getElementById('mvConf').innerText = mv.confidence + '% CONF';
      document.getElementById('mvScore').innerText = `Dir Score: ${mv.dir_score} | RSI-14: ${mv.rsi14}`;
      const clamped = Math.max(-4.5, Math.min(4.5, Number(mv.dir_score || 0)));
      const deg = Math.round((clamped / 4.5) * 90);
      const needle = document.getElementById('mvNeedle');
      if(needle){ needle.setAttribute('transform', `rotate(${deg} 90 88)`); }
      document.getElementById('mvMeterTxt').innerText = `Meter: ${mv.dir_score >= 0 ? '+' : ''}${mv.dir_score} / ±4.5`;
      if(mv.indicators){
        const ind = mv.indicators;
        const box = (k, v, col='var(--text)') => `<div style="background:var(--panel2);border:1px solid var(--border);border-radius:9px;padding:7px 9px;transition:border-color .2s;"><div style="font-size:10px;color:var(--muted)">${k}</div><div style="font-size:12.5px;font-weight:700;color:${col}">${v}</div></div>`;
        document.getElementById('mvIndGrid').innerHTML =
          box('EMA 20', ind.ema20.toLocaleString('en-IN'), d.spot>=ind.ema20?'var(--green)':'var(--red)') +
          box('EMA 50', ind.ema50.toLocaleString('en-IN'), d.spot>=ind.ema50?'var(--green)':'var(--red)') +
          box('EMA 200', ind.ema200.toLocaleString('en-IN'), d.spot>=ind.ema200?'var(--green)':'var(--red)') +
          box('SUPERTREND', ind.supertrend==='BULL'?'BULL ▲':'BEAR ▼', ind.supertrend==='BULL'?'var(--green)':'var(--red)') +
          box('RSI (14)', ind.rsi14, ind.rsi14>=55?'var(--green)':(ind.rsi14<=45?'var(--red)':'var(--amber)')) +
          box('ADX (14)', ind.adx14, ind.adx14>=22?'var(--cyan)':'var(--amber)') +
          box('ER (21)', ind.er21, ind.er21>=0.20?'var(--cyan)':'var(--muted)') +
          box('ATR (14)', ind.atr14 + ' pts', 'var(--text)');
      }
      document.getElementById('mvWhy').innerHTML = (mv.why || []).map(x => `<li>${x}</li>`).join('');
    }

    document.querySelectorAll('#regimeStrip .r-pill').forEach(el => el.classList.toggle('active', el.dataset.s === d.decision.strat));
    setVal('sigStrat', d.decision.strat);
    setVal('sigAction', d.decision.action);
    setVal('sigRules', `Hold: ${d.decision.hold_days}d | TP: ${d.decision.tp} | SL: ${d.decision.sl}`);
    setVal('sigSwitch', 'Switch: ' + d.decision.switch_next);

    if(d.open_pos){
      const op = d.open_pos;
      document.getElementById('openPosBox').innerHTML = `<b>OPEN:</b> ${op.strat}<br>${op.action}<br>Entry Spot: ₹${op.entry_spot} | Cost: ₹${op.total_est_cost} | Floating P&L: <b id="opUnr" class="${op.unrealized_pnl>=0?'pos':'neg'}">${fmtInr(op.unrealized_pnl)}</b>`;
    } else { document.getElementById('openPosBox').innerText = 'No open paper position.'; }

    const _lc = d.candles.length ? d.candles[d.candles.length-1] : null;
    const _csig = `${bot}:${d.candles.length}:${_lc?_lc.time:0}:${_lc?Math.round(_lc.close*100):0}:${(d.closed||[]).length}:${d.open_pos?d.open_pos.entry_ts:''}`;
    if(window._chartSig !== _csig && (!window._chartTfManual || window._chartTfManual === d.tf) && candleSeries){
      if(candleSeries){
        candleSeries.setData(d.candles.map(c=>({time:c.time, open:c.open, high:c.high, low:c.low, close:c.close})));
        ema50Series.setData(d.candles.map(c=>({time:c.time, value:c.ema50})));
        ema200Series.setData(d.candles.map(c=>({time:c.time, value:c.ema200})));
        window._lastCandle = _lc ? {time:_lc.time, open:_lc.open, high:_lc.high, low:_lc.low, close:_lc.close} : null;
        window._tickSpot = _lc ? _lc.close : null;
      }
      window._chartSig = _csig;
    }

    if(window._entryLine){ try{ if(candleSeries) candleSeries.removePriceLine(window._entryLine); }catch(e){} window._entryLine = null; }
    if(d.open_pos && d.open_pos.entry_spot && candleSeries){
      window._entryLine = candleSeries.createPriceLine({ price:Number(d.open_pos.entry_spot), color:'#22d3ee', lineWidth:1, lineStyle:2, axisLabelVisible:true, title:'ENTRY ' + d.open_pos.strat });
    }
    const snapTs = (tsStr) => {
      if(!tsStr || !d.candles.length) return null;
      const clean = tsStr.replace(' IST','').replace(' ','T') + 'Z';
      const target = Math.floor(new Date(clean).getTime() / 1000);
      if(isNaN(target)) return null;
      let best = d.candles[0].time, bestD = Math.abs(best - target);
      for(const c of d.candles){
        const diff = Math.abs(c.time - target);
        if(diff < bestD){ bestD = diff; best = c.time; }
      }
      return best;
    };
    const markers = [];
    (d.closed || []).forEach(t => {
      const tIn = snapTs(t.entry_ts);
      const tOut = snapTs(t.exit_ts);
      if(tIn){ markers.push({ time:tIn, position:'belowBar', color:'#10b981', shape:'arrowUp', text:'IN ' + (t.strat||'').slice(0,8) }); }
      if(tOut){ markers.push({ time:tOut, position:'aboveBar', color:(t.pnl>=0?'#10b981':'#f43f5e'), shape:'arrowDown', text:'OUT ' + fmtInr(t.pnl) }); }
    });
    if(d.open_pos){
      const tOp = snapTs(d.open_pos.entry_ts);
      if(tOp){ markers.push({ time:tOp, position:'belowBar', color:'#22d3ee', shape:'arrowUp', text:'OPEN ' + (d.open_pos.strat||'').slice(0,8) }); }
    }
    markers.sort((a,b) => a.time - b.time);
    if(candleSeries) candleSeries.setMarkers(markers);
    const jb = document.getElementById('journalBody');
    const jhtml = d.closed.map(t=>`
      <tr><td>${t.entry_ts}</td><td>${t.exit_ts}</td><td>${t.strat}</td><td>${t.action}</td>
      <td>₹${t.entry_spot} -> ₹${t.exit_spot}</td><td>${t.reason}</td>
      <td class="${t.pnl>=0?'pos':'neg'}">${fmtInr(t.pnl)}</td></tr>`).join('');
    if(jb._h !== jhtml){ jb._h = jhtml; jb.innerHTML = jhtml; }
  } catch (e) { if(seq === _reqSeq){ document.getElementById('liveTxt').innerText = 'RECONNECTING…'; setTimeout(refresh, 3000); } }
}

async function openTrade(){
  const bot_id = currentBot || 'nifty_h1_intraday';
  const lots = parseInt(document.getElementById('lotsIn').value || '0', 10);
  const expiry = document.getElementById('expSel').value || 'AUTO';
  const r = await fetch('/api/paper/open', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({lots, bot_id, expiry})});
  const j = await r.json(); if(!j.ok) alert(j.msg); refresh();
}
async function setExpiry(){
  const bot_id = currentBot || 'nifty_h1_intraday';
  const expiry = document.getElementById('expSel').value || 'AUTO';
  await fetch('/api/paper/set_expiry', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({bot_id, expiry})});
  refresh();
}
async function closeTrade(){
  const bot_id = currentBot || 'nifty_h1_intraday';
  const notes = prompt('Journal note (optional):', '') || '';
  const r = await fetch('/api/paper/close', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({reason:'MANUAL', notes, bot_id})});
  const j = await r.json(); if(!j.ok) alert(j.msg); refresh();
}
async function setCapital(reset){
  const bot_id = currentBot || 'nifty_h1_intraday';
  const capital = parseFloat(document.getElementById('capIn').value || '1000000');
  await fetch('/api/paper/set_capital', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({capital, reset_journal:reset, bot_id})});
  refresh();
}
async function toggleAuto(){ const bot = currentBot || 'nifty_h1_intraday'; await fetch('/api/paper/toggle_auto?bot=' + bot, {method:'POST'}); refresh(); }
async function logout(){ await fetch('/api/auth/logout', {method:'POST'}); location.href='/login'; }

async function loadChart(){
  ensureChart();
  const sel = document.getElementById('chartTf');
  const tf = sel ? sel.value : '1h';
  const bot = currentBot || 'nifty_h1_intraday';
  try {
    const r = await fetch(`/api/chart?tf=${tf}&bot=${bot}`, {cache:'no-store'});
    if(!r.ok) return;
    const d = await r.json();
    if(!candleSeries) return;
    candleSeries.setData(d.candles.map(c=>({time:c.time, open:c.open, high:c.high, low:c.low, close:c.close})));
    ema50Series.setData(d.candles.map(c=>({time:c.time, value:c.ema50})));
    ema200Series.setData(d.candles.map(c=>({time:c.time, value:c.ema200})));
    const lc = d.candles.length ? d.candles[d.candles.length-1] : null;
    window._lastCandle = lc ? {time:lc.time, open:lc.open, high:lc.high, low:lc.low, close:lc.close} : null;
    window._tickSpot = lc ? lc.close : null;
    window._chartSig = null;
    window._chartTfManual = tf;
    try { chart.timeScale().scrollToRealTime(); } catch(e) {}
  } catch(e) {}
}

async function pollTick(){
  if(document.hidden) return;
  const bot = currentBot || 'nifty_h1_intraday';
  const seq = _reqSeq;
  try {
    const r = await fetch(`/api/tick?bot=${bot}`, {cache:'no-store'});
    if(!r.ok) return;
    const t = await r.json();
    if(t.bot_id !== bot || seq !== _reqSeq) return;
    setVal('kUnr', fmtInr(t.unrealized_pnl), 'val ' + (t.unrealized_pnl>=0?'pos':'neg'));
    if(t.equity) setVal('kEq', '₹' + Math.round(t.equity).toLocaleString('en-IN'), 'val');
    if(t.spot) setVal('kSpot', '₹' + t.spot.toLocaleString('en-IN'), 'val');
    const opU = document.getElementById('opUnr');
    if(opU){ opU.innerText = fmtInr(t.unrealized_pnl); opU.className = (t.unrealized_pnl>=0?'pos':'neg'); }
    const tl = document.getElementById('tickLive');
    if(tl){ tl.innerText = '● LIVE ' + t.ts; tl.style.color = (t.unrealized_pnl>=0?'#10b981':'#f43f5e'); }
    if(candleSeries && window._lastCandle && t.spot && t.spot !== window._tickSpot){
      window._tickSpot = t.spot;
      const c = window._lastCandle;
      c.high = Math.max(c.high, t.spot); c.low = Math.min(c.low, t.spot); c.close = t.spot;
      try { candleSeries.update({time:c.time, open:c.open, high:c.high, low:c.low, close:c.close}); } catch(e) {}
    }
  } catch(e) {}
}

showTab(_ssGet('nifty_tab') || 'desk');
refresh();
setInterval(refresh, 30000);
setInterval(pollTick, 1000);
</script>
</body>
</html>
"""


LOGIN_PAGE = r"""<!DOCTYPE html>
<html lang="en"><head><meta charset="UTF-8"/><meta name="viewport" content="width=device-width,initial-scale=1.0"/>
<title>NIFTY QuantDesk | Login</title>
<style>
  body { margin:0; min-height:100vh; display:flex; align-items:center; justify-content:center;
         background:radial-gradient(circle at top right,#0e1a36,#060913 60%); color:#e2e8f0; font-family:Inter,system-ui,sans-serif; }
  .box { width:360px; background:#0f172a; border:1px solid #1e293b; border-radius:16px; padding:28px; box-shadow:0 20px 50px rgba(0,0,0,0.5); }
  h2 { margin:0 0 6px; font-size:20px; background:linear-gradient(90deg,#10b981,#06b6d4); -webkit-background-clip:text; -webkit-text-fill-color:transparent; }
  p { margin:0 0 20px; font-size:12px; color:#94a3b8; }
  label { display:block; font-size:11px; color:#94a3b8; margin:12px 0 5px; text-transform:uppercase; }
  input { width:100%; box-sizing:border-box; padding:10px 12px; border-radius:8px; border:1px solid #1e293b; background:#080d17; color:#e2e8f0; font-size:13px; }
  button { width:100%; margin-top:20px; padding:11px; border-radius:8px; border:none; font-weight:700; cursor:pointer;
           background:linear-gradient(90deg,#10b981,#06b6d4); color:#042f2e; font-size:13.5px; }
  .err { color:#f43f5e; font-size:12px; margin-top:10px; display:none; }
</style></head><body>
<form class="box" onsubmit="doLogin(event)">
  <h2>NIFTY QUANTDESK</h2>
  <p>NSE Options Radar & ₹10L Paper Bot — Sign in</p>
  <label>Email</label><input id="em" type="email" required placeholder="you@example.com"/>
  <label>Password</label><input id="pw" type="password" required placeholder="••••••••"/>
  <button type="submit">Sign In</button>
  <div class="err" id="errMsg"></div>
</form>
<script>
async function doLogin(e){
  e.preventDefault();
  const r = await fetch('/api/auth/login', {method:'POST', headers:{'Content-Type':'application/json'},
    body:JSON.stringify({email:document.getElementById('em').value, password:document.getElementById('pw').value})});
  const j = await r.json();
  if(j.ok){ location.href='/'; }
  else { const el=document.getElementById('errMsg'); el.innerText=j.msg||'Login failed'; el.style.display='block'; }
}
</script></body></html>"""


_NOCACHE = {"Cache-Control": "no-store, no-cache, must-revalidate", "Pragma": "no-cache"}


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request):
    if _verify_token(request.cookies.get(COOKIE_NAME)):
        return RedirectResponse("/", status_code=302)
    return HTMLResponse(LOGIN_PAGE, headers=_NOCACHE)


@app.get("/", response_class=HTMLResponse)
def home(request: Request):
    if not _verify_token(request.cookies.get(COOKIE_NAME)):
        return RedirectResponse("/login", status_code=302)
    return HTMLResponse(HTML_PAGE, headers=_NOCACHE)
