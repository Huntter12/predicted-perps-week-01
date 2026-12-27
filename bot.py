"""Selaras Perps Momentum v2 — predicted-perps-week-01 live bot.

The race pays by annualized MPPM(gamma=10) over UTC daily splits and
only above the cash par floor, so the strategy hunts many small steady
days: five liquid USD perps, volatility-scaled trend sizing, hard caps
on every exposure, and exits that make liquidation unreachable.

What v2 changes, and why (measured on the live v1 tape, 27 Dec 2026):
v1 seeded $150 per symbol but triple seed fills left four positions at
$268-$297, while its $150 rebalance deadband was wider than the whole
$118-$147 gap back to target — so in quiet tape no order could ever
fire, and its 0.35 signal threshold kept every target pinned at seed.
A bot that never orders also fails the >=80% tagged-order gate. v2
narrows the deadband to $40 (a 0.01 drift in score at the 4% symbol cap
is worth ~$40 of target, so genuine signal movement now trades) and
lowers the signal threshold to 0.22, where the vol-normalized score is
still well clear of noise. Every risk cap is unchanged: 4% per symbol,
15% gross, 20% single order, 2.5% position stop with 2h cooldown,
-0.30% UTC-day halt that flattens, +0.35% day gain that halves targets.

predicted.gg serves no quotes, so the bot samples mark prices from its
own open positions each 5-minute cycle; the $150 seed longs bootstrap
that tape. One invocation is one cycle (BOT_ONCE=1) driven by a cron
stepper; state (tape, order counter, day bookkeeping) persists in a
JSON file so cycles are idempotent across restarts. Every race order
is tagged mf1.<commit8>.<n> with a monotonic persisted counter.
Secrets arrive via environment only (CT_API_KEY, RACE_COMMIT8).
"""

from __future__ import annotations

import json
import math
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

BASE_URL = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")
BROWSER_UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

UNIVERSE = ("BTC-PERP.HYPERLIQUID", "ETH-PERP.HYPERLIQUID",
            "SOL-PERP.HYPERLIQUID", "HYPE-PERP.HYPERLIQUID",
            "XRP-PERP.HYPERLIQUID")
# Exchange quantity steps, and seed quantities used only when a notional
# order is refused before any mark price is known for the symbol.
QTY_STEP = {"BTC-PERP.HYPERLIQUID": 0.00001, "ETH-PERP.HYPERLIQUID": 0.0001,
            "SOL-PERP.HYPERLIQUID": 0.01, "HYPE-PERP.HYPERLIQUID": 0.01,
            "XRP-PERP.HYPERLIQUID": 1.0}
SEED_QTY = {"BTC-PERP.HYPERLIQUID": 0.0015, "ETH-PERP.HYPERLIQUID": 0.04,
            "SOL-PERP.HYPERLIQUID": 1.0, "HYPE-PERP.HYPERLIQUID": 5.0,
            "XRP-PERP.HYPERLIQUID": 75.0}

SEED_USD = 150.0             # tape-bootstrap long per symbol
SYMBOL_CAP_FRAC = 0.04       # per-symbol target cap / equity
GROSS_CAP_FRAC = 0.15        # total gross exposure cap / equity
ORDER_CAP_FRAC = 0.20        # single-order cap (platform allows 0.25)
REBALANCE_MIN_USD = 40.0     # v2: was 150, wider than the seed gap
STOP_MOVE = 0.025            # adverse mark move that flattens a position
COOLDOWN_SECONDS = 7200      # symbol rests this long after a stop
DAY_HALT_RETURN = -0.0030    # UTC-day loss that flattens everything
DAY_LOCK_RETURN = 0.0035     # UTC-day gain that halves every target
SIGNAL_MIN = 0.22            # v2: was 0.35, unreachable in quiet tape
TAPE_CAP = 800               # marks kept per symbol (~2.8 days at 5 min)
MIN_TAPE = 24                # ~2h of marks before the signal is trusted


def emit(message: str) -> None:
    stamp = datetime.now(timezone.utc).isoformat()
    line = f"{stamp} {message}"
    print(line, flush=True)
    log_path = os.environ.get("BOT_LOG_PATH", "")
    if log_path:
        with open(log_path, "a", encoding="utf-8") as handle:
            handle.write(line + "\n")


