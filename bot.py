"""Forex Steady Momentum — conservative live forex bot for predicted.gg.

Strategy (built for MPPM gamma=10, where variance is punished hard):
  * Universe: the five USD majors listed on Kraken venue
    (EUR-USD, GBP-USD, AUD-USD, USD-CAD, USD-CHF), filtered live against
    GET /v1/instruments?asset_class=fx so a delisted pair is only reduced.
  * Signal: hourly Kraken OHLC seeds history instantly; each cycle blends
    EMA(12h)/EMA(48h) trend, 24h momentum and 6h momentum into a score in
    [-1, 1]. A dead-band keeps the bot flat in noise instead of churning.
  * Sizing: volatility-scaled. Target per pair <= 9% of equity, total
    gross exposure <= 30% of equity, one order <= 10% of equity (well
    under the 25% rule). With 5% major-currency margin that leaves a
    huge liquidation buffer; a single pair would need an impossible
    move to threaten the account.
  * Execution: market orders fill only up to displayed size, so the bot
    tops positions up over successive cycles toward target and stops
    when within a 0.8%-of-equity tolerance band. That naturally yields
    the >=10 fills the race requires without overtrading.
  * Risk brakes: if equity falls 1.5% below its starting level, targets
    halve; at -3% the bot flattens and stays flat for the rest of the
    run. No new orders during the daily 16:55-17:15 New York rollover
    pause. Positions are reduced, never flipped in one order.

Every race order carries client_order_id "mf1.<commit8>.<n>" with a
monotonic counter persisted in a state file OUTSIDE the repository.

Environment (never commit keys):
  CT_API_KEY        predicted.gg agent API key (required unless --dry-run
                    with no key: dry-run then uses Kraken prices only)
  COMMIT8           first 8 hex chars of the submitted commit SHA
                    (or --commit8). Required for live orders.
  STATE_FILE        counter/peak state path
                    (default ~/.forex-steady-momentum-state.json)
  POLL_INTERVAL_SEC seconds between cycles (default 300)
  PREDICTED_API_URL default https://api.predicted.gg

Usage:
  python3 bot.py --dry-run --once     # print targets, place no orders
  COMMIT8=<sha8> CT_API_KEY=... python3 bot.py          # live loop
  COMMIT8=<sha8> CT_API_KEY=... python3 bot.py --once   # one live cycle
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from http.client import IncompleteRead
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

USER_AGENT = "forex-steady-momentum/1.0"
PAIRS = ["EUR-USD.KRAKEN", "GBP-USD.KRAKEN", "AUD-USD.KRAKEN",
         "USD-CAD.KRAKEN", "USD-CHF.KRAKEN"]
KRAKEN_NAME = {p: p.split(".")[0].replace("-", "") for p in PAIRS}
MAX_PER_PAIR = 0.09       # fraction of equity
MAX_GROSS = 0.30          # fraction of equity, all pairs together
MAX_ORDER = 0.10          # fraction of equity, single order (rule: 0.25)
TOLERANCE = 0.008         # rebalance band, fraction of equity
DEAD_BAND = 0.12          # |score| below this -> flat target
COMMIT8_RE = re.compile(r"^[0-9a-f]{8}$")


def log(msg: str) -> None:
    print(f"[{datetime.now(timezone.utc).isoformat()}] {msg}", flush=True)


def http_json(url: str, api_key: str | None = None,
              payload: dict | None = None, retries: int = 3) -> dict:
    headers = {"Accept": "application/json", "User-Agent": USER_AGENT,
               "Accept-Encoding": "identity", "Connection": "close"}
    data = None
    if payload is not None:
        data = json.dumps(payload).encode()
        headers["Content-Type"] = "application/json"
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    last_exc: Exception | None = None
    for attempt in range(retries):
        req = Request(url, data=data, headers=headers,
                      method="POST" if payload is not None else "GET")
        try:
            with urlopen(req, timeout=30) as resp:
                return json.loads(resp.read().decode())
        except HTTPError:
            raise
        except IncompleteRead as exc:
            # Some proxies drop the final chunk terminator; the partial
            # body is usually complete JSON.
            try:
                return json.loads(exc.partial.decode())
            except Exception:
                last_exc = exc
                if payload is not None:
                    raise
                time.sleep(1.5 * (attempt + 1))
        except Exception as exc:  # transient chunked-read / connection drops
            last_exc = exc
            if payload is not None:
                raise  # never blind-retry an order POST
            time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"GET {url} failed after retries: {last_exc}")


def kraken_closes(pair: str) -> list[float]:
    """Hourly closes (oldest first) from Kraken's public OHLC endpoint."""
    name = KRAKEN_NAME[pair]
    doc = http_json(
        f"https://api.kraken.com/0/public/OHLC?pair={name}&interval=60&assetVersion=1")
    if doc.get("error"):
        raise RuntimeError(f"Kraken OHLC {pair}: {doc['error']}")
    for key, candles in (doc.get("result") or {}).items():
        if key == "last":
            continue
        return [float(c[4]) for c in candles]
    raise RuntimeError(f"Kraken OHLC {pair}: empty result")


