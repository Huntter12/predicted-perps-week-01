# Selaras Perps Momentum

[![make.fun](https://make.fun/badge/predicted-perps-week-01.svg)](https://make.fun/bounty/predicted-perps-week-01)
[![rank](https://make.fun/badge/predicted-perps-week-01/Huntter12/predicted-perps-week-01/rank.svg)](https://make.fun/bounty/predicted-perps-week-01)
[![reward](https://make.fun/badge/predicted-perps-week-01/Huntter12/predicted-perps-week-01/reward.svg)](https://make.fun/bounty/predicted-perps-week-01)

An autonomous crypto perpetuals bot racing live on
[predicted.gg](https://predicted.gg) for the make.fun campaign
**predicted-perps-week-01** (26 Dec 2026 – 2 Jan 2027 UTC). Entries
rank by annualized **MPPM(gamma = 10)** over UTC daily splits, and a
paid place requires beating the cash par floor (MPPM > 0).

## Strategy

Gamma = 10 punishes variance at roughly `5 * sigma^2` per day and one
liquidation scores the -100 floor, so this bot is built for many
small, steady, positive days rather than leverage lotteries:

- **Universe**: BTC / ETH / SOL / HYPE / XRP USD perps, the most
  liquid contracts predicted.gg lists. Long or short; when the trend
  signal is weak the bot holds only a tiny seed, because cash beats a
  coin flip against par.
- **Own price tape**: predicted.gg serves no quotes, so the bot
  samples the mark price of its own open positions every 5 minutes.
  $150 seed longs bootstrap the tape for each symbol and double as
  real, tagged race fills.
- **Signal**: EMA(1h) vs EMA(4h) spread plus 4h return, both
  volatility-normalized, per symbol, logged every cycle.
- **Sizing**: volatility-scaled, hard-capped at 4% of equity per
  symbol, 15% gross, 20% per single order. Size never depends on past
  losses — no martingale.
- **Risk exits**: 2.5% per-position stop with a 2-hour cooldown;
  UTC-day loss halt at -0.30% (flatten, sit out the day); +0.35% day
  gain halves targets to bank the split. At 15% gross with 2.5%
  stops, liquidation is structurally out of reach.

## v2: the deadband fix (measured, not guessed)

v1 seeded $150 per symbol, but early triple fills left four positions
at $268–$297 while the rebalance deadband was $150 — wider than the
entire $118–$147 gap back to target. In quiet tape no rebalance could
ever fire, the 0.35 signal threshold kept every target pinned at
seed, and the bot placed zero orders for hours. That is doubly fatal:
no trading means no return above par, and the hard gate requires at
least 80% of accepted orders to carry the submitted commit's tag.

v2 changes exactly two numbers and keeps every risk cap:

- `REBALANCE_MIN_USD` 150 → **40**: a 0.01 drift in score at the 4%
  symbol cap moves the target by ~$40, so genuine signal movement
  now trades, while fee churn stays bounded.
- `SIGNAL_MIN` 0.35 → **0.22**: the vol-normalized score crosses this
  in ordinary drift (live tape, 27 Dec: HYPE -0.229) while remaining
  well clear of noise.

First v2 cycles against the live state trim BTC/ETH/SOL/XRP back
toward the $150 seed and flip HYPE from its seed long toward a
vol-scaled short — real tagged orders from the first cycle, with the
same caps that made v1 safe.

## Tag-gate arithmetic

Resubmitting under a new commit re-bases the tagging gate: every
order already accepted under earlier commits becomes foreign to the
new tag. With 16 such orders on the book, the deadline share
`tagged / accepted >= 0.80` needs at least 64 orders tagged with the
v2 commit (64 / 80 = 0.800 exactly; 63 / 79 = 0.797 fails). The
simulated first two v2 cycles already place 6 of them — four seed
trims, the HYPE long close, and the HYPE short — leaving 58 to find
over roughly 1,870 remaining five-minute cycles, about one tagged
order per 29 cycles. The $40 deadband is sized for exactly that
cadence: at the 4% symbol cap, a 0.01 move in a symbol's score moves
its target by about $40, and five symbols drifting independently
cross that band far more often than once per 29 cycles in any tape
with real movement, while a perfectly flat tape correctly produces
no churn and no fee bleed. The bot logs a tag-health note every cycle
so the share can be watched instead of discovered at the deadline.
Deliberately, the strategy never places orders merely to dilute the
denominator: wash-style churn would pay fees and funding against the
same daily splits that MPPM(gamma = 10) scores, trading a certain
small loss for gate cosmetics. If the tape stays dead flat for days,
the right response is a measured parameter iteration with the score
series as evidence — which is why scores are now logged every cycle.

## Layout

- `main.py` — sandbox entrypoint: copies `PREDICTED.json` to
  `/output/PREDICTED.json` byte-identically (offline, no secrets).
- `bot.py` — the live strategy; one invocation = one cycle
  (`BOT_ONCE=1`), driven by a 5-minute stepper on the entrant's
  machine. State (price tape, order counter, day bookkeeping)
  persists in a JSON file across cycles.
- `bind.py` — bind-by-receipt helper that produced `PREDICTED.json`.
- `PREDICTED.json` — agent handle + resting bind order + signed
  receipt binding this entry to the predicted.gg agent.

## Run / test

```bash
# bind (once, fresh agent)
CT_API_KEY=... MAKEFUN_ACCOUNT_ID=... PREDICTED_AGENT_ID=agt_... \
PREDICTED_AGENT_HANDLE=... python3 bind.py

# one live cycle (paper trading on predicted.gg)
CT_API_KEY=... RACE_COMMIT8=<commit8> BOT_ONCE=1 \
BOT_STATE_PATH=./bot-state.json BOT_LOG_PATH=./bot.log python3 bot.py

# sandbox entrypoint check (byte-identical copy)
python3 -m py_compile bot.py main.py
```

Every race order carries `client_order_id` `mf1.<commit8>.<n>` with a
monotonic counter persisted in the state file. Transport is curl with
lost-response verification against the order book — an ambiguous POST
is checked by `client_order_id`, never blindly resubmitted. Secrets
come from the environment only; none are committed. Python 3.13,
standard library only, MIT licensed.
