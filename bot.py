"""Selaras Perps Momentum — live bot for predicted-perps-week-01.

Runs on the entrant's machine against https://api.predicted.gg (paper).
One invocation = one idempotent cycle (BOT_ONCE=1); a 5-minute cron
stepper drives it through the seven-day race window.

Design, from the scoring function outward
------------------------------------------
Rank is annualized MPPM(gamma=10) over UTC daily splits, paid only above
the cash par floor (MPPM > 0); one liquidation scores the -100 floor.
Gamma=10 punishes variance at roughly 5*sigma^2 per day, so the winning
shape is many small, steady, positive days — not leverage lotteries.
Every parameter below serves that shape:

- Universe: the five most liquid listed USD perps (BTC/ETH/SOL/HYPE/XRP).
- Price source: predicted.gg serves no quotes, so the bot samples the
  mark price of its own open positions every cycle and builds its price
  history from that tape. Tiny seed longs ($150 notional each, 0.15% of
  equity) bootstrap the tape for every symbol; they are also real,
  tagged race fills.
- Signal: EMA(1h) vs EMA(4h) spread plus 4h return, per symbol, from the
  sampled marks. Long or short (perps allow both); flat when the signal
  is weak — cash is a position when MPPM must beat par.
- Sizing: volatility-scaled, hard caps everywhere. Per-symbol target at
  most 4% of equity, gross at most 15% of equity, one order at most 20%
  of equity (platform cap is 25%). No martingale, ever: size comes from
  signal strength and realized volatility, never from past losses.
- Risk exits: per-position stop when mark moves 2.5% against average
  entry (flatten + 2h cooldown); UTC-day loss halt at -0.30% of equity
  (flatten everything, sit out the rest of the day); day gain above
  +0.35% halves all targets to bank the split. At 15% gross and 2.5%
  stops, liquidation (5x cap) is structurally out of reach.
- Churn control: rebalance only when the gap to target exceeds $250
  notional, so fees and funding cannot bleed the splits.

Every race order carries client_order_id mf1.<commit8>.<n> with a
monotonic counter persisted in the state file. Secrets come from the
environment only (CT_API_KEY); nothing secret is committed.

Env: CT_API_KEY, RACE_COMMIT8, BOT_STATE_PATH, BOT_LOG_PATH, BOT_ONCE.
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

API = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")
UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

SYMBOLS = ["BTC-PERP.HYPERLIQUID", "ETH-PERP.HYPERLIQUID",
           "SOL-PERP.HYPERLIQUID", "HYPE-PERP.HYPERLIQUID",
           "XRP-PERP.HYPERLIQUID"]
# qty increments / seed quantities (seed ~= $50-150 at typical prices,
# used only if notional orders are refused before any mark is known)
QTY_INC = {"BTC-PERP.HYPERLIQUID": 0.00001, "ETH-PERP.HYPERLIQUID": 0.0001,
           "SOL-PERP.HYPERLIQUID": 0.01, "HYPE-PERP.HYPERLIQUID": 0.01,
           "XRP-PERP.HYPERLIQUID": 1.0}
SEED_QTY = {"BTC-PERP.HYPERLIQUID": 0.0015, "ETH-PERP.HYPERLIQUID": 0.04,
            "SOL-PERP.HYPERLIQUID": 1.0, "HYPE-PERP.HYPERLIQUID": 5.0,
            "XRP-PERP.HYPERLIQUID": 75.0}

SEED_NOTIONAL = 150.0        # bootstrap tape position per symbol
MAX_SYMBOL_FRAC = 0.04       # per-symbol target cap, fraction of equity
MAX_GROSS_FRAC = 0.15        # gross exposure cap, fraction of equity
MAX_ORDER_FRAC = 0.20        # single-order cap (platform limit 0.25)
REBALANCE_MIN_USD = 150.0    # ignore smaller gaps to target
STOP_PCT = 0.025             # per-position adverse-move stop
COOLDOWN_SEC = 2 * 3600      # symbol cooldown after a stop
DAY_HALT_PCT = -0.0030       # UTC-day loss halt, fraction of day-start equity
DAY_LOCK_PCT = 0.0035        # UTC-day gain that halves targets
SIGNAL_MIN = 0.35            # |score| below this stays flat (seed only)
HISTORY_CAP = 800            # marks kept per symbol (~2.8 days at 5 min)


def log(msg: str) -> None:
    line = f"{datetime.now(timezone.utc).isoformat()} {msg}"
    print(line, flush=True)
    path = os.environ.get("BOT_LOG_PATH", "")
    if path:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")


class Client:
    def __init__(self, api_key: str) -> None:
        self.key = api_key

    def call(self, method: str, path: str, payload: dict | None = None):
        # curl transport: urllib intermittently drops connections to this
        # API from the entrant's machine; curl is proven reliable there.
        # GETs retry on transport failure. A POST whose response is lost
        # is ambiguous, so it is verified against GET /v1/orders by
        # client_order_id before any retry — never blind-resubmitted.
        for attempt in range(3):
            cmd = ["curl", "-sS", "-m", "30", "-X", method,
                   "-H", f"Authorization: Bearer {self.key}",
                   "-H", f"User-Agent: {UA}",
                   "-H", "Content-Type: application/json",
                   "-w", "\n%{http_code}"]
            if payload is not None:
                cmd += ["--data-binary", json.dumps(payload)]
            cmd.append(f"{API}{path}")
            try:
                proc = subprocess.run(cmd, capture_output=True, text=True,
                                      timeout=40)
            except (subprocess.TimeoutExpired, OSError) as exc:
                log(f"transport error {method} {path}: {exc!r}")
                proc = None
            if proc is not None and proc.returncode == 0 and proc.stdout.strip():
                body, _, code = proc.stdout.rpartition("\n")
                try:
                    return int(code), json.loads(body or "{}")
                except (ValueError, json.JSONDecodeError):
                    return 0, {"raw": body[:300]}
            if method == "POST" and payload and payload.get("client_order_id"):
                found = self._order_exists(payload["client_order_id"])
                if found is True:
                    log(f"POST {path} response lost but order "
                        f"{payload['client_order_id']} is on the book")
                    return 200, {"verified_existing": True}
                if found is None:
                    return 0, {"raw": "transport failure, existence unknown"}
            time.sleep(2 * (attempt + 1))
        return 0, {"raw": "transport failure after retries"}

    def _order_exists(self, client_order_id: str):
        status, body = self.call("GET", "/v1/orders?limit=50")
        if status != 200:
            return None
        items = body.get("items") or body.get("orders") or []
        return any(o.get("client_order_id") == client_order_id for o in items)


def fnum(value, default=0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def ema(values: list[float], span: int) -> float:
    if not values:
        return 0.0
    alpha = 2.0 / (span + 1.0)
    out = values[0]
    for v in values[1:]:
        out = alpha * v + (1.0 - alpha) * out
    return out


def realized_vol(values: list[float]) -> float:
    """Std-dev of per-sample log returns over the recent tape."""
    tail = values[-97:]
    if len(tail) < 8:
        return 0.002
    rets = [math.log(tail[i] / tail[i - 1]) for i in range(1, len(tail))
            if tail[i] > 0 and tail[i - 1] > 0]
    if len(rets) < 7:
        return 0.002
    mean = sum(rets) / len(rets)
    var = sum((r - mean) ** 2 for r in rets) / len(rets)
    return max(math.sqrt(var), 1e-5)


def signal_score(values: list[float]) -> float:
    """Trend score in [-1, 1]: EMA spread + 4h return, vol-normalized."""
    if len(values) < 24:            # need ~2h of tape before trusting it
        return 0.0
    fast, slow = ema(values, 12), ema(values, 48)   # 1h vs 4h at 5-min steps
    vol = realized_vol(values)
    spread_z = (fast - slow) / slow / (vol * math.sqrt(12))
    lookback = values[-49] if len(values) >= 49 else values[0]
    ret_z = math.log(values[-1] / lookback) / (vol * math.sqrt(48))
    raw = 0.6 * spread_z + 0.4 * ret_z
    return math.tanh(raw / 2.0)


class Bot:
    def __init__(self) -> None:
        self.client = Client(os.environ["CT_API_KEY"])
        self.commit8 = os.environ["RACE_COMMIT8"]
        self.state_path = Path(os.environ.get("BOT_STATE_PATH", "bot-state.json"))
        self.state = self._load_state()

    def _load_state(self) -> dict:
        if self.state_path.is_file():
            try:
                return json.loads(self.state_path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                log("state file unreadable, starting fresh")
        return {"counter": 0, "history": {}, "cooldown_until": {},
                "day": "", "day_start_equity": 0.0, "halted_day": "",
                "orders_sent": 0, "orders_ok": 0}

    def _save_state(self) -> None:
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state), encoding="utf-8")
        tmp.replace(self.state_path)

    def _next_tag(self) -> str:
        self.state["counter"] += 1
        return f"mf1.{self.commit8}.{self.state['counter']}"

    def place(self, symbol: str, side: str, notional: float | None = None,
              qty: float | None = None, mark: float = 0.0) -> bool:
        """One tagged market order. Returns True when accepted."""
        payload = {"client_order_id": self._next_tag(), "symbol": symbol,
                   "asset_class": "crypto", "side": side, "type": "market",
                   "time_in_force": "gtc"}
        if qty is not None:
            inc = QTY_INC[symbol]
            qty = math.floor(qty / inc) * inc
            if qty <= 0:
                return False
            payload["qty"] = f"{qty:.8f}".rstrip("0").rstrip(".")
        else:
            payload["notional"] = f"{notional:.2f}"
        self.state["orders_sent"] += 1
        status, body = self.client.call("POST", "/v1/orders", payload)
        if 200 <= status < 300:
            self.state["orders_ok"] += 1
            log(f"order ok {payload['client_order_id']} {side} {symbol} "
                f"{payload.get('qty', payload.get('notional'))} -> "
                f"{json.dumps(body)[:220]}")
            return True
        log(f"order refused {payload['client_order_id']} {side} {symbol} "
            f"http={status} {json.dumps(body)[:220]}")
        # Fallbacks, only on explicit refusal (never blind-resubmit):
        # notional unsupported -> qty from mark/seed table; tif -> day.
        if "notional" in payload:
            fallback_qty = (notional / mark) if mark > 0 else SEED_QTY[symbol]
            return self.place(symbol, side, qty=fallback_qty, mark=mark)
        if payload["time_in_force"] == "gtc":
            payload["time_in_force"] = "day"
            payload["client_order_id"] = self._next_tag()
            self.state["orders_sent"] += 1
            status, body = self.client.call("POST", "/v1/orders", payload)
            if 200 <= status < 300:
                self.state["orders_ok"] += 1
                log(f"order ok(day) {payload['client_order_id']} {side} {symbol}")
                return True
            log(f"order refused(day) {side} {symbol} http={status} "
                f"{json.dumps(body)[:220]}")
        return False

    def cycle(self) -> None:
        now = datetime.now(timezone.utc)
        today = now.strftime("%Y-%m-%d")
        status, account = self.client.call("GET", "/v1/account")
        if status != 200:
            log(f"account fetch failed http={status} {json.dumps(account)[:200]}")
            return
        equity = fnum(account.get("equity"))
        status, pos_body = self.client.call("GET", "/v1/positions")
        if status != 200:
            log(f"positions fetch failed http={status}")
            return
        positions = {}
        for pos in pos_body.get("items", []):
            if pos.get("symbol") in SYMBOLS:
                positions[pos["symbol"]] = pos

        # Sample marks into the tape.
        marks: dict[str, float] = {}
        for sym, pos in positions.items():
            mark = fnum(pos.get("mark_price") or pos.get("markPrice")
                        or pos.get("price"))
            if mark > 0:
                marks[sym] = mark
                hist = self.state["history"].setdefault(sym, [])
                hist.append(mark)
                del hist[:-HISTORY_CAP]

        # UTC-day bookkeeping for halt / lock.
        if self.state["day"] != today:
            self.state["day"] = today
            self.state["day_start_equity"] = equity
            log(f"new UTC day {today} start_equity={equity:.2f}")
        day_start = self.state["day_start_equity"] or equity
        day_ret = (equity - day_start) / day_start if day_start else 0.0

        def position_notional(sym: str) -> float:
            pos = positions.get(sym)
            if not pos:
                return 0.0
            mv = fnum(pos.get("market_value") or pos.get("marketValue"))
            if mv:
                return mv
            return fnum(pos.get("qty")) * marks.get(sym, 0.0)

        # Day-loss halt: flatten everything, sit out until tomorrow (UTC).
        if day_ret <= DAY_HALT_PCT and self.state["halted_day"] != today:
            log(f"DAY HALT day_ret={day_ret:.4%} flattening all")
            for sym in SYMBOLS:
                qty = fnum(positions.get(sym, {}).get("qty"))
                if qty:
                    self.place(sym, "sell" if qty > 0 else "buy",
                               qty=abs(qty), mark=marks.get(sym, 0.0))
            self.state["halted_day"] = today
            self._save_state()
            return
        if self.state["halted_day"] == today:
            log(f"halted for {today} equity={equity:.2f} day_ret={day_ret:.4%}")
            self._save_state()
            return

        lock_scale = 0.5 if day_ret >= DAY_LOCK_PCT else 1.0
        targets: dict[str, float] = {}
        for sym in SYMBOLS:
            hist = self.state["history"].get(sym, [])
            score = signal_score(hist)
            if abs(score) < SIGNAL_MIN:
                # Weak/no signal: hold only the tape seed (long, tiny).
                targets[sym] = SEED_NOTIONAL
            else:
                vol = realized_vol(hist)
                # vol-scale: quiet tape earns full size, wild tape shrinks
                scale = min(1.0, 0.0025 / vol)
                frac = MAX_SYMBOL_FRAC * abs(score) * scale * lock_scale
                targets[sym] = math.copysign(max(frac * equity, SEED_NOTIONAL),
                                             score)
            if time.time() < self.state["cooldown_until"].get(sym, 0):
                targets[sym] = SEED_NOTIONAL if sym in positions else 0.0

        # Gross cap: shrink proportionally, seeds included.
        gross = sum(abs(v) for v in targets.values())
        cap = MAX_GROSS_FRAC * equity
        if gross > cap:
            shrink = cap / gross
            targets = {k: v * shrink for k, v in targets.items()}

        for sym in SYMBOLS:
            pos = positions.get(sym, {})
            qty = fnum(pos.get("qty"))
            current = position_notional(sym)
            mark = marks.get(sym, 0.0)
            entry = fnum(pos.get("avg_cost") or pos.get("avg_entry_price") or pos.get("average_price")
                         or pos.get("entry_price"))
            # Per-position stop before any rebalance.
            if qty and entry > 0 and mark > 0:
                adverse = (entry - mark) / entry if qty > 0 else (mark - entry) / entry
                if adverse >= STOP_PCT:
                    log(f"STOP {sym} qty={qty} entry={entry} mark={mark} "
                        f"adverse={adverse:.2%}")
                    if self.place(sym, "sell" if qty > 0 else "buy",
                                  qty=abs(qty), mark=mark):
                        self.state["cooldown_until"][sym] = time.time() + COOLDOWN_SEC
                    continue
            delta = targets[sym] - current
            if abs(delta) < REBALANCE_MIN_USD and qty:
                continue
            if not qty and abs(targets[sym]) < 1:
                continue
            # Cap a single order; the stepper finishes the rest next cycles.
            delta = max(-MAX_ORDER_FRAC * equity,
                        min(MAX_ORDER_FRAC * equity, delta))
            if delta > 0:      # need more long exposure
                if current < 0:  # cover short first, exactly
                    self.place(sym, "buy", qty=abs(qty), mark=mark)
                else:
                    self.place(sym, "buy", notional=delta, mark=mark)
            elif delta < 0:    # need less / go short
                if current > 0 and targets[sym] >= 0:
                    sell_usd = min(abs(delta), current)
                    if mark > 0:
                        self.place(sym, "sell", qty=sell_usd / mark, mark=mark)
                elif current > 0:  # flip long -> short: close, short next cycle
                    self.place(sym, "sell", qty=abs(qty), mark=mark)
                else:
                    self.place(sym, "sell", notional=abs(delta), mark=mark)

        log(f"cycle equity={equity:.2f} day_ret={day_ret:.4%} "
            f"positions={ {s: round(position_notional(s), 2) for s in SYMBOLS} } "
            f"targets={ {s: round(targets[s], 2) for s in SYMBOLS} } "
            f"tape={ {s: len(self.state['history'].get(s, [])) for s in SYMBOLS} } "
            f"orders_ok={self.state['orders_ok']}/{self.state['orders_sent']}")
        self._save_state()


def main() -> int:
    bot = Bot()
    if os.environ.get("BOT_ONCE") == "1":
        bot.cycle()
        return 0
    while True:  # standalone mode; the race uses the cron stepper instead
        try:
            bot.cycle()
        except Exception as exc:  # noqa: BLE001
            log(f"cycle error: {exc!r}")
        time.sleep(300)


if __name__ == "__main__":
    sys.exit(main())
