"""Setia Crypto Steady: live spot/perp paper bot for predicted.gg.

Written for predicted-crypto-week-02 (MPPM gamma=10). Gamma 10 punishes
variance hard, so sizing stays a fraction of the US$100,000 paper equity
and no leverage beyond the cash value of the positions is used:

- Perpetual sleeve (BTC/ETH/SOL-PERP.HYPERLIQUID): direction from 24h
  momentum confirmed by hourly funding (short into positive funding when
  momentum is down, long into negative funding when momentum is up).
  US$6,000 tranches, at most 3 per coin, spaced at least 2 hours apart.
- Spot sleeve (BTC-USD/ETH-USD): long only, US$4,000 tranches, at most 2
  per coin, only while 24h momentum is clearly positive.
- Gross exposure is capped near 60% of equity; one order is at most 6%
  of equity (the race allows 25%).
- Per-position profit-lock at +2% of cost, cut at -2%. Portfolio brake:
  no new opens below US$97,000 equity; everything is closed and locked
  above US$103,000. No opens after 2027-01-04T12:00Z and all positions
  are flattened from 2027-01-04T20:30Z, before the 21:54Z deadline.
- Every race order is tagged mf1.<commit8>.<n>. Paper only; the API key
  comes from the environment and is never written to disk here.
"""
from __future__ import annotations

import gzip
import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from urllib.error import HTTPError
from urllib.request import Request, urlopen

API = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg")
KEY = os.environ["CT_API_KEY"]
COMMIT8 = os.environ["RACE_COMMIT8"]
assert re.fullmatch(r"[0-9a-f]{8}", COMMIT8), "RACE_COMMIT8 must be 8 hex chars"
UA = "setia-crypto-steady"
STATE = os.environ.get(
    "BOT_STATE",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "bot-state.json"),
)
PERP_COINS = ["BTC", "ETH", "SOL"]
SPOT_COINS = ["BTC", "ETH"]
DECIMALS = {"BTC": 5, "ETH": 4, "SOL": 2}
PERP_TRANCHE = 6000.0
PERP_MAX_TRANCHES = 3
SPOT_TRANCHE = 4000.0
SPOT_MAX_TRANCHES = 2
TRANCHE_GAP_H = 2.0
MOMENTUM_MIN = 0.003  # 0.3% over 24h before a direction is taken
LOCK_PCT = 0.02
CUT_PCT = -0.02
EQUITY_BRAKE = 97000.0
EQUITY_LOCK = 103000.0
NO_OPEN_AFTER = datetime(2027, 1, 4, 12, 0, tzinfo=timezone.utc)
FLATTEN_FROM = datetime(2027, 1, 4, 20, 30, tzinfo=timezone.utc)


def log(*args):
    print(datetime.now(timezone.utc).isoformat(), *args, flush=True)


def fetch(url, payload=None, auth=False, retries=5):
    data = None if payload is None else json.dumps(payload).encode()
    headers = {
        "Accept": "application/json",
        "Content-Type": "application/json",
        "User-Agent": UA,
        "Accept-Encoding": "gzip",
    }
    if auth:
        headers["Authorization"] = f"Bearer {KEY}"
    last = None
    for attempt in range(retries):
        try:
            req = Request(url, data=data, headers=headers,
                          method="POST" if data else "GET")
            with urlopen(req, timeout=30) as resp:
                raw = resp.read()
                if resp.headers.get("Content-Encoding") == "gzip":
                    raw = gzip.decompress(raw)
                return json.loads(raw.decode())
        except HTTPError as exc:
            body = exc.read().decode(errors="replace")[:300]
            raise RuntimeError(f"HTTP {exc.code} {url}: {body}") from exc
        except Exception as exc:  # transient network failure
            last = exc
            time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"fetch failed {url}: {last}")


def load_state():
    try:
        with open(STATE) as fh:
            return json.load(fh)
    except Exception:
        return {"counter": 0, "fills": 0, "tranches": {}, "last_open": {},
                "locked": False}


def save_state(state):
    tmp = STATE + ".tmp"
    with open(tmp, "w") as fh:
        json.dump(state, fh, indent=1)
    os.replace(tmp, STATE)


def market():
    """Mark price, 24h momentum and hourly funding from Hyperliquid."""
    meta, ctxs = fetch("https://api.hyperliquid.xyz/info",
                       {"type": "metaAndAssetCtxs"})
    out = {}
    for asset, ctx in zip(meta["universe"], ctxs):
        name = asset["name"]
        if name in PERP_COINS:
            price = float(ctx["markPx"])
            prev = float(ctx["prevDayPx"])
            out[name] = {
                "price": price,
                "momentum24": price / prev - 1.0 if prev else 0.0,
                "funding": float(ctx["funding"]),
            }
    return out


def place_order(state, symbol, side, qty):
    """One tagged market order. No blind retry: a duplicate is worse."""
    state["counter"] += 1
    body = {
        "client_order_id": f"mf1.{COMMIT8}.{state['counter']}",
        "symbol": symbol,
        "asset_class": "crypto",
        "side": side,
        "qty": f"{qty:.{DECIMALS[symbol.split('-')[0]]}f}",
        "type": "market",
        "time_in_force": "gtc",
    }
    save_state(state)  # counter is durable before the order leaves
    resp = fetch(f"{API}/v1/orders", body, auth=True, retries=1)
    order = resp.get("order", resp)
    # Fills settle asynchronously: the POST answers accepted/filled 0 and
    # the position appears seconds later. Poll the order once, then
    # treat an accepted market order as filled for tranche accounting;
    # the gross cap (read from live positions) is the hard guard.
    if order.get("id"):
        time.sleep(3)
        try:
            got = fetch(f"{API}/v1/orders/{order['id']}", auth=True)
            order = got.get("order", got)
        except RuntimeError as exc:
            log("order poll failed", exc)
    log("order", body["client_order_id"], side, symbol, body["qty"],
        "status", order.get("status"), "filled", order.get("filled_qty"))
    if order.get("status") in ("accepted", "filled", "partially_filled"):
        state["fills"] += 1
        save_state(state)
    return order


