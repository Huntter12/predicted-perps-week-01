"""Selaras Perps Momentum — third iteration.

Campaign shape
--------------
predicted-perps-week-01 scores a seven-day paper race by annualized
MPPM at gamma 10 across UTC calendar-day splits, and only an entry
above the zero-excess-return cash floor can be paid. Gamma 10 makes
variance far more expensive than return is rewarding, so the design
goal is a long sequence of small, diversified, repeatable exposures
with hard brakes, never a heroic directional bet.

What the first two iterations taught, measured from the live log
----------------------------------------------------------------
v1 seeded a $150 long per symbol to bootstrap a mark tape (the venue
publishes no quotes) but its $150 rebalance deadband was wider than
the distance back to target, so it sat inert and its tagged-order
share could never reach the required 80 percent.

v2 narrowed the deadband to $40 and lowered the signal gate to 0.22.
Orders flowed — and equity bled about $9.4 per hour. Forensics over
343 cycles and 938 accepted orders found the cause in one branch:
on any positive gap with a short position, v2 bought back the
ENTIRE short, including same-sign trims where the target was still
short (position -$2,000, target -$1,800, gap +$200 -> cover $2,000,
then re-sell $1,800 next cycle). 162 of 173 big-to-zero transitions
were that defect. Turnover reached ~$770k in 28.6 hours and the
bleed was 3.5bp of turnover: transaction cost on defect churn, not
a wrong directional call (correlation of net exposure with equity
change was weakly positive).

v3 therefore changes exactly three measured things:

1. Short-trim fix. A short is covered in full only when the target
   is flat or long; a same-sign trim buys back only the gap
   notional, mirroring how the long side already trimmed.
2. Signed seed. The weak-signal tape seed follows the sign of the
   weak score (copysign(150, score)) instead of always seeding
   +$150 long, which used to force a full cover plus a long seed
   whenever a weak-negative tape followed a short.
3. Deadband $40 -> $10. Replay of the logged score series shows
   cost is turnover path length, not order count: a smaller
   deadband produces more, smaller genuine rebalances at roughly
   the same turnover. Candidate replay: 35.3 orders/hour,
   $6,864/hour turnover, about $2.40/hour cost at 3.5bp, a 74
   percent cut, while keeping the tagged-order rate the 80 percent
   gate needs after a resubmit.

Everything protective is unchanged: 4 percent of equity per symbol,
15 percent gross, 20 percent per order, signal gate 0.22, a 2.5
percent adverse-move stop with a two-hour symbol cooldown, a UTC-day
halt at -0.30 percent that flattens the book, and target halving
after a +0.35 percent day.

Operating model
---------------
A scheduler runs this program once per five-minute cycle with
BOT_ONCE set. Persistent JSON state carries the sampled mark tape,
the monotonic order-tag counter, cooldowns and day bookkeeping, so
a resubmit or restart resumes the tape instead of resetting it —
resetting would collapse the order rate for hours. Every order is
tagged mf1.<commit8>.<counter>. Credentials arrive only through
environment variables; nothing secret lives in the repository, and
no external data API is called: prices come from the venue's own
position marks.
"""

from __future__ import annotations

import json
import math
import os
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

API_ROOT = os.environ.get("PREDICTED_API_URL",
                          "https://api.predicted.gg").rstrip("/")
BROWSER_UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

UNIVERSE = ("BTC-PERP.HYPERLIQUID", "ETH-PERP.HYPERLIQUID",
            "SOL-PERP.HYPERLIQUID", "HYPE-PERP.HYPERLIQUID",
            "XRP-PERP.HYPERLIQUID")
# Venue quantity increments, and fallback seed quantities for the
# rare refusal of a notional order before any mark is known.
QTY_STEP = {"BTC-PERP.HYPERLIQUID": 0.00001,
            "ETH-PERP.HYPERLIQUID": 0.0001,
            "SOL-PERP.HYPERLIQUID": 0.01,
            "HYPE-PERP.HYPERLIQUID": 0.01,
            "XRP-PERP.HYPERLIQUID": 1.0}
