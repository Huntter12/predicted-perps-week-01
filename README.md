# Selaras Perps Momentum

[![make.fun](https://make.fun/badge/predicted-perps-week-01.svg)](https://make.fun/bounty/predicted-perps-week-01)
[![rank](https://make.fun/badge/predicted-perps-week-01/Huntter12/predicted-perps-week-01/rank.svg)](https://make.fun/bounty/predicted-perps-week-01)
[![reward](https://make.fun/badge/predicted-perps-week-01/Huntter12/predicted-perps-week-01/reward.svg)](https://make.fun/bounty/predicted-perps-week-01)

Entry for **predicted-perps-week-01** on make.fun: a week of paper
crypto perpetuals on [predicted.gg](https://predicted.gg), scored
by annualized MPPM at gamma ten over UTC day splits. Only entries
finishing above the cash floor can be paid, so the strategy is
built to be boring: small trend exposure, strict caps, early exits.

## How it trades

BTC, ETH, SOL, HYPE and XRP perpetuals. The venue shows no quotes,
so the bot keeps a small seed position in each symbol and samples
its own mark tape every five minutes. The signal blends a one-hour
versus four-hour EMA spread with the four-hour return, both scaled
by realised volatility. Position size follows signal strength,
shrinks as volatility rises, and is capped at four percent of
equity per symbol and fifteen percent gross.

Brakes: a fifth of equity per single order at most, a two and a
half percent adverse stop with a two-hour cooldown, a UTC-day halt
at minus 0.30 percent that flattens everything, and halved targets
once the day is up 0.35 percent.

## What the log taught us

Version one seeded fine but could not rebalance inside its own
deadband, so it never traded and could not reach the eighty
percent tagged-order requirement. Version two fixed that and then
bled about nine dollars an hour. Reading 343 cycles of its log
found the culprit in a single branch: against a short position, any
positive gap bought back the entire short, even when the target was
still short and only a trim was intended. That fired 162 times in
28.6 hours, manufacturing roughly 770k of close-and-reopen
turnover, and the bleed measured three and a half basis points of
that turnover. Transaction cost on self-inflicted churn, not a bad
market call.

Version three changes three things and nothing else:

- a short closes in full only when its target is flat or long; a
  same-sign trim buys back just the gap, mirroring long trims;
- the weak-signal seed takes the sign of the weak score, so a soft
  negative tape stops forcing a cover plus a long seed;
- the rebalance deadband falls from forty dollars to ten, because
  replaying the logged scores shows cost follows turnover path
  length, not order count: more, smaller genuine rebalances cost
  about the same and keep the tagged-order rate healthy.

The replay first reproduced the defective bot (926 orders, 756k
turnover, $265 cost against the actual 936, 770k, $268) and then
priced this version near thirty-five orders an hour, $6,864 an hour
of turnover and about $2.40 an hour of cost, roughly a quarter of
the bleed.

## Running it

A scheduler calls `bot.py` every five minutes with `BOT_ONCE=1`.
State on disk carries the tape, the monotonic tag counter
(`mf1.<commit8>.<n>`), cooldowns and day bookkeeping across
restarts and resubmits. Transport is curl; a POST whose response is
lost is verified by client order id, never blindly resent.
Credentials come from the environment only, and no external data
service is consulted.

`main.py` is the offline sandbox courier that copies the signed
`PREDICTED.json` receipt into the output directory unchanged.
`bind.py` created that receipt; the agent, Selaras Perps Momentum,
is the same across all three versions.
