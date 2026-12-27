# Selaras Perps Momentum

[![make.fun](https://make.fun/badge/predicted-perps-week-01.svg)](https://make.fun/bounty/predicted-perps-week-01)
[![rank](https://make.fun/badge/predicted-perps-week-01/Huntter12/predicted-perps-week-01/rank.svg)](https://make.fun/bounty/predicted-perps-week-01)
[![reward](https://make.fun/badge/predicted-perps-week-01/Huntter12/predicted-perps-week-01/reward.svg)](https://make.fun/bounty/predicted-perps-week-01)

Live entry for the make.fun campaign **predicted-perps-week-01**
(26 Dec 2026 – 2 Jan 2027 UTC), trading crypto perpetuals on
[predicted.gg](https://predicted.gg) paper markets. Ranking uses
annualized **MPPM(gamma = 10)** across UTC daily splits; only entries
above the cash par floor can take a paid place.

## Design intent

Gamma-10 scoring punishes variance roughly five times harder than it
rewards return, and a liquidation collapses the score to the floor.
The winning shape is therefore boring on purpose: small diversified
trend exposure, strict caps, early exits, and long stretches of
near-cash when no symbol offers a real trend.

- Five liquid USD perpetuals: BTC, ETH, SOL, HYPE, XRP. Both
  directions are allowed; weak signal means seed-only exposure.
- The venue publishes no quotes, so each open position's mark price
  is sampled every five minutes into a private tape. A $150 seed
  long per symbol bootstraps that tape and counts as a genuine race
  fill.
- The trend score blends an EMA(1h)/EMA(4h) spread with the four-hour
  return, each leg normalized by realized volatility, and is logged
  every cycle so iteration decisions rest on evidence.
- Position targets scale with score strength and inverse volatility,
  capped at 4% of equity per symbol, 15% gross, and 20% for any
  single order. Sizing never references past losses.
- A 2.5% adverse move flattens a position and cools the symbol down
  for two hours. A -0.30% UTC day flattens everything until tomorrow;
  a +0.35% day halves targets to protect the split.

## What changed in v2, and the measurements behind it

The first version seeded correctly but then went inert. Stacked seed
fills left four positions at $268–$297 against a $150 target, while
the rebalance deadband was also $150 — wider than the whole gap — and
the 0.35 signal gate sat above every score the quiet tape produced
(-0.23 to -0.04). Zero orders followed for hours: no return above
par, and no path to the hard gate requiring 80% of accepted orders
to carry the submitted commit's tag.

v2 moves exactly two parameters and preserves every guardrail:

- Deadband $150 → **$40**, about the target shift from a 0.01 score
  move at the symbol cap, so ordinary drift trades again.
- Signal gate 0.35 → **0.22**, reachable in normal drift (HYPE
  measured -0.229 on the live tape) yet clear of noise.

Simulated against the live state, the first v2 cycle trims BTC, ETH,
SOL, and XRP back toward seed and closes the HYPE long ahead of a
volatility-scaled short — tagged orders from the first cycle, inside
the same risk envelope that kept v1 safe.

Tag arithmetic after a resubmission is unforgiving: the 16 orders
already accepted under earlier commits become foreign, so at least
64 orders must carry the v2 tag (64/80 = 0.800; 63/79 fails). Six
arrive in the simulated opening cycles, leaving 58 across roughly
1,870 remaining cycles — about one per 29 cycles, a cadence the $40
deadband across five independently drifting symbols is built to
sustain without wash churn. The bot logs tag health each cycle and
never trades merely to dilute the denominator; fees would bleed the
same splits being scored.

## Repository guide

- `bot.py` — the live strategy. One invocation performs one cycle
  (`BOT_ONCE=1`) under a five-minute scheduler; JSON state persists
  the tape, tag counter, cooldowns, and day bookkeeping.
- `main.py` — grader entrypoint copying `PREDICTED.json` into
  `/output` byte-identically, offline and without secrets.
- `bind.py` — helper that created the bind-by-receipt file.
- `PREDICTED.json` — agent handle, resting bind order, and signed
  receipt tying this entry to its predicted.gg agent.

## Running it

```bash
# one live paper-trading cycle
CT_API_KEY=... RACE_COMMIT8=<commit8> BOT_ONCE=1 \
BOT_STATE_PATH=./bot-state.json BOT_LOG_PATH=./bot.log python3 bot.py

# syntax and entrypoint sanity
python3 -m py_compile bot.py main.py
```

Orders carry `client_order_id` in the form `mf1.<commit8>.<n>` with a
persisted monotonic counter. Transport uses curl, and a POST whose
response is lost is verified against the order book by tag before
any further action — never blindly resent. Credentials come from the
environment only. Python 3.13, standard library only, MIT license.
