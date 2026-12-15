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
pip install -e .      # the dependencies, and the tradingbot command
cp .env.example .env   # then fill in your Binance Futures TESTNET key pair
set -a; source .env; set +a
tradingbot gui
```

`python cli.py ...` does the same as `tradingbot ...` without installing.

The GUI is optional: `tradingbot gui` opens the 2021 tkinter app, and
`tradingbot run` (below) does the same trading without it.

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
tradingbot run config.alpaca.example.toml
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

## Daemon and local API

`tradingbot daemon` runs strategies like `tradingbot run`, and also serves a
small JSON API on 127.0.0.1:8787 to start, list and stop them while it runs,
see positions and trades, and close positions. `--config FILE` starts the
strategies in a config file right away.

Every call except `/v1/health` needs a bearer token, so that other programs
and web pages open in a browser can't place orders through it. Nothing has
to be set up: on first start the daemon writes a random token to
`~/.config/tradingbot/api-token`, readable only by you, and clients on the
same machine read it from there. `TRADINGBOT_API_TOKEN` overrides the file.

The `strategy`, `position` and `trade` commands are the client. Like
Alpaca's own CLI, they print JSON on stdout, print errors as JSON on stderr,
and exit with 0 on success, 1 on an error and 2 on an authentication
problem. `--dry-run` prints the request a command would send without
sending it.

```bash
set -a; source .env; set +a
tradingbot daemon &

tradingbot strategy types
tradingbot strategy start --exchange alpaca --type breakout --symbol BTC/USD \
    --timeframe 1m --balance-pct 5 --take-profit 2 --stop-loss 1 --param min_volume=0.003
tradingbot strategy list
tradingbot position list --exchange Alpaca
tradingbot trade list --strategy-id 1
tradingbot strategy stop 1 --close-position
tradingbot position close --exchange Alpaca --symbol BTC/USD
```

`TRADINGBOT_API_URL` (or `--url`) points the commands at a daemon on another
port. Any other program can call the API directly:

```bash
H="Authorization: Bearer $(cat ~/.config/tradingbot/api-token)"
curl -H "$H" localhost:8787/v1/strategies
```

The endpoints and error codes are listed at the top of
[engine/api.py](engine/api.py). Strategies don't survive a restart of the
daemon; positions do, because they live on the exchange.

## Guardrails

Every strategy start goes through the same limits, whether it comes from
`tradingbot run`, the daemon's API or the CLI commands
([engine/guardrails.py](engine/guardrails.py)):

- **Paper and testnet only.** Each exchange client reports whether it is on
  a paper or testnet account, and any client that isn't is refused before a
  strategy uses it. There is no setting to allow live trading.
- **`balance_pct` at most 10 per strategy**, or `TRADINGBOT_MAX_BALANCE_PCT`.
- **At most 5 strategies running at once**, or `TRADINGBOT_MAX_STRATEGIES`.

With the defaults the strategies commit at most about half the balance at
once. A start over a limit fails with error code `guardrail` (HTTP 403) and
starts nothing. `strategy types` shows the limits in force.

## Tests

```bash
pip install -r requirements-dev.txt
python -m pytest
```

GitHub Actions runs the same suite on Python 3.12 and 3.14 for every push
and pull request, and builds and runs the Docker image.

The tests run offline against a fake exchange client. They cover the
indicators (RSI against hand-computed values, MACD against a written-out
EMA), both signal functions, candle building from the trade stream,
take-profit and stop-loss exits, the strategy factory, the strategy service,
the local API (served for real on a random port) and the CLI commands.

## Running headless

`tradingbot run` runs the strategies listed in a TOML file without the GUI,
logs to stdout, and shuts down cleanly on Ctrl+C or SIGTERM. Copy
`config.example.toml` to start your own.

```bash
set -a; source .env; set +a
tradingbot run config.example.toml
```

## Docker

The image runs `tradingbot daemon`, with the same API and commands as
above. It has no tkinter, so `tradingbot gui` doesn't work in it.

```bash
docker build -t tradingbot .
docker run -d --name tradingbot --env-file .env -p 127.0.0.1:8787:8787 tradingbot

docker exec tradingbot tradingbot strategy start --exchange alpaca --type breakout \
    --symbol BTC/USD --timeframe 1m --balance-pct 5 --take-profit 2 --stop-loss 1
docker exec tradingbot tradingbot strategy list
docker logs -f tradingbot
docker stop tradingbot    # SIGTERM: stops the strategies and logs a summary
```

Inside the container the daemon listens on 0.0.0.0, because the image sets
`TRADINGBOT_API_HOST=0.0.0.0`: on the container's own 127.0.0.1 it couldn't
be reached through a published port. `-p 127.0.0.1:8787:8787` publishes the
port on this machine only, and the token still protects every call except
`/v1/health`, which the image's health check uses (`docker ps` shows
"healthy").

`docker exec` runs the commands inside the container, where they find the
token the daemon created. It stays there until the container is removed. To
use the commands from this machine instead, give them that token:

```bash
export TRADINGBOT_API_TOKEN=$(docker exec tradingbot cat /home/bot/.config/tradingbot/api-token)
tradingbot strategy list
```

Or set `TRADINGBOT_API_TOKEN` in `.env`, so the daemon (through
`--env-file`) and your shell (through `source .env`) use the same one.

Strategies from a config file, started with the daemon, and the headless
runner without the API:

```bash
docker run -d --name tradingbot --env-file .env -p 127.0.0.1:8787:8787 \
    -v "$PWD/my-config.toml:/app/config.toml:ro" tradingbot daemon --config config.toml
docker run --rm --env-file .env --no-healthcheck tradingbot run config.example.toml
```
