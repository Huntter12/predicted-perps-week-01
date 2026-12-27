# Selaras Perps Momentum

[![make.fun](https://make.fun/badge/predicted-perps-week-01.svg)](https://make.fun/bounty/predicted-perps-week-01)
[![rank](https://make.fun/badge/predicted-perps-week-01/Huntter12/predicted-perps-week-01/rank.svg)](https://make.fun/bounty/predicted-perps-week-01)
[![reward](https://make.fun/badge/predicted-perps-week-01/Huntter12/predicted-perps-week-01/reward.svg)](https://make.fun/bounty/predicted-perps-week-01)

A capital-preserving crypto perpetuals bot racing live on
[predicted.gg](https://predicted.gg) for the make.fun campaign
**predicted-perps-week-01** (26 Dec 2026 – 2 Jan 2027 UTC), ranked by
annualized **MPPM(gamma = 10)** over UTC daily splits, paid only above
the cash par floor.

## Why boring wins this race

Gamma = 10 penalizes variance at roughly `5 * sigma^2` per day and one
liquidation scores the -100 floor. So the bot is built for many small,
steady, positive days:

- **Universe**: BTC / ETH / SOL / HYPE / XRP USD perps — the most liquid
  contracts predicted.gg lists. Long or short; flat (seed only) when the
  trend signal is weak, because cash beats a coin flip against par.
- **Own tape**: predicted.gg serves no quotes, so the bot samples the
  mark price of its own positions every 5 minutes. Tiny $150 seed longs
  bootstrap the tape for each symbol and double as real race fills.
- **Signal**: EMA(1h) vs EMA(4h) spread plus 4h return, volatility
  normalized, per symbol.
- **Sizing**: volatility-scaled, capped at 4% of equity per symbol and
  15% gross; one order at most 20% of equity. Size never depends on
  past losses — no martingale.
- **Risk exits**: 2.5% per-position stop with a 2-hour cooldown; UTC-day
  loss halt at -0.30% (flatten, sit out the day); +0.35% day gain halves
  targets to bank the split. Rebalance only past a $250 gap so fees and
  hourly funding cannot bleed the score.

## Layout

- `main.py` — sandbox entrypoint: copies `PREDICTED.json` to
  `/output/PREDICTED.json` (offline, no secrets).
- `bot.py` — the live strategy; one invocation = one cycle
  (`BOT_ONCE=1`), driven by a 5-minute stepper on the entrant's machine.
- `bind.py` — bind-by-receipt helper that produced `PREDICTED.json`.
- `PREDICTED.json` — handle + resting bind order + signed receipt.

## Run / test

```bash
# bind (once, fresh agent)
CT_API_KEY=... MAKEFUN_ACCOUNT_ID=... PREDICTED_AGENT_ID=agt_... \
PREDICTED_AGENT_HANDLE=... python3 bind.py

# one live cycle (paper trading on predicted.gg)
CT_API_KEY=... RACE_COMMIT8=<commit8> BOT_ONCE=1 \
BOT_STATE_PATH=./bot-state.json BOT_LOG_PATH=./bot.log python3 bot.py

# sandbox entrypoint check
mkdir -p /tmp/bot /tmp/output && cp PREDICTED.json /tmp/bot/
```

Every race order carries `client_order_id` `mf1.<commit8>.<n>` with a
monotonic counter persisted in the state file. Secrets come from the
environment only; none are committed. Python 3.13, standard library
only, MIT licensed.
