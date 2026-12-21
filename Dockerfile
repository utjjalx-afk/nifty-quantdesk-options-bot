FROM python:3.11-slim

WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends git && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY nifty_engine.py nifty_auto_trader.py nifty_dashboard.py ./
COPY static ./static

EXPOSE 8642
CMD ["sh", "-c", "uvicorn nifty_dashboard:app --host 0.0.0.0 --port ${PORT:-8642}"]
