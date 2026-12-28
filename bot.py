"""Selaras Perps Momentum, iteration three.

The race pays only above the cash floor and scores with MPPM at
gamma ten over UTC day splits, so variance is the enemy and small
repeatable trend exposure is the whole game. Five liquid perpetuals,
a self-sampled mark tape, volatility-aware sizing, hard brakes.

Iteration history, from the live log rather than opinion: the first
version seeded each symbol but could not rebalance inside its own
deadband. The second version rebalanced and bled roughly nine
dollars an hour. Forensics over 343 cycles showed one branch doing
the damage: whenever the gap was positive against a short position,
the bot bought back the whole short, even when the target was still
short and only a trim was wanted. That happened 162 times in 28.6
hours and manufactured about 770k of close-and-reopen turnover; the
bleed was three and a half basis points of that turnover.

Three changes, each tied to that evidence. A short now closes in
full only when its target is flat or long; a same-sign trim buys
back just the gap, exactly as long trims already worked. The
weak-signal seed takes the sign of the weak score instead of always
seeding long, so a soft negative tape no longer forces a cover plus
a long seed. And the rebalance deadband drops from forty dollars to
ten: replaying the logged score series, cost tracks turnover path
length rather than order count, so more and smaller genuine
rebalances cost about the same while keeping the tagged-order rate
the eighty-percent gate demands after a resubmit. Replay puts the
candidate near thirty-five orders an hour at roughly $2.40 an hour
of cost, about a quarter of the defective version.

Caps, gate, stop, halt and lock are untouched. State persists the
tape, the tag counter, cooldowns and day bookkeeping, so a restart
or resubmit resumes instead of resetting. Prices come only from the
venue's own position marks; credentials only from the environment.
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

ROOT = os.environ.get("PREDICTED_API_URL",
                      "https://api.predicted.gg").rstrip("/")
UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

SYMBOLS = ["BTC-PERP.HYPERLIQUID", "ETH-PERP.HYPERLIQUID",
           "SOL-PERP.HYPERLIQUID", "HYPE-PERP.HYPERLIQUID",
           "XRP-PERP.HYPERLIQUID"]
STEP = dict(zip(SYMBOLS, [0.00001, 0.0001, 0.01, 0.01, 1.0]))
SEED_QTY = dict(zip(SYMBOLS, [0.0015, 0.04, 1.0, 5.0, 75.0]))

SEED = 150.0
PER_SYMBOL = 0.04
GROSS = 0.15
PER_ORDER = 0.20
DEADBAND = 10.0
STOP = 0.025
COOLDOWN = 7200
HALT_AT = -0.0030
LOCK_AT = 0.0035
GATE = 0.22
TAPE_MAX = 800
TAPE_MIN = 24


def log_line(text):
    stamp = datetime.now(timezone.utc).isoformat()
    print(stamp, text, flush=True)
    sink = os.environ.get("BOT_LOG_PATH", "")
    if sink:
        with open(sink, "a", encoding="utf-8") as fh:
            fh.write(f"{stamp} {text}\n")


def num(value, fallback=0.0):
    try:
        return float(value)
    except (TypeError, ValueError):
        return fallback


class Client:
    """predicted.gg over curl, with lost-response verification.

    Plain urllib drops connections to this API from the operator
    machine; curl does not. When a POST response never arrives the
    order may still exist, so existence is checked by client order
    id before anything is resent. Nothing is ever blindly resent.
    """

    def __init__(self, key):
        self.key = key

    def request(self, method, route, body=None):
        for attempt in range(3):
            argv = ["curl", "-sS", "-m", "30", "-X", method,
                    "-H", "Authorization: Bearer " + self.key,
                    "-H", "User-Agent: " + UA,
                    "-H", "Content-Type: application/json",
                    "-w", "\n%{http_code}"]
            if body is not None:
                argv += ["--data-binary", json.dumps(body)]
            argv.append(ROOT + route)
            done = None
            try:
                done = subprocess.run(argv, capture_output=True,
                                      text=True, timeout=40)
            except (subprocess.TimeoutExpired, OSError) as err:
                log_line(f"transport error {method} {route}: {err!r}")
            if done is not None and done.returncode == 0 \
                    and done.stdout.strip():
                payload, _, code = done.stdout.rpartition("\n")
                try:
                    return int(code), json.loads(payload or "{}")
                except (ValueError, json.JSONDecodeError):
                    return 0, {"raw": payload[:300]}
            if method == "POST" and body and body.get("client_order_id"):
                found = self._booked(body["client_order_id"])
                if found is True:
                    log_line("lost POST response, order already booked: "
                             + body["client_order_id"])
                    return 200, {"verified_existing": True}
                if found is None:
                    return 0, {"raw": "transport failure, unknown"}
            time.sleep(2 * (attempt + 1))
        return 0, {"raw": "transport failure after retries"}

    def _booked(self, client_order_id):
        code, payload = self.request("GET", "/v1/orders?limit=50")
        if code != 200:
            return None
        rows = payload.get("items") or payload.get("orders") or []
        return any(r.get("client_order_id") == client_order_id
                   for r in rows)



def ewma(series, span):
    if not series:
        return 0.0
    alpha = 2.0 / (span + 1.0)
    acc = series[0]
    for point in series[1:]:
        acc += alpha * (point - acc)
    return acc


def realised_vol(series):
    window = series[-97:]
    if len(window) < 8:
        return 0.002
    rets = [math.log(b / a) for a, b in zip(window, window[1:])
            if a > 0 and b > 0]
    if len(rets) < 7:
        return 0.002
    mean = sum(rets) / len(rets)
    var = sum((r - mean) ** 2 for r in rets) / len(rets)
    return max(math.sqrt(var), 1e-5)


def score_of(series):
    """Hour-versus-four-hour trend, normalised, squashed to [-1, 1].

    Samples land every five minutes, so spans 12 and 48 read as one
    hour against four. Dividing each leg by realised volatility over
    its own horizon stops quiet drift looking like conviction.
    """
    if len(series) < TAPE_MIN:
        return 0.0
    vol = realised_vol(series)
    slow = ewma(series, 48)
    spread = (ewma(series, 12) - slow) / slow / (vol * math.sqrt(12))
    anchor = series[-49] if len(series) >= 49 else series[0]
    drift = math.log(series[-1] / anchor) / (vol * math.sqrt(48))
    return math.tanh((0.6 * spread + 0.4 * drift) / 2.0)


@dataclass
class Order:
    symbol: str
    side: str
    notional: float | None = None
    qty: float | None = None
    mark: float = 0.0


class Bot:
    def __init__(self):
        self.client = Client(os.environ["CT_API_KEY"])
        self.commit8 = os.environ["RACE_COMMIT8"]
        self.state_path = Path(os.environ.get("BOT_STATE_PATH",
                                              "bot-state.json"))
        self.state = self._read_state()

    def _read_state(self):
        if self.state_path.is_file():
            try:
                return json.loads(
                    self.state_path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                log_line("state unreadable, starting fresh")
        return {"counter": 0, "history": {}, "cooldown_until": {},
                "day": "", "day_start_equity": 0.0, "halted_day": "",
                "orders_sent": 0, "orders_ok": 0}

    def _write_state(self):
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state), encoding="utf-8")
        tmp.replace(self.state_path)

    def _tag(self):
        self.state["counter"] += 1
        return "mf1.%s.%d" % (self.commit8, self.state["counter"])

    def send(self, order):
        """One tagged market order, fallbacks only on explicit refusal.

        A refused notional order retries as quantity; a refused
        good-till-cancelled order retries once as a day order under a
        fresh tag. Ambiguous transport is settled in the client.
        """
        body = {"client_order_id": self._tag(),
                "symbol": order.symbol, "asset_class": "crypto",
                "side": order.side, "type": "market",
                "time_in_force": "gtc"}
        if order.qty is not None:
            step = STEP[order.symbol]
            qty = math.floor(order.qty / step) * step
            if qty <= 0:
                return False
            body["qty"] = ("%.8f" % qty).rstrip("0").rstrip(".")
        else:
            body["notional"] = "%.2f" % order.notional
        self.state["orders_sent"] += 1
        code, reply = self.client.request("POST", "/v1/orders", body)
        if 200 <= code < 300:
            self.state["orders_ok"] += 1
            log_line("order ok %s %s %s %s -> %s" % (
                body["client_order_id"], order.side, order.symbol,
                body.get("qty", body.get("notional")),
                json.dumps(reply)[:400]))
            return True
        log_line("order refused %s %s %s http=%s %s" % (
            body["client_order_id"], order.side, order.symbol, code,
            json.dumps(reply)[:300]))
        if "notional" in body:
            qty = (order.notional / order.mark if order.mark > 0
                   else SEED_QTY[order.symbol])
            return self.send(Order(order.symbol, order.side,
                                   qty=qty, mark=order.mark))
        if body["time_in_force"] == "gtc":
            body["time_in_force"] = "day"
            body["client_order_id"] = self._tag()
            self.state["orders_sent"] += 1
            code, reply = self.client.request("POST", "/v1/orders", body)
            if 200 <= code < 300:
                self.state["orders_ok"] += 1
                log_line("order ok(day) %s %s %s" % (
                    body["client_order_id"], order.side, order.symbol))
                return True
            log_line("order refused(day) %s %s http=%s %s" % (
                order.side, order.symbol, code,
                json.dumps(reply)[:300]))
        return False

    def targets(self, equity, lock_scale, held):
        scores, wanted = {}, {}
        for symbol in SYMBOLS:
            tape = self.state["history"].get(symbol, [])
            score = score_of(tape)
            scores[symbol] = score
            if abs(score) < GATE:
                # Seed only, signed by the weak score so the tape
                # side is preserved instead of forcing a flip.
                wanted[symbol] = math.copysign(SEED, score or 1.0)
            else:
                calm = min(1.0, 0.0025 / realised_vol(tape))
                frac = PER_SYMBOL * abs(score) * calm * lock_scale
                wanted[symbol] = math.copysign(
                    max(frac * equity, SEED), score)
            if time.time() < self.state["cooldown_until"].get(symbol, 0):
                wanted[symbol] = SEED if symbol in held else 0.0
        gross = sum(abs(v) for v in wanted.values())
        cap = GROSS * equity
        if gross > cap:
            shrink = cap / gross
            wanted = {k: v * shrink for k, v in wanted.items()}
        return scores, wanted


    def cycle(self):
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        code, account = self.client.request("GET", "/v1/account")
        if code != 200:
            log_line("account fetch failed http=%s %s"
                     % (code, json.dumps(account)[:200]))
            return
        equity = num(account.get("equity"))
        code, book = self.client.request("GET", "/v1/positions")
        if code != 200:
            log_line("positions fetch failed http=%s" % code)
            return
        rows = {r["symbol"]: r for r in book.get("items", [])
                if r.get("symbol") in SYMBOLS}

        marks = {}
        for symbol, row in rows.items():
            mark = num(row.get("mark_price") or row.get("markPrice")
                       or row.get("price"))
            if mark > 0:
                marks[symbol] = mark
                tape = self.state["history"].setdefault(symbol, [])
                tape.append(mark)
                del tape[:-TAPE_MAX]

        if self.state["day"] != today:
            self.state["day"] = today
            self.state["day_start_equity"] = equity
            log_line("new UTC day %s start_equity=%.2f" % (today, equity))
        opening = self.state["day_start_equity"] or equity
        day_ret = (equity - opening) / opening if opening else 0.0

        def exposure(symbol):
            row = rows.get(symbol)
            if not row:
                return 0.0
            reported = num(row.get("market_value")
                           or row.get("marketValue"))
            return reported or num(row.get("qty")) * marks.get(symbol, 0.0)

        # A losing UTC day flattens and stays flat: protecting the
        # split beats trying to win it back inside the same split.
        if day_ret <= HALT_AT and self.state["halted_day"] != today:
            log_line("DAY HALT day_ret=%.4f%% flattening all"
                     % (day_ret * 100))
            for symbol in SYMBOLS:
                qty = num(rows.get(symbol, {}).get("qty"))
                if qty:
                    self.send(Order(symbol,
                                    "sell" if qty > 0 else "buy",
                                    qty=abs(qty),
                                    mark=marks.get(symbol, 0.0)))
            self.state["halted_day"] = today
            self._write_state()
            return
        if self.state["halted_day"] == today:
            log_line("halted for %s equity=%.2f day_ret=%.4f%%"
                     % (today, equity, day_ret * 100))
            self._write_state()
            return

        lock_scale = 0.5 if day_ret >= LOCK_AT else 1.0
        scores, wanted = self.targets(equity, lock_scale, set(rows))

        for symbol in SYMBOLS:
            row = rows.get(symbol, {})
            qty = num(row.get("qty"))
            current = exposure(symbol)
            mark = marks.get(symbol, 0.0)
            entry = num(row.get("avg_cost")
                        or row.get("avg_entry_price")
                        or row.get("average_price")
                        or row.get("entry_price"))
            # Stop before rebalance: never average into a loser.
            if qty and entry > 0 and mark > 0:
                adverse = ((entry - mark) / entry if qty > 0
                           else (mark - entry) / entry)
                if adverse >= STOP:
                    log_line("STOP %s qty=%s entry=%s mark=%s "
                             "adverse=%.2f%%"
                             % (symbol, qty, entry, mark,
                                adverse * 100))
                    if self.send(Order(symbol,
                                       "sell" if qty > 0 else "buy",
                                       qty=abs(qty), mark=mark)):
                        self.state["cooldown_until"][symbol] = (
                            time.time() + COOLDOWN)
                    continue
            gap = wanted[symbol] - current
            if qty and abs(gap) < DEADBAND:
                continue
            if not qty and abs(wanted[symbol]) < 1:
                continue
            limit = PER_ORDER * equity
            gap = max(-limit, min(limit, gap))
            if gap > 0:
                if current < 0 and wanted[symbol] >= 0:
                    # Real flip: cover exactly, open long next cycle.
                    self.send(Order(symbol, "buy",
                                    qty=abs(qty), mark=mark))
                else:
                    # Same-sign short trim buys back only the gap.
                    # Covering the whole short here was the v2
                    # defect behind the turnover bleed.
                    self.send(Order(symbol, "buy",
                                    notional=gap, mark=mark))
            elif gap < 0:
                if current > 0 and wanted[symbol] >= 0:
                    trim = min(abs(gap), current)
                    if mark > 0:
                        self.send(Order(symbol, "sell",
                                        qty=trim / mark, mark=mark))
                elif current > 0:
                    self.send(Order(symbol, "sell",
                                    qty=abs(qty), mark=mark))
                else:
                    self.send(Order(symbol, "sell",
                                    notional=abs(gap), mark=mark))

        # The score series is logged every cycle; it is the evidence
        # that exposed the old defect and will judge this version.
        log_line("cycle equity=%.2f day_ret=%.4f%% scores=%s "
                 "positions=%s targets=%s tape=%s orders_ok=%d/%d" % (
                     equity, day_ret * 100,
                     {s: round(scores[s], 3) for s in SYMBOLS},
                     {s: round(exposure(s), 2) for s in SYMBOLS},
                     {s: round(wanted[s], 2) for s in SYMBOLS},
                     {s: len(self.state["history"].get(s, []))
                      for s in SYMBOLS},
                     self.state["orders_ok"],
                     self.state["orders_sent"]))
        log_line("tag_note commit8=%s counter=%d sent=%d "
                 "accepted_seen=%d "
                 "gate=tagged/accepted>=0.80_at_deadline" % (
                     self.commit8, self.state.get("counter", 0),
                     self.state.get("orders_sent", 0),
                     self.state.get("orders_ok", 0)))
        self._write_state()


def main():
    bot = Bot()
    if os.environ.get("BOT_ONCE") == "1":
        bot.cycle()
        return 0
    while True:
        try:
            bot.cycle()
        except Exception as err:
            log_line("cycle error: %r" % (err,))
        time.sleep(300)


if __name__ == "__main__":
    sys.exit(main())
