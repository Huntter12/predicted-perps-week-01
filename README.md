# Selaras Perps Momentum

[![make.fun](https://make.fun/badge/predicted-perps-week-01.svg)](https://make.fun/bounty/predicted-perps-week-01)
[![rank](https://make.fun/badge/predicted-perps-week-01/Huntter12/predicted-perps-week-01/rank.svg)](https://make.fun/bounty/predicted-perps-week-01)
[![reward](https://make.fun/badge/predicted-perps-week-01/Huntter12/predicted-perps-week-01/reward.svg)](https://make.fun/bounty/predicted-perps-week-01)

Live entry for the make.fun campaign **predicted-perps-week-01**
(26 Dec 2026 – 2 Jan 2027 UTC), trading crypto perpetuals on
[predicted.gg](https://predicted.gg) paper markets. Ranking uses
annualized **MPPM(gamma = 10)** across UTC daily splits; only
entries above the cash par floor can take a paid place.

## Design intent

Gamma-10 scoring punishes variance far harder than it rewards
return, and a liquidation collapses the score to the floor. The
winning shape is boring on purpose: small diversified trend
exposure, strict caps, early exits, and long stretches near cash
when no symbol offers a real trend.

Universe: BTC, ETH, SOL, HYPE and XRP perpetuals. The venue
publishes no quotes, so the bot samples its own mark tape from
position marks every five minutes and keeps a $150 seed position
per symbol alive so the tape never goes dark. Signal is an
EMA(1h) vs EMA(4h) spread plus a four-hour return, each
volatility-normalized and tanh-bounded; sizing scales with signal
strength and inversely with realized volatility, capped at 4% of
equity per symbol and 15% gross.

Guardrails: 20% single-order cap, 2.5% adverse-move stop with a
two-hour symbol cooldown, UTC-day halt at -0.30% that flattens the
book, and target halving after a +0.35% day.

## Iteration history (measured, not guessed)

- **v1** seeded correctly but its $150 rebalance deadband was wider
  than the distance back to target: safe, inert, and unable to
  reach the 80% tagged-order gate.
- **v2** narrowed the deadband to $40 and lowered the signal gate
  to 0.22. Orders flowed, but equity bled ~$9.4/hour. Forensics
  over 343 cycles / 938 accepted orders found one defective branch:
  on any positive gap with a short position, v2 bought back the
  *entire* short — including same-sign trims where the target was
  still short. 162 of 173 big-to-zero transitions were that defect,
  forcing ~$770k of close-and-reopen turnover in 28.6 hours; the
  bleed was 3.5bp of turnover, i.e. transaction cost on churn, not
  a wrong directional call.
- **v3** (this commit) changes exactly three measured things:
  1. **Short-trim fix** — a short is covered in full only when the
     target is flat or long; a same-sign trim buys back only the
     gap notional, mirroring the long side.
  2. **Signed seed** — the weak-signal seed follows the sign of the
     weak score instead of always seeding +$150 long, which used
     to force a full cover plus a long seed after a short.
  3. **Deadband $40 → $10** — replay of the logged score series
     shows cost is turnover path length, not order count: a smaller
     deadband gives more, smaller genuine rebalances at roughly the
     same turnover. Replay: 35.3 orders/hour, $6,864/hour turnover,
     ~$2.40/hour cost at 3.5bp (−74%), while preserving the
     tagged-order rate the 80% gate needs after a resubmit.

Replay validation: the simulator reproduced the buggy bot at 926
orders / $756k turnover against the actual 936 / $770k, and cost
$265 against the actual $268 bleed, before the candidate numbers
above were trusted.

## How it runs

A scheduler invokes `bot.py` once per five-minute cycle with
`BOT_ONCE=1`. Persistent JSON state carries the mark tape, the
monotonic order-tag counter (`mf1.<commit8>.<n>`), cooldowns and
day bookkeeping across restarts and resubmits. Transport is curl
with lost-response verification by `client_order_id` — a possibly
booked order is never blindly resent. Credentials come only from
environment variables; no external data API is called.

`main.py` is the offline sandbox entrypoint: it copies the signed
`PREDICTED.json` bind receipt to `/output` byte for byte.
`bind.py` produced that receipt for the same agent,
Selaras Perps Momentum, across all three iterations.