def as_float(value, fallback: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return fallback


class PredictedClient:
    """predicted.gg HTTP over curl.

    urllib intermittently drops connections to this API from the
    entrant's machine; curl is proven reliable there. A POST whose
    response is lost is ambiguous — the order may already be booked —
    so it is verified against GET /v1/orders by client_order_id before
    any retry, and never blindly resubmitted.
    """

    def __init__(self, api_key: str) -> None:
        self._key = api_key

    def request(self, method: str, path: str, payload: dict | None = None):
        for attempt in range(3):
            argv = ["curl", "-sS", "-m", "30", "-X", method,
                    "-H", f"Authorization: Bearer {self._key}",
                    "-H", f"User-Agent: {BROWSER_UA}",
                    "-H", "Content-Type: application/json",
                    "-w", "\n%{http_code}"]
            if payload is not None:
                argv += ["--data-binary", json.dumps(payload)]
            argv.append(f"{BASE_URL}{path}")
            proc = None
            try:
                proc = subprocess.run(argv, capture_output=True, text=True,
                                      timeout=40)
            except (subprocess.TimeoutExpired, OSError) as exc:
                emit(f"transport error {method} {path}: {exc!r}")
            if proc is not None and proc.returncode == 0 and proc.stdout.strip():
                body, _, code = proc.stdout.rpartition("\n")
                try:
                    return int(code), json.loads(body or "{}")
                except (ValueError, json.JSONDecodeError):
                    return 0, {"raw": body[:300]}
            if method == "POST" and payload and payload.get("client_order_id"):
                booked = self._is_booked(payload["client_order_id"])
                if booked is True:
                    emit(f"POST {path} response lost but order "
                         f"{payload['client_order_id']} is on the book")
                    return 200, {"verified_existing": True}
                if booked is None:
                    return 0, {"raw": "transport failure, existence unknown"}
            time.sleep(2 * (attempt + 1))
        return 0, {"raw": "transport failure after retries"}

    def _is_booked(self, client_order_id: str):
        status, body = self.request("GET", "/v1/orders?limit=50")
        if status != 200:
            return None
        rows = body.get("items") or body.get("orders") or []
        return any(row.get("client_order_id") == client_order_id for row in rows)


def exponential_average(values: list[float], span: int) -> float:
    if not values:
        return 0.0
    weight = 2.0 / (span + 1.0)
    average = values[0]
    for value in values[1:]:
        average = weight * value + (1.0 - weight) * average
    return average


def tape_volatility(values: list[float]) -> float:
    """Std-dev of per-sample log returns over the recent tape."""
    window = values[-97:]
    if len(window) < 8:
        return 0.002
    returns = [math.log(window[i] / window[i - 1])
               for i in range(1, len(window))
               if window[i] > 0 and window[i - 1] > 0]
    if len(returns) < 7:
        return 0.002
    mean = sum(returns) / len(returns)
    variance = sum((r - mean) ** 2 for r in returns) / len(returns)
    return max(math.sqrt(variance), 1e-5)


def trend_score(values: list[float]) -> float:
    """Score in [-1, 1]: EMA(1h) vs EMA(4h) spread + 4h return.

    Both legs are volatility-normalized (z-scores over their horizons)
    so a quiet drift and a violent one are not read as the same signal.
    """
    if len(values) < MIN_TAPE:
        return 0.0
    vol = tape_volatility(values)
    fast = exponential_average(values, 12)
    slow = exponential_average(values, 48)
    spread_z = (fast - slow) / slow / (vol * math.sqrt(12))
    anchor = values[-49] if len(values) >= 49 else values[0]
    return_z = math.log(values[-1] / anchor) / (vol * math.sqrt(48))
    return math.tanh((0.6 * spread_z + 0.4 * return_z) / 2.0)


class PerpsBot:
    def __init__(self) -> None:
        self.client = PredictedClient(os.environ["CT_API_KEY"])
        self.commit8 = os.environ["RACE_COMMIT8"]
        self.state_path = Path(os.environ.get("BOT_STATE_PATH", "bot-state.json"))
        self.state = self._restore()

    def _restore(self) -> dict:
        if self.state_path.is_file():
            try:
                return json.loads(self.state_path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                emit("state file unreadable, starting fresh")
        return {"counter": 0, "history": {}, "cooldown_until": {},
                "day": "", "day_start_equity": 0.0, "halted_day": "",
                "orders_sent": 0, "orders_ok": 0}

    def _persist(self) -> None:
        scratch = self.state_path.with_suffix(".tmp")
        scratch.write_text(json.dumps(self.state), encoding="utf-8")
        scratch.replace(self.state_path)

    def _tag(self) -> str:
        self.state["counter"] += 1
        return f"mf1.{self.commit8}.{self.state['counter']}"

    def send_order(self, symbol: str, side: str,
                   notional: float | None = None,
                   qty: float | None = None, mark: float = 0.0) -> bool:
        """Place one tagged market order; True when the venue accepts."""
        payload = {"client_order_id": self._tag(), "symbol": symbol,
                   "asset_class": "crypto", "side": side, "type": "market",
                   "time_in_force": "gtc"}
        if qty is not None:
            step = QTY_STEP[symbol]
            qty = math.floor(qty / step) * step
            if qty <= 0:
                return False
            payload["qty"] = f"{qty:.8f}".rstrip("0").rstrip(".")
        else:
            payload["notional"] = f"{notional:.2f}"
        self.state["orders_sent"] += 1
        status, body = self.client.request("POST", "/v1/orders", payload)
        if 200 <= status < 300:
            self.state["orders_ok"] += 1
            emit(f"order ok {payload['client_order_id']} {side} {symbol} "
                 f"{payload.get('qty', payload.get('notional'))} -> "
                 f"{json.dumps(body)[:220]}")
            return True
        emit(f"order refused {payload['client_order_id']} {side} {symbol} "
             f"http={status} {json.dumps(body)[:220]}")
        # Fallbacks only on an explicit refusal, never a blind resubmit:
        # notional unsupported -> quantity from mark/seed table;
        # gtc rejected -> one retry as a day order under a fresh tag.
        if "notional" in payload:
            fallback = (notional / mark) if mark > 0 else SEED_QTY[symbol]
            return self.send_order(symbol, side, qty=fallback, mark=mark)
        if payload["time_in_force"] == "gtc":
            payload["time_in_force"] = "day"
            payload["client_order_id"] = self._tag()
            self.state["orders_sent"] += 1
            status, body = self.client.request("POST", "/v1/orders", payload)
            if 200 <= status < 300:
                self.state["orders_ok"] += 1
                emit(f"order ok(day) {payload['client_order_id']} {side} {symbol}")
                return True
            emit(f"order refused(day) {side} {symbol} http={status} "
                 f"{json.dumps(body)[:220]}")
        return False

    def cycle(self) -> None:
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        status, account = self.client.request("GET", "/v1/account")
        if status != 200:
            emit(f"account fetch failed http={status} {json.dumps(account)[:200]}")
            return
        equity = as_float(account.get("equity"))
        status, pos_body = self.client.request("GET", "/v1/positions")
        if status != 200:
            emit(f"positions fetch failed http={status}")
            return
        positions = {pos["symbol"]: pos for pos in pos_body.get("items", [])
                     if pos.get("symbol") in UNIVERSE}

        # Sample each open position's mark into its price tape.
        marks: dict[str, float] = {}
        for symbol, pos in positions.items():
            mark = as_float(pos.get("mark_price") or pos.get("markPrice")
                            or pos.get("price"))
            if mark > 0:
                marks[symbol] = mark
                tape = self.state["history"].setdefault(symbol, [])
                tape.append(mark)
                del tape[:-TAPE_CAP]

        if self.state["day"] != today:
            self.state["day"] = today
            self.state["day_start_equity"] = equity
            emit(f"new UTC day {today} start_equity={equity:.2f}")
        day_start = self.state["day_start_equity"] or equity
        day_return = (equity - day_start) / day_start if day_start else 0.0

        def held_usd(symbol: str) -> float:
            pos = positions.get(symbol)
            if not pos:
                return 0.0
            value = as_float(pos.get("market_value") or pos.get("marketValue"))
            return value if value else as_float(pos.get("qty")) * marks.get(symbol, 0.0)

        # Day-loss halt: flatten everything, sit out until tomorrow (UTC).
        if day_return <= DAY_HALT_RETURN and self.state["halted_day"] != today:
            emit(f"DAY HALT day_ret={day_return:.4%} flattening all")
            for symbol in UNIVERSE:
                qty = as_float(positions.get(symbol, {}).get("qty"))
                if qty:
                    self.send_order(symbol, "sell" if qty > 0 else "buy",
                                    qty=abs(qty), mark=marks.get(symbol, 0.0))
            self.state["halted_day"] = today
            self._persist()
            return
        if self.state["halted_day"] == today:
            emit(f"halted for {today} equity={equity:.2f} day_ret={day_return:.4%}")
            self._persist()
            return

        lock_scale = 0.5 if day_return >= DAY_LOCK_RETURN else 1.0
        scores: dict[str, float] = {}
        targets: dict[str, float] = {}
        for symbol in UNIVERSE:
            tape = self.state["history"].get(symbol, [])
            score = trend_score(tape)
            scores[symbol] = score
            if abs(score) < SIGNAL_MIN:
                # Weak signal: cash is a position; keep only the seed.
                targets[symbol] = SEED_USD
            else:
                # Quiet tape earns full size, wild tape shrinks it.
                vol_scale = min(1.0, 0.0025 / tape_volatility(tape))
                frac = SYMBOL_CAP_FRAC * abs(score) * vol_scale * lock_scale
                targets[symbol] = math.copysign(max(frac * equity, SEED_USD),
                                                score)
            if time.time() < self.state["cooldown_until"].get(symbol, 0):
                targets[symbol] = SEED_USD if symbol in positions else 0.0

        # Gross cap binds seeds too: shrink every target proportionally.
        gross = sum(abs(v) for v in targets.values())
        if gross > GROSS_CAP_FRAC * equity:
            shrink = GROSS_CAP_FRAC * equity / gross
            targets = {k: v * shrink for k, v in targets.items()}

        for symbol in UNIVERSE:
            pos = positions.get(symbol, {})
            qty = as_float(pos.get("qty"))
            current = held_usd(symbol)
            mark = marks.get(symbol, 0.0)
            entry = as_float(pos.get("avg_cost") or pos.get("avg_entry_price")
                             or pos.get("average_price") or pos.get("entry_price"))
            # Per-position stop runs before any rebalance decision.
            if qty and entry > 0 and mark > 0:
                adverse = ((entry - mark) / entry if qty > 0
                           else (mark - entry) / entry)
                if adverse >= STOP_MOVE:
                    emit(f"STOP {symbol} qty={qty} entry={entry} mark={mark} "
                         f"adverse={adverse:.2%}")
                    if self.send_order(symbol, "sell" if qty > 0 else "buy",
                                       qty=abs(qty), mark=mark):
                        self.state["cooldown_until"][symbol] = (
                            time.time() + COOLDOWN_SECONDS)
                    continue
            delta = targets[symbol] - current
            if qty and abs(delta) < REBALANCE_MIN_USD:
                continue
            if not qty and abs(targets[symbol]) < 1:
                continue
            # One order is capped; later cycles finish the move.
            delta = max(-ORDER_CAP_FRAC * equity,
                        min(ORDER_CAP_FRAC * equity, delta))
            if delta > 0:        # need more long exposure
                if current < 0:  # cover the short exactly first
                    self.send_order(symbol, "buy", qty=abs(qty), mark=mark)
                else:
                    self.send_order(symbol, "buy", notional=delta, mark=mark)
            elif delta < 0:      # need less, or go short
                if current > 0 and targets[symbol] >= 0:
                    trim_usd = min(abs(delta), current)
                    if mark > 0:
                        self.send_order(symbol, "sell",
                                        qty=trim_usd / mark, mark=mark)
                elif current > 0:  # flip: close now, short next cycle
                    self.send_order(symbol, "sell", qty=abs(qty), mark=mark)
                else:
                    self.send_order(symbol, "sell",
                                    notional=abs(delta), mark=mark)

        # Scores are logged every cycle: v1's silent tape hid exactly
        # the deadband defect v2 fixes, and the next iteration decision
        # needs the score series, not a reconstruction from positions.
        emit(f"cycle equity={equity:.2f} day_ret={day_return:.4%} "
             f"scores={ {s: round(scores[s], 3) for s in UNIVERSE} } "
             f"positions={ {s: round(held_usd(s), 2) for s in UNIVERSE} } "
             f"targets={ {s: round(targets[s], 2) for s in UNIVERSE} } "
             f"tape={ {s: len(self.state['history'].get(s, [])) for s in UNIVERSE} } "
             f"orders_ok={self.state['orders_ok']}/{self.state['orders_sent']}")
        emit(tagged_share_note(self.state, self.commit8))
        self._persist()


def tagged_share_note(state: dict, commit8: str) -> str:
    """One-line tag-gate health note for the cycle log.

    The deadline gate needs at least 80% of accepted orders tagged
    mf1.<commit8>.<n>. Orders booked under earlier commits count
    against the share, so the useful number while racing is how many
    more tagged orders must land before the share clears 0.80 assuming
    every future order is tagged: solve t / (t + foreign) >= 0.8 for t,
    giving t >= 4 * foreign. The counter in state counts every order
    this bot family has sent; orders_ok tracks acceptances it saw.
    This is an estimate for the operator, never a trading input: the
    strategy must not churn orders just to dilute the denominator,
    because fees bleed the same daily splits MPPM is scored on. The
    honest lever is the $40 deadband — genuine signal drift across
    five symbols over ~1,870 remaining cycles needs only one tagged
    order per ~29 cycles to clear the gate with room to spare.
    """
    sent = int(state.get("orders_sent", 0))
    accepted = int(state.get("orders_ok", 0))
    return (f"tag_note commit8={commit8} counter={state.get('counter', 0)} "
            f"sent={sent} accepted_seen={accepted} "
            f"gate=tagged/accepted>=0.80_at_deadline")


def run() -> int:
    bot = PerpsBot()
    if os.environ.get("BOT_ONCE") == "1":
        bot.cycle()
        return 0
    while True:  # standalone mode; the race uses the cron stepper
        try:
            bot.cycle()
        except Exception as exc:  # noqa: BLE001 - keep the loop alive
            emit(f"cycle error: {exc!r}")
        time.sleep(300)


if __name__ == "__main__":
    sys.exit(run())
