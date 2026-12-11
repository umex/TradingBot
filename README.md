# TradingBot

[![Tests](https://github.com/umex/TradingBot/actions/workflows/tests.yml/badge.svg)](https://github.com/umex/TradingBot/actions/workflows/tests.yml)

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
python cli.py gui
```

The GUI is optional: `cli.py gui` opens the 2021 tkinter app, and
`cli.py run` (below) does the same trading without it.

Credentials are read from the `BINANCE_TESTNET_KEY` and
`BINANCE_TESTNET_SECRET` environment variables. Never use live keys with
this code.

## Alpaca paper trading

`engine/connectors/alpaca.py` connects the same strategies to Alpaca's
paper-trading API for crypto: assets, historical bars, account and
positions, market orders, and the real-time trades and quotes stream. A
strategy picks its exchange in the config, so one file can run strategies on
both exchanges.

```bash
# ALPACA_API_KEY and ALPACA_SECRET_KEY in .env (paper keys)
set -a; source .env; set +a
python cli.py run config.alpaca.example.toml
```

The variable names are the ones Alpaca's CLI and MCP server use, so one
`.env` serves all three. The SDK names `APCA_API_KEY_ID` and
`APCA_API_SECRET_KEY` still work when the new ones are not set.

Differences from Binance that the code handles:

- Crypto on Alpaca is spot only, so short signals are skipped.
- Fees are taken from the coin received, so an exit sells at most what is
  actually held.
- Market orders are acknowledged before they fill; the fill price and
  quantity are picked up by the order status check.
- Volumes are much smaller, so the Breakout `min_volume` in
  `config.alpaca.example.toml` is in fractions of a coin.
- Historical bars come in pages of about a week, which the connector follows
  until it has 1,000 candles.

US equities are not connected yet.

[docs/first-alpaca-run.md](docs/first-alpaca-run.md) reports the first run
on a paper account: what worked, the two problems it found, one trade from
start to finish, and the limits that are still there.

## Tests

```bash
pip install -r requirements-dev.txt
python -m pytest
```

GitHub Actions runs the same suite on Python 3.12 and 3.14 for every push
and pull request, and builds the Docker image.

The tests run offline against a fake exchange client. They cover the
indicators (RSI against hand-computed values, MACD against a written-out
EMA), both signal functions, candle building from the trade stream,
take-profit and stop-loss exits, the strategy factory, and the CLI config.

## Running headless

`cli.py run` runs the strategies listed in a TOML file without the GUI, logs to
stdout, and shuts down cleanly on Ctrl+C or SIGTERM. Copy
`config.example.toml` to start your own.

```bash
set -a; source .env; set +a
python cli.py run config.example.toml
```

Or in a container, which ships only the engine and the CLI:

```bash
docker build -t tradingbot .
docker run --rm --env-file .env tradingbot
docker run --rm --env-file .env -v "$PWD/my-config.toml:/app/config.toml:ro" tradingbot run config.toml
```
