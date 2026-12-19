# NIFTY QuantDesk Options Bot

Regime-adaptive NSE NIFTY 50 Options Radar, QuantDesk Analytics, and `₹10,00,000` Paper-Trading Engine with 3 independent bots:

1. **Bot 1 — `nifty_h1_intraday`** (`H1 Intraday 09:15–15:15 IST`, Nearest Weekly, ZERO overnight gap risk | 2Y PF 1.32, PSR 99.7%, DSR 96.0%)
2. **Bot 2 — `nifty_1d_positional`** (`1D Positional NoBearCall`, Nearest Weekly 7 DTE / 5d hold | 5Y PF 1.33, OOS26 PF 2.26)
3. **Bot 3 — `nifty_next_weekly`** (`Next-Weekly 14 DTE / 7d hold` | 5Y PF 1.41, MaxDD 6.5%, 2x Cost PF 1.19)

## Features
- **Authentication:** Signed `HttpOnly` cookie login (`/login`) protecting dashboard & API endpoints.
- **PostgreSQL + Local JSON Journals:** Automatically persists all 3 bots' trading journals to PostgreSQL (`nifty_journals` table) when `DATABASE_URL` is set, or local JSON files otherwise.
- **Backtest-Proven Regime Router:** `Bull_Put_Spread` (Uptrend), `VRP_Iron_Condor` (Sideways Chop), `NO_TRADE_CASH` (Downtrend guard).
- **Live NSE Option-Chain Radar:** PCR, Put/Call OI Walls, near-ATM Call vs Put OI mirror chart, and multi-expiry selector (`Nearest`, `Next Weekly`, `Monthly`, or exact NSE expiry dates).
- **Detected Market View + Sentiment Meter:** Live SVG gauge (`-4.5` Bearish to `+4.5` Bullish) + 8-indicator snapshot (`EMA20/50/200`, `Supertrend`, `RSI14`, `ADX14`, `ER21`, `ATR14`).
- **QuantDesk Analytics:** Parkinson Vol, Garman-Klass Vol, VRP, Hurst Exponent, and Live Portfolio Greeks.

## Coolify Deployment (Docker + PostgreSQL)
1. Create a **PostgreSQL** database in Coolify and copy its connection string (`DATABASE_URL`).
2. Deploy this GitHub repo using **Dockerfile** (`PORT=8642`).
3. Set Coolify Environment Variables:
   - `DATABASE_URL`: `postgresql://user:pass@host:5432/dbname`
   - `NIFTY_AUTH_EMAIL`: your login email
   - `NIFTY_AUTH_PASSWORD`: your dashboard password
   - `NIFTY_SESSION_SECRET`: random 32+ char hex secret

## Run Locally
```bash
pip install -r requirements.txt
uvicorn nifty_dashboard:app --host 127.0.0.1 --port 8642
```
Open `http://127.0.0.1:8642`.