SEED_QTY = {"BTC-PERP.HYPERLIQUID": 0.0015,
            "ETH-PERP.HYPERLIQUID": 0.04,
            "SOL-PERP.HYPERLIQUID": 1.0,
            "HYPE-PERP.HYPERLIQUID": 5.0,
            "XRP-PERP.HYPERLIQUID": 75.0}

SEED_USD = 150.0
SYMBOL_CAP_FRAC = 0.04
GROSS_CAP_FRAC = 0.15
ORDER_CAP_FRAC = 0.20
# v3: cost is turnover path length, not order count. A $10 deadband
# yields more, smaller genuine rebalances at ~unchanged turnover
# (replay: 35.3 orders/h, $2.40/h) and keeps the tag rate healthy.
REBALANCE_MIN_USD = 10.0
STOP_MOVE = 0.025
COOLDOWN_SECONDS = 7200
DAY_HALT_RETURN = -0.0030
DAY_LOCK_RETURN = 0.0035
SIGNAL_MIN = 0.22
TAPE_CAP = 800
MIN_TAPE = 24


def note(message: str) -> None:
    """Print one timestamped line and mirror it to the log file."""
    rendered = f"{datetime.now(timezone.utc).isoformat()} {message}"
    print(rendered, flush=True)
    destination = os.environ.get("BOT_LOG_PATH", "")
    if destination:
        with open(destination, "a", encoding="utf-8") as stream:
            stream.write(rendered + "\n")