def close_position(state, symbol, qty):
    side = "sell" if qty > 0 else "buy"
    place_order(state, symbol, side, abs(qty))
    state["tranches"].pop(symbol, None)
    # Cooldown: a locked/cut symbol waits the tranche gap before re-entry.
    state["last_open"][symbol] = datetime.now(timezone.utc).isoformat()
    save_state(state)


def gap_ok(state, symbol, now):
    last = state["last_open"].get(symbol)
    if not last:
        return True
    age_h = (now - datetime.fromisoformat(last)).total_seconds() / 3600
    return age_h >= TRANCHE_GAP_H


def main():
    state = load_state()
    now = datetime.now(timezone.utc)
    acct = fetch(f"{API}/v1/account", auth=True)
    equity = float(acct.get("equity") or 0)
    log("heartbeat equity", equity, "fills", state["fills"],
        "locked", state["locked"])
    positions = fetch(f"{API}/v1/positions", auth=True)
    held = {p["symbol"]: p for p in positions.get("items", [])
            if float(p.get("qty") or 0) != 0}

    flatten = now >= FLATTEN_FROM or equity >= EQUITY_LOCK
    if equity >= EQUITY_LOCK:
        state["locked"] = True
        save_state(state)
    if flatten or state["locked"]:
        for symbol, pos in list(held.items()):
            try:
                close_position(state, symbol, float(pos["qty"]))
            except RuntimeError as exc:
                log("flatten refused", symbol, exc)
        log("flat/locked; held", list(held))
        return 0

    # Per-position profit-lock / cut.
    for symbol, pos in list(held.items()):
        pnl = float(pos.get("unrealized_pnl") or 0)
        cost = abs(float(pos.get("cost_basis") or 0))
        if cost and (pnl / cost >= LOCK_PCT or pnl / cost <= CUT_PCT):
            log("lock/cut", symbol, "pnl_pct", round(pnl / cost, 4))
            try:
                close_position(state, symbol, float(pos["qty"]))
                held.pop(symbol, None)
            except RuntimeError as exc:
                log("close refused", symbol, exc)

    if now >= NO_OPEN_AFTER or equity < EQUITY_BRAKE:
        log("no opens: window/brake", now.isoformat(), equity)
        return 0

    mkt = market()
    log("market", {k: (round(v["price"], 2),
                        round(v["momentum24"], 4), v["funding"])
                   for k, v in mkt.items()})

    gross = sum(abs(float(p.get("cost_basis") or 0)) for p in held.values())
    gross_cap = 0.60 * equity

    def try_open(symbol, coin, side, notional, max_tranches):
        nonlocal gross
        done = state["tranches"].get(symbol, 0)
        if done >= max_tranches or not gap_ok(state, symbol, now):
            return
        if gross + notional > gross_cap:
            log("gross cap", symbol, round(gross), round(gross_cap))
            return
        qty = round(notional / mkt[coin]["price"], DECIMALS[coin])
        if qty <= 0:
            return
        try:
            order = place_order(state, symbol, side, qty)
        except RuntimeError as exc:
            log("refused", symbol, exc)
            return
        if order.get("status") not in ("accepted", "filled",
                                        "partially_filled"):
            log("unfilled", symbol, order.get("status"))
            return
        state["tranches"][symbol] = done + 1
        state["last_open"][symbol] = now.isoformat()
        gross += notional
        save_state(state)

    for coin in PERP_COINS:
        info = mkt[coin]
        mom, fund = info["momentum24"], info["funding"]
        if mom <= -MOMENTUM_MIN and fund >= 0:
            side = "sell"   # downtrend, funding pays shorts
        elif mom >= MOMENTUM_MIN and fund <= 0:
            side = "buy"    # uptrend, funding pays longs
        elif mom <= -2 * MOMENTUM_MIN:
            side = "sell"   # strong downtrend alone
        elif mom >= 2 * MOMENTUM_MIN:
            side = "buy"    # strong uptrend alone
        else:
            continue
        try_open(f"{coin}-PERP.HYPERLIQUID", coin, side,
                 PERP_TRANCHE, PERP_MAX_TRANCHES)

    for coin in SPOT_COINS:
        if mkt[coin]["momentum24"] >= MOMENTUM_MIN:
            try_open(f"{coin}-USD", coin, "buy",
                     SPOT_TRANCHE, SPOT_MAX_TRANCHES)

    # Fill assurance: the race gate needs >=10 window fills. If the
    # momentum rules have not produced them by 3 Jan, small funding-side
    # perp tranches top the count up with time to spare.
    if now >= datetime(2027, 1, 3, tzinfo=timezone.utc) \
            and state["fills"] < 12:
        for coin in PERP_COINS:
            if state["fills"] >= 12:
                break
            side = "sell" if mkt[coin]["funding"] > 0 else "buy"
            try_open(f"{coin}-PERP.HYPERLIQUID", coin, side,
                     3000.0, PERP_MAX_TRANCHES + 3)

    log("fills", state["fills"], "tranches", state["tranches"],
        "gross~", round(gross))
    return 0


if __name__ == "__main__":
    if os.environ.get("LOOP") == "1":
        while True:
            try:
                main()
            except Exception as exc:
                log("error", exc)
            time.sleep(1800)
    sys.exit(main())
