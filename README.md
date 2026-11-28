# TradingBot.Alpaca

Learning project from 2021, revived for Alpaca.

This started as my copy of a Python crypto trading bot course project in 2021:
a tkinter desktop app that connects to the Binance Futures testnet (and Bitmex)
over REST and websockets, builds candles from the trade stream, and runs two
simple indicator strategies (RSI + MACD, and a candle breakout) with
percentage take-profit and stop-loss.

In November 2026 I am bringing it back to life, cleaning it up, decoupling the
trading engine from the GUI, and pointing it at Alpaca's paper-trading API.
The git history is the point: the first commit is the 2021 code as it was,
with only secrets and local artifacts removed. Everything after that is the
rework.

## State of the first commit

- Python 3, tkinter GUI, Binance Futures testnet and Bitmex testnet connectors.
- Strategies: `TechnicalStrategy` (RSI + MACD) and `BreakoutStrategy`.
- Watchlist, strategy editor and trade log saved to a local SQLite workspace.
- Known bugs are left in on purpose and fixed in later commits.

## Running it

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env   # then fill in your Binance Futures TESTNET key pair
set -a; source .env; set +a
python main.py
```

Credentials are read from the `BINANCE_TESTNET_KEY` and
`BINANCE_TESTNET_SECRET` environment variables. Never use live keys with
this code.