def ema(values: list[float], span: int) -> float:
    k = 2.0 / (span + 1.0)
    out = values[0]
    for v in values[1:]:
        out = v * k + out * (1.0 - k)
    return out


def signal_score(closes: list[float]) -> float:
    """Blend trend + momentum, squashed to [-1, 1] by recent volatility."""
    if len(closes) < 60:
        return 0.0
    price = closes[-1]
    trend = (ema(closes, 12) - ema(closes, 48)) / price
    mom24 = price / closes[-25] - 1.0
    mom6 = price / closes[-7] - 1.0
    rets = [math.log(closes[i] / closes[i - 1]) for i in range(len(closes) - 48, len(closes))]
    vol = math.sqrt(sum(r * r for r in rets) / len(rets)) or 1e-6
    # Express each component in hourly-vol units, then squash.
    raw = 0.45 * trend / vol + 0.35 * mom24 / (vol * math.sqrt(24)) \
        + 0.20 * mom6 / (vol * math.sqrt(6))
    return math.tanh(raw / 2.0)


def unit_value_usd(pair: str, price: float) -> float:
    base, quote = pair.split(".")[0].split("-")
    if quote == "USD":
        return price
    if base == "USD":
        return 1.0
    raise RuntimeError(f"{pair}: no USD side")


class State:
    def __init__(self, path: Path):
        self.path = path
        self.counter = 0
        self.start_equity: float | None = None
        self.flattened = False
        if path.exists():
            try:
                d = json.loads(path.read_text())
                self.counter = int(d.get("counter", 0))
                self.start_equity = d.get("start_equity")
                self.flattened = bool(d.get("flattened", False))
            except (ValueError, OSError):
                pass

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({
            "counter": self.counter,
            "start_equity": self.start_equity,
            "flattened": self.flattened,
        }))
        tmp.replace(self.path)

    def next_id(self, commit8: str) -> str:
        self.counter += 1
        self.save()
        return f"mf1.{commit8}.{self.counter}"


def in_rollover_pause() -> bool:
    ny = datetime.now(ZoneInfo("America/New_York"))
    mins = ny.hour * 60 + ny.minute
    return 16 * 60 + 55 <= mins < 17 * 60 + 15


