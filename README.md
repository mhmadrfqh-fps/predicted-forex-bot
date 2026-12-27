# Forex Steady Momentum

[![make.fun · predicted-forex-week-01](https://make.fun/badge/predicted-forex-week-01.svg)](https://make.fun/bounty/predicted-forex-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-forex-week-01)
[![rank](https://make.fun/badge/predicted-forex-week-01/mhmadrfqh-fps/predicted-forex-bot/rank.svg)](https://make.fun/bounty/predicted-forex-week-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-forex-week-01)
[![reward](https://make.fun/badge/predicted-forex-week-01/mhmadrfqh-fps/predicted-forex-bot/reward.svg)](https://make.fun/bounty/predicted-forex-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-forex-week-01)

A conservative live forex bot for the make.fun `predicted-forex-week-01`
race on predicted.gg, scored by annualized MPPM at gamma = 10 over five
forex trading days. At that risk aversion variance is punished hard and
a liquidation scores the -100 floor, so this bot is built to compound
small, steady edges rather than swing for a lottery return.

## How it trades

- **Universe:** EUR-USD, GBP-USD, AUD-USD, USD-CAD and USD-CHF
  (`.KRAKEN` venue), filtered every cycle against
  `GET /v1/instruments?asset_class=fx`; a pair that leaves the list is
  only reduced or closed.
- **Signal:** hourly closes from Kraken's public OHLC endpoint seed the
  history instantly. Each cycle blends EMA(12h)/EMA(48h) trend, 24h
  momentum and 6h momentum, each normalized by 48h realized volatility
  and squashed with `tanh` into a score in [-1, 1]. Scores inside a
  ±0.12 dead-band target flat, so noise does not churn the account.
- **Sizing:** target per pair at most 9% of equity, total gross at most
  30% of equity, one order at most 10% of equity (the race allows 25%).
  Against 5% major-currency margin that is a very large liquidation
  buffer.
- **Execution:** predicted.gg market orders fill only up to displayed
  size, so the bot tops positions up over successive 5-minute cycles
  toward target and rests inside a 0.8%-of-equity tolerance band. This
  produces the required 10+ fills organically.
- **Risk brakes:** targets halve at -1.5% from starting equity and the
  bot flattens permanently at -3%. No orders in the daily
  16:55-17:15 New York rollover pause; positions are never flipped in
  a single order.

## Files

- `main.py` — sandbox entrypoint; copies `/bot/PREDICTED.json` to
  `/output/PREDICTED.json` and nothing else.
- `bot.py` — the live bot (Python 3 stdlib only, no dependencies).
- `PREDICTED.json` — bind-by-receipt for agent `forex-steady-momentum`
  ("Forex Steady Momentum"): a resting BTC-USD limit buy at $1 carrying
  the deterministic `mf1:` nonce, plus the signed receipt.

## Running it

```sh
python3 bot.py --dry-run --once          # print targets, no orders
COMMIT8=<submitted-sha8> CT_API_KEY=<agent key> python3 bot.py
```

Every race order is tagged `mf1.<commit8>.<n>`; the counter persists in
`~/.forex-steady-momentum-state.json` (override with `STATE_FILE`),
outside the repository. The API key is read from the environment only
and is never committed.

## License

MIT — see `LICENSE`.