def as_number(value, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


class Venue:
    """Minimal predicted.gg client built on curl.

    The Python HTTP stack intermittently drops connections to this
    API from the operator machine, while curl has proven stable.
    The delicate case is a POST whose response never arrives: the
    order may already exist, so the client looks it up by
    client_order_id in the order book before deciding anything.
    Blind resubmission of a possibly-booked order is never done.
    """

    def __init__(self, credential: str) -> None:
        self._credential = credential

    def call(self, method: str, route: str, body: dict | None = None):
        for attempt in range(3):
            command = ["curl", "-sS", "-m", "30", "-X", method,
                       "-H", f"Authorization: Bearer {self._credential}",
                       "-H", f"User-Agent: {BROWSER_UA}",
                       "-H", "Content-Type: application/json",
                       "-w", "\n%{http_code}"]
            if body is not None:
                command += ["--data-binary", json.dumps(body)]
            command.append(f"{API_ROOT}{route}")
            completed = None
            try:
                completed = subprocess.run(command, capture_output=True,
                                           text=True, timeout=40)
            except (subprocess.TimeoutExpired, OSError) as problem:
                note(f"transport error {method} {route}: {problem!r}")
            if completed is not None and completed.returncode == 0 \
                    and completed.stdout.strip():
                text, _, status = completed.stdout.rpartition("\n")
                try:
                    return int(status), json.loads(text or "{}")
                except (ValueError, json.JSONDecodeError):
                    return 0, {"raw": text[:300]}
            if method == "POST" and body and body.get("client_order_id"):
                verdict = self._already_booked(body["client_order_id"])
                if verdict is True:
                    note(f"POST {route} response lost but order "
                         f"{body['client_order_id']} is on the book")
                    return 200, {"verified_existing": True}
                if verdict is None:
                    return 0, {"raw": "transport failure, existence unknown"}
            time.sleep(2 * (attempt + 1))
        return 0, {"raw": "transport failure after retries"}

    def _already_booked(self, client_order_id: str):
        status, payload = self.call("GET", "/v1/orders?limit=50")
        if status != 200:
            return None
        rows = payload.get("items") or payload.get("orders") or []
        return any(row.get("client_order_id") == client_order_id
                   for row in rows)


def ema(values: list[float], span: int) -> float:
    """Exponential moving average with the classic 2/(span+1) weight."""
    if not values:
        return 0.0
    weight = 2.0 / (span + 1.0)
    result = values[0]
    for value in values[1:]:
        result = weight * value + (1.0 - weight) * result
    return result


def tape_volatility(values: list[float]) -> float:
    """Per-sample log-return dispersion over the recent tape."""
    window = values[-97:]
    if len(window) < 8:
        return 0.002
    moves = [math.log(window[i] / window[i - 1])
             for i in range(1, len(window))
             if window[i] > 0 and window[i - 1] > 0]
    if len(moves) < 7:
        return 0.002
    centre = sum(moves) / len(moves)
    return max(math.sqrt(sum((m - centre) ** 2 for m in moves) / len(moves)),
               1e-5)


def trend_score(values: list[float]) -> float:
    """EMA-spread plus four-hour return, each volatility-normalized.

    Five-minute samples make EMA(12) roughly one hour and EMA(48)
    roughly four. Normalizing by realized volatility over matching
    horizons keeps a quiet drift from masquerading as a strong
    trend, and tanh bounds the result to [-1, 1] for sizing.
    """
    if len(values) < MIN_TAPE:
        return 0.0
    vol = tape_volatility(values)
    spread_term = ((ema(values, 12) - ema(values, 48)) / ema(values, 48)
                   / (vol * math.sqrt(12)))
    anchor = values[-49] if len(values) >= 49 else values[0]
    return_term = math.log(values[-1] / anchor) / (vol * math.sqrt(48))
    return math.tanh((0.6 * spread_term + 0.4 * return_term) / 2.0)


@dataclass
class Intent:
    """One planned order, before tagging and transmission."""
    symbol: str
    side: str
    notional: float | None = None
    qty: float | None = None
    mark: float = 0.0


class Trader:
    def __init__(self) -> None:
        self.venue = Venue(os.environ["CT_API_KEY"])
        self.commit8 = os.environ["RACE_COMMIT8"]
        self.state_file = Path(os.environ.get("BOT_STATE_PATH",
                                              "bot-state.json"))
        self.state = self._load()

    # -- persistence -------------------------------------------------
    def _load(self) -> dict:
        if self.state_file.is_file():
            try:
                return json.loads(self.state_file.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                note("state file unreadable, starting fresh")
        return {"counter": 0, "history": {}, "cooldown_until": {},
                "day": "", "day_start_equity": 0.0, "halted_day": "",
                "orders_sent": 0, "orders_ok": 0}

    def _store(self) -> None:
        temporary = self.state_file.with_suffix(".tmp")
        temporary.write_text(json.dumps(self.state), encoding="utf-8")
        temporary.replace(self.state_file)

    def _mint_tag(self) -> str:
        self.state["counter"] += 1
        return f"mf1.{self.commit8}.{self.state['counter']}"

    # -- order transmission ------------------------------------------
    def transmit(self, intent: Intent) -> bool:
        """Send one intent as a tagged market order.

        Fallbacks engage only after an explicit refusal: a rejected
        notional order retries as a quantity order, and a rejected
        good-till-cancelled order retries once as a day order under
        a fresh tag. Ambiguous transport outcomes are resolved
        inside the venue client, never by resending here.
        """
        payload = {"client_order_id": self._mint_tag(),
                   "symbol": intent.symbol, "asset_class": "crypto",
                   "side": intent.side, "type": "market",
                   "time_in_force": "gtc"}
        if intent.qty is not None:
            step = QTY_STEP[intent.symbol]
            quantity = math.floor(intent.qty / step) * step
            if quantity <= 0:
                return False
            payload["qty"] = f"{quantity:.8f}".rstrip("0").rstrip(".")
        else:
            payload["notional"] = f"{intent.notional:.2f}"
        self.state["orders_sent"] += 1
        status, response = self.venue.call("POST", "/v1/orders", payload)
        if 200 <= status < 300:
            self.state["orders_ok"] += 1
            note(f"order ok {payload['client_order_id']} {intent.side} "
                 f"{intent.symbol} "
                 f"{payload.get('qty', payload.get('notional'))} -> "
                 f"{json.dumps(response)[:400]}")
            return True
        note(f"order refused {payload['client_order_id']} {intent.side} "
             f"{intent.symbol} http={status} {json.dumps(response)[:300]}")
        if "notional" in payload:
            fallback_qty = (intent.notional / intent.mark
                            if intent.mark > 0 else SEED_QTY[intent.symbol])
            return self.transmit(Intent(intent.symbol, intent.side,
                                        qty=fallback_qty, mark=intent.mark))
        if payload["time_in_force"] == "gtc":
            payload["time_in_force"] = "day"
            payload["client_order_id"] = self._mint_tag()
            self.state["orders_sent"] += 1
            status, response = self.venue.call("POST", "/v1/orders", payload)
            if 200 <= status < 300:
                self.state["orders_ok"] += 1
                note(f"order ok(day) {payload['client_order_id']} "
                     f"{intent.side} {intent.symbol}")
                return True
            note(f"order refused(day) {intent.side} {intent.symbol} "
                 f"http={status} {json.dumps(response)[:300]}")
        return False

    # -- target construction -----------------------------------------
    def _targets(self, equity: float, lock_scale: float,
                 open_symbols: set) -> tuple[dict, dict]:
        scores, targets = {}, {}
        for symbol in UNIVERSE:
            tape = self.state["history"].get(symbol, [])
            score = trend_score(tape)
            scores[symbol] = score
            if abs(score) < SIGNAL_MIN:
                # No conviction: hold only the tape seed, signed by
                # the weak score. v2 always seeded +$150 long, so a
                # weak-negative tape forced a full short cover plus
                # a long seed (and the reverse on re-entry).
                targets[symbol] = math.copysign(SEED_USD, score or 1.0)
            else:
                # Calm tape may use the full cap; violent tape is
                # scaled down in inverse proportion to volatility.
                calm_factor = min(1.0, 0.0025 / tape_volatility(tape))
                fraction = (SYMBOL_CAP_FRAC * abs(score)
                            * calm_factor * lock_scale)
                targets[symbol] = math.copysign(
                    max(fraction * equity, SEED_USD), score)
            if time.time() < self.state["cooldown_until"].get(symbol, 0):
                targets[symbol] = SEED_USD if symbol in open_symbols else 0.0
        gross = sum(abs(v) for v in targets.values())
        ceiling = GROSS_CAP_FRAC * equity
        if gross > ceiling:
            factor = ceiling / gross
            targets = {name: value * factor
                       for name, value in targets.items()}
        return scores, targets


    # -- one scheduler cycle -----------------------------------------
    def cycle(self) -> None:
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        status, account = self.venue.call("GET", "/v1/account")
        if status != 200:
            note(f"account fetch failed http={status} "
                 f"{json.dumps(account)[:200]}")
            return
        equity = as_number(account.get("equity"))
        status, book = self.venue.call("GET", "/v1/positions")
        if status != 200:
            note(f"positions fetch failed http={status}")
            return
        positions = {row["symbol"]: row for row in book.get("items", [])
                     if row.get("symbol") in UNIVERSE}

        marks: dict[str, float] = {}
        for symbol, row in positions.items():
            mark = as_number(row.get("mark_price") or row.get("markPrice")
                             or row.get("price"))
            if mark > 0:
                marks[symbol] = mark
                tape = self.state["history"].setdefault(symbol, [])
                tape.append(mark)
                del tape[:-TAPE_CAP]

        if self.state["day"] != today:
            self.state["day"] = today
            self.state["day_start_equity"] = equity
            note(f"new UTC day {today} start_equity={equity:.2f}")
        day_open = self.state["day_start_equity"] or equity
        day_return = (equity - day_open) / day_open if day_open else 0.0

        def exposure(symbol: str) -> float:
            row = positions.get(symbol)
            if not row:
                return 0.0
            reported = as_number(row.get("market_value")
                                 or row.get("marketValue"))
            if reported:
                return reported
            return as_number(row.get("qty")) * marks.get(symbol, 0.0)

        # Daily loss halt: flatten, then stay flat until the next UTC
        # day. Protecting the split matters more than recovering it.
        if day_return <= DAY_HALT_RETURN \
                and self.state["halted_day"] != today:
            note(f"DAY HALT day_ret={day_return:.4%} flattening all")
            for symbol in UNIVERSE:
                quantity = as_number(positions.get(symbol, {}).get("qty"))
                if quantity:
                    self.transmit(Intent(
                        symbol, "sell" if quantity > 0 else "buy",
                        qty=abs(quantity), mark=marks.get(symbol, 0.0)))
            self.state["halted_day"] = today
            self._store()
            return
        if self.state["halted_day"] == today:
            note(f"halted for {today} equity={equity:.2f} "
                 f"day_ret={day_return:.4%}")
            self._store()
            return

        lock_scale = 0.5 if day_return >= DAY_LOCK_RETURN else 1.0
        scores, targets = self._targets(equity, lock_scale, set(positions))

        for symbol in UNIVERSE:
            row = positions.get(symbol, {})
            quantity = as_number(row.get("qty"))
            current = exposure(symbol)
            mark = marks.get(symbol, 0.0)
            entry = as_number(row.get("avg_cost")
                              or row.get("avg_entry_price")
                              or row.get("average_price")
                              or row.get("entry_price"))
            # The protective stop is evaluated before rebalancing so
            # a losing position is never averaged into.
            if quantity and entry > 0 and mark > 0:
                adverse = ((entry - mark) / entry if quantity > 0
                           else (mark - entry) / entry)
                if adverse >= STOP_MOVE:
                    note(f"STOP {symbol} qty={quantity} entry={entry} "
                         f"mark={mark} adverse={adverse:.2%}")
                    closed = self.transmit(Intent(
                        symbol, "sell" if quantity > 0 else "buy",
                        qty=abs(quantity), mark=mark))
                    if closed:
                        self.state["cooldown_until"][symbol] = (
                            time.time() + COOLDOWN_SECONDS)
                    continue
            gap = targets[symbol] - current
            if quantity and abs(gap) < REBALANCE_MIN_USD:
                continue
            if not quantity and abs(targets[symbol]) < 1:
                continue
            # Cap each individual order; subsequent cycles continue
            # the adjustment if the target still demands it.
            gap = max(-ORDER_CAP_FRAC * equity,
                      min(ORDER_CAP_FRAC * equity, gap))
            if gap > 0:
                if current < 0 and targets[symbol] >= 0:
                    # Genuine flip to seed/long: cover the short
                    # exactly; next cycle opens the long at a
                    # fresh mark.
                    self.transmit(Intent(symbol, "buy",
                                         qty=abs(quantity), mark=mark))
                else:
                    # v3 ROOT-CAUSE FIX: v2 covered the ENTIRE short
                    # on any positive gap, including a same-sign
                    # trim (target still short). 162 such full
                    # covers in 28.6h forced ~$770k of close+reopen
                    # turnover and ~$9.4/h bleed. A trim buys back
                    # only the gap, mirroring the long-trim branch.
                    self.transmit(Intent(symbol, "buy",
                                         notional=gap, mark=mark))
            elif gap < 0:
                if current > 0 and targets[symbol] >= 0:
                    trim = min(abs(gap), current)
                    if mark > 0:
                        self.transmit(Intent(symbol, "sell",
                                             qty=trim / mark, mark=mark))
                elif current > 0:
                    # Direction flip: close the long now and let the
                    # next cycle open the short at a fresh mark.
                    self.transmit(Intent(symbol, "sell",
                                         qty=abs(quantity), mark=mark))
                else:
                    self.transmit(Intent(symbol, "sell",
                                         notional=abs(gap), mark=mark))

        # Scores are recorded every cycle: the score series is the
        # evidence base that exposed the v2 defect and will judge v3.
        note(f"cycle equity={equity:.2f} day_ret={day_return:.4%} "
             f"scores={ {s: round(scores[s], 3) for s in UNIVERSE} } "
             f"positions={ {s: round(exposure(s), 2) for s in UNIVERSE} } "
             f"targets={ {s: round(targets[s], 2) for s in UNIVERSE} } "
             f"tape={ {s: len(self.state['history'].get(s, [])) for s in UNIVERSE} } "
             f"orders_ok={self.state['orders_ok']}/{self.state['orders_sent']}")
        note(f"tag_note commit8={self.commit8} "
             f"counter={self.state.get('counter', 0)} "
             f"sent={self.state.get('orders_sent', 0)} "
             f"accepted_seen={self.state.get('orders_ok', 0)} "
             f"gate=tagged/accepted>=0.80_at_deadline")
        self._store()


def main() -> int:
    trader = Trader()
    if os.environ.get("BOT_ONCE") == "1":
        trader.cycle()
        return 0
    while True:
        try:
            trader.cycle()
        except Exception as problem:  # keep standalone mode alive
            note(f"cycle error: {problem!r}")
        time.sleep(300)


if __name__ == "__main__":
    sys.exit(main())