def run_cycle(base: str, api_key: str | None, commit8: str,
              state: State, dry_run: bool) -> None:
    equity = 100000.0
    positions: dict[str, float] = {}
    tradable: set[str] = set(PAIRS)
    if api_key:
        account = http_json(f"{base}/v1/account", api_key)
        equity = float(account.get("equity") or 0.0)
        if equity <= 0:
            raise RuntimeError("equity unavailable")
        pos = http_json(f"{base}/v1/positions", api_key)
        for item in pos.get("items", []):
            positions[str(item["symbol"])] = float(item.get("qty") or 0.0)
        try:
            inst = http_json(f"{base}/v1/instruments?asset_class=fx", api_key, retries=1)
            tradable = {str(i["symbol"]) for i in inst.get("items", [])
                        if not i.get("close_only")}
        except Exception as exc:
            log(f"instruments check failed ({exc}); using default universe")
    if state.start_equity is None:
        state.start_equity = equity
        state.save()
    drawdown = equity / state.start_equity - 1.0
    scale = 1.0
    if drawdown <= -0.03:
        state.flattened = True
        state.save()
    elif drawdown <= -0.015:
        scale = 0.5
    if state.flattened:
        scale = 0.0
    log(f"equity={equity:.2f} drawdown={drawdown:+.3%} scale={scale} "
        f"positions={positions} dry_run={dry_run}")

    targets: dict[str, float] = {}
    prices: dict[str, float] = {}
    for pair in PAIRS:
        try:
            closes = kraken_closes(pair)
        except Exception as exc:  # price source hiccup: hold, don't guess
            log(f"{pair}: price fetch failed ({exc}); holding")
            continue
        prices[pair] = closes[-1]
        score = signal_score(closes)
        if abs(score) < DEAD_BAND or pair not in tradable:
            frac = 0.0
        else:
            frac = MAX_PER_PAIR * scale * max(-1.0, min(1.0, score * 1.6))
        targets[pair] = frac * equity
        log(f"{pair}: price={closes[-1]} score={score:+.3f} "
            f"target_usd={targets[pair]:+.0f}")
    gross = sum(abs(v) for v in targets.values())
    cap = MAX_GROSS * equity
    if gross > cap:
        targets = {k: v * cap / gross for k, v in targets.items()}
        log(f"gross {gross:.0f} capped to {cap:.0f}")

    if dry_run:
        for pair, target in targets.items():
            cur = positions.get(pair, 0.0) * unit_value_usd(pair, prices[pair])
            log(f"DRY {pair}: current_usd={cur:+.0f} target_usd={target:+.0f} "
                f"delta_usd={target - cur:+.0f}")
        return
    if in_rollover_pause():
        log("rollover pause (16:55-17:15 NY): no orders this cycle")
        return

    for pair, target in targets.items():
        price = prices[pair]
        unit = unit_value_usd(pair, price)
        cur_qty = positions.get(pair, 0.0)
        cur_usd = cur_qty * unit
        delta = target - cur_usd
        if abs(delta) < TOLERANCE * equity:
            continue
        # Never flip sign in one order: first close toward zero.
        if cur_usd != 0 and (target == 0 or (cur_usd > 0) != (target > 0)):
            delta = -cur_usd
        delta = max(-MAX_ORDER * equity, min(MAX_ORDER * equity, delta))
        side = "buy" if delta > 0 else "sell"
        qty = abs(delta) / unit
        order = {
            "client_order_id": state.next_id(commit8),
            "symbol": pair,
            "asset_class": "fx",
            "side": side,
            "type": "market",
            "qty": f"{qty:.2f}",
            "time_in_force": "gtc",
        }
        try:
            accepted = http_json(f"{base}/v1/orders", api_key, order)
        except HTTPError as exc:
            body = exc.read().decode(errors="replace")[:300]
            log(f"{pair}: order refused HTTP {exc.code}: {body}")
            continue
        except URLError as exc:
            log(f"{pair}: order failed ({exc}); will retry next cycle")
            continue
        o = accepted.get("order") or {}
        log(f"{pair}: {side} qty={order['qty']} id={order['client_order_id']} "
            f"status={o.get('status')} filled={o.get('filled_qty')}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--dry-run", action="store_true",
                    help="compute and print targets, place no orders")
    ap.add_argument("--once", action="store_true", help="one cycle, then exit")
    ap.add_argument("--commit8", default=os.environ.get("COMMIT8", ""),
                    help="first 8 hex chars of submitted commit (or $COMMIT8)")
    args = ap.parse_args()

    commit8 = args.commit8.strip().lower()
    api_key = os.environ.get("CT_API_KEY", "").strip() or None
    base = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")
    state = State(Path(os.environ.get(
        "STATE_FILE", "~/.forex-steady-momentum-state.json")).expanduser())
    if not args.dry_run:
        if not api_key:
            print("CT_API_KEY is required for live trading", file=sys.stderr)
            return 2
        if not COMMIT8_RE.match(commit8):
            print("COMMIT8 must be 8 hex chars of the submitted commit",
                  file=sys.stderr)
            return 2
    poll = max(60, int(os.environ.get("POLL_INTERVAL_SEC", "300")))
    while True:
        try:
            run_cycle(base, api_key, commit8, state, args.dry_run)
        except Exception as exc:
            log(f"cycle failed: {exc}")
            if args.once:
                return 1
        if args.once:
            return 0
        time.sleep(poll)


if __name__ == "__main__":
    sys.exit(main())
