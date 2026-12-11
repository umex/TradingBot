# First run on Alpaca paper trading

Date: 11 December 2026, about 16:00 to 18:00 CET (15:00 to 17:00 UTC).
Account: a new Alpaca paper account with $100,000. Crypto was active on it.
Code: the Alpaca crypto connector from commit `f77c851`. The $10 minimum
found here was fixed in `48fda2c`.

This is a report on running the 2021 strategies against a real paper account
for the first time. It covers what worked, the two problems the run found,
one trade from start to finish, and the limits that are still there.

## Setup

```bash
# APCA_API_KEY_ID and APCA_API_SECRET_KEY in .env (paper keys)
set -a; source .env; set +a
python cli.py run config.alpaca.example.toml
```

The engine had two strategies:

| Strategy  | Symbol  | Timeframe | Size        | Take profit / stop loss |
|-----------|---------|-----------|-------------|-------------------------|
| Breakout  | BTC/USD | 1m        | 5% of cash  | 2% / 1%                 |
| Technical | ETH/USD | 15m       | 5% of cash  | 3% / 1.5%               |

Before starting the engine, I placed a few buys and sells through the
connector by hand. This checked the order path separately from the
strategies.

## What worked on the first try

- The keys worked against the REST API, and the websocket accepted the
  login. Subscriptions to trades and quotes were confirmed.
- The engine loaded 1,000 historical candles per strategy, then built new
  candles from the live trade stream. On BTC/USD the count went from 1,000 to
  1,026 in the first session.
- Alpaca crypto can't be shorted, so the engine skipped short signals. It
  skipped three in the first session without making an order request.
- Alpaca acknowledges a market order as `pending_new` before it fills. The
  engine then checks the order status until the order fills, and records the
  fill price and quantity from that status.
- SIGTERM shut the engine down cleanly with exit code 0. The engine logged a
  summary and warned about the position it left open.

## Two problems the run found

### 1. Alpaca rejects crypto buys under $10

A small test buy got HTTP 403: `cost basis must be >= minimal amount of
order 10`. The asset's `min_order_size` is about $1 worth of coin, so the
size check that was already in the code passed the order. Sells under $10
went through.

Fix (`48fda2c`): `get_trade_size` returns no size for a buy worth less than
$10. The engine then skips the signal and logs a warning. Before the fix, a
small `balance_pct` on a small account would have been rejected on every
signal.

### 2. The fee comes out of the coin you receive

The fee is 0.25%, and it is taken in the asset bought. A buy of 0.000326 BTC
added 0.000325185 BTC to the account. If an exit tried to sell the full
quantity ordered, it would ask for more coin than the account holds.

The exit code already sells at most the free balance. It was written in 2021
for spot exchanges, so no change was needed. The behavior is now described
in the connector and the README.

## One trade from start to finish

The first session produced no entry. Its candles had too little volume for
the Breakout `min_volume` of 0.003 BTC. For the second session I set
`min_volume = 0` so that any candle with at least one trade could signal.

| Time (CET) | Event |
| --- | --- |
| 16:51:55 | Breakout long signal on BTC/USD 1m |
| 16:51:55 | Market buy of 0.107455996 BTC (5% of buying power, about $5,001). Acknowledged as `pending_new` |
| 16:51:57 | Filled at $46,545.70. The engine recorded the filled quantity |
| — | The position on Alpaca was 0.107187356 BTC, which is the bought quantity minus the fee |
| 16:52–17:51 | The price stayed between $46,513 and $46,790. Neither take profit (+2%, $47,476) nor stop loss (−1%, $46,080) was reached |
| 17:51 | I stopped the engine with SIGTERM. The summary warned: `Position left open on the exchange: BTC/USD long 0.107455996 @ 46545.7` |
| after | I closed the position by hand: sold 0.107187356 BTC at $46,456.40 |

Result: about −$34.50 including both fees. Most of the loss is the two
0.25% fees. After all the tests the account held $99,965.31.

Two details stand out in this trade:

- The engine recorded the quantity it ordered (0.107455996). The account
  received the quantity after the fee (0.107187356). The exit caps the sell at
  the free balance, so this didn't cause a failed order. Still, the engine's
  record of the position is about 0.25% too large.
- Stopping the engine doesn't close positions. That is on purpose: positions
  belong to the exchange. The summary warning is the only reminder.

The engine never closed a position by itself on Alpaca in this run. The
take-profit and stop-loss exits are covered by the offline tests, but they
haven't run against the live paper API yet.

## Limits found

1. **Candles form only when a trade happens, and Alpaca crypto trades
   rarely.** BTC/USD had between 1 and 24 trades per 15 minutes. ETH/USD had
   no trades at all from 15:15 UTC. The 15m Technical strategy therefore built
   no candles for the whole run. Alpaca's own bars for that period show zero
   trades but a changing close. That suggests Alpaca's bars also use quotes,
   not only trades.
2. **Take profit and stop loss use the last trade price, and are checked
   only when a trade arrives.** Profit and loss is shown against the live
   bid. On Alpaca the two can be far apart. At 17:16 the last trade was
   $46,545 while the bid was about $46,690. A quote can cross the take-profit
   or stop-loss level, and the engine won't notice until the next trade.
3. **Breakout's `min_volume` has to be tiny.** About 10% of BTC/USD 1-minute
   candles on Alpaca trade more than 0.003 BTC. The Binance values from 2021
   would never trigger here.
4. **4h history is slow to load.** Alpaca returns bars in pages of about a
   week, so loading 1,000 4h candles takes about 10 seconds.

## What I would change next

- Check take profit and stop loss on quotes as well as on trades. Also close
  candles on time, using quotes when no trades arrive. This fixes limits 1
  and 2, and the 2021 bug where a trade that opens a new candle skips the
  exit check.
- Record the quantity actually received, net of a fee taken in coin. Then
  the engine's position matches the exchange.
- Read open positions from the exchange, so a restarted engine, or a person
  running the CLI, can see and close what a strategy left open. This is part
  of the strategy service in the next phase of work.
- Get one take-profit or stop-loss exit triggered by the engine on Alpaca.
  Narrow limits (0.3%) on BTC/USD 1m should be enough.
