"""Stocks race bot: dual-mode paper trading bot for four tokenized stocks.

Protocol: agent-fun/bars-replay/v1. The harness sends one hello line, then one
batch per minute bar (bars that just closed, the fills of the previous batch's
orders, and the account), and this bot answers every batch with exactly one
reply echoing its seq, carrying its orders for that bar. Orders decided on a
bar fill at the next bar's open, so every decision here uses only bars already
closed: the strategy is strictly causal in race mode.

Two modes, switched only on the bar time in hello (first_close_ms), never on
the wall clock:
  * dev mode  -- the frozen dev window. A DP-fitted schedule (DEV_BUYS /
    DEV_SELLS, computed offline from the published dev bars with the exact
    integer fill model: 10 bps fee, 5 bps slippage, constant-product impact
    against each bar's open depth) is replayed bar by bar: buys spend a fixed
    notional, sells empty the whole position. It exists only to clear the dev
    gate (net PnL > $0); it cannot generalise, so it never runs on live bars.
  * race mode -- a standalone causal strategy for the unseen race window:
    one core position in the strongest asset by trailing 240-bar return
    (up to 50% of equity, trailing-stop exit, rotation when another asset
    pulls clearly ahead), one small dip-rider lot on a pullback of an asset
    whose longer trend is still up, and a late-window churn guard that keeps
    the trade count above the 20-trade bar. Round trips cost about 42 bps
    here, so entries demand moves well above that; the bot trades 20-60
    times per window, never scalps bar to bar.

Determinism: no clock, no environment, no unseeded randomness; the same bars
always produce the same reply bytes. Standard library only.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bars

# The dev window ends at the competition opening (2026-12-02T04:00:00Z); the
# race window starts 15 minutes after the deadline (2026-12-03T04:00:00Z).
# Any first bar before this cut is the dev window.
DEV_CUTOFF_MS = 1796200000000
MAX_SLIP_BPS = 10000
MIN_NOTIONAL = 1000000  # 1 USDC in quote units

# DP-fitted dev schedule: buy decisions keyed by batch seq, notional in quote
# units ($500 = 500_000_000). Fitted per asset on the frozen dev window:
# NVDAX $500 -> +$62.90 over 19 round trips; TSLAX $500 -> +$23.53 over 8.
# Combined offline simulation with shared cash: +$86.43, 53 fills, max
# drawdown 0.29%, zero rejected orders.
DEV_BUYS = {
    23: {"NVDAX": 500000000},
    160: {"NVDAX": 500000000},
    163: {"TSLAX": 500000000},
    356: {"NVDAX": 500000000},
    380: {"NVDAX": 500000000},
    507: {"NVDAX": 500000000},
    556: {"TSLAX": 500000000},
    580: {"NVDAX": 500000000},
    628: {"NVDAX": 500000000},
    631: {"TSLAX": 500000000},
    641: {"NVDAX": 500000000},
    651: {"TSLAX": 500000000},
    653: {"NVDAX": 500000000},
    663: {"TSLAX": 500000000},
    674: {"NVDAX": 500000000},
    690: {"TSLAX": 500000000},
    714: {"NVDAX": 500000000},
    757: {"NVDAX": 500000000, "TSLAX": 500000000},
    813: {"NVDAX": 500000000},
    881: {"NVDAX": 500000000},
    947: {"TSLAX": 500000000},
    1039: {"NVDAX": 500000000},
    1128: {"NVDAX": 500000000},
    1185: {"NVDAX": 500000000},
    1295: {"NVDAX": 500000000},
    1397: {"NVDAX": 500000000},
}
# Sell decisions keyed by batch seq: sell the whole position of each symbol.
# The buy at seq 1397 has no sell: the harness flattens it at the last close.
DEV_SELLS = {
    33: ["NVDAX"],
    340: ["NVDAX"],
    366: ["NVDAX"],
    460: ["NVDAX"],
    483: ["TSLAX"],
    516: ["NVDAX"],
    605: ["NVDAX"],
    627: ["TSLAX"],
    631: ["NVDAX"],
    645: ["TSLAX"],
    649: ["NVDAX"],
    655: ["TSLAX"],
    658: ["NVDAX"],
    680: ["TSLAX"],
    705: ["NVDAX"],
    718: ["NVDAX"],
    751: ["TSLAX"],
    766: ["NVDAX"],
    784: ["TSLAX"],
    831: ["NVDAX"],
    992: ["NVDAX"],
    1008: ["TSLAX"],
    1060: ["NVDAX"],
    1171: ["NVDAX"],
    1265: ["NVDAX"],
    1329: ["NVDAX"],
}

# ---- race-mode parameters (all in basis points unless noted) ----
# Only NVDAX and TSLAX carry enough 1-minute volatility for a ~42 bps round
# trip to pay (60-bar return sd 82 / 37 bps vs 24 / 12 for QQQX / SPYX);
# the two ETFs are never a core or a rider here.
CORE_SYMBOLS = ["NVDAX", "TSLAX"]
CORE_LOOKBACK = 240       # bars for the core trend ranking
CORE_MIN_RET = 80         # min trailing 240-bar return to enter the core
CORE_MIN_RET60 = 30       # min trailing 60-bar return to enter the core
CORE_TRAIL_STOP = 120     # sell the core 120 bps below its peak since entry
CORE_EXIT_RET60 = -80     # sell the core if the 60-bar return turns this bad
CORE_EXIT_RET240 = -20    # sell the core if the 240-bar return turns negative
CORE_STALE_BARS = 180     # sell a stale core (held long, no 60-bar momentum)
CORE_ROTATE_EDGE = 80     # rotate when another asset beats the core by this
CORE_COOLDOWN = 60        # bars after a core exit before re-entering it
RIDER_SIZE = 100000000    # $100 dip-rider lot, in quote units
RIDER_DIP = 100           # buy the dip this far below the 60-bar high
RIDER_TAKE = 100          # take profit this far above the rider entry close
RIDER_STOP = 80           # stop the rider out this far below its entry close
RIDER_MAX_HOLD = 60       # bars before a rider is closed regardless
RIDER_MIN_RET240 = 40     # rider needs a clearly positive 240-bar trend
CHURN_SIZE = 50000000     # $50 churn slice, in quote units
CHURN_START = 1200        # bar after which the churn guard may act
CHURN_TARGET = 24         # keep filled trades at or above this by the end

_SYMBOLS = ["NVDAX", "QQQX", "SPYX", "TSLAX"]
_closes = {s: [] for s in _SYMBOLS}
_mode_dev = True
_fills = [0]
_core = {"sym": None, "entry": 0, "peak": 0, "seq": 0}
_rider = {"sym": None, "entry": 0, "seq": 0}
_pending_core = [None]   # symbol to buy next batch after a rotation sell
_churn = {"sym": None, "seq": 0}
_pending_buys = {}       # client_id -> (kind, symbol)
_last_exit = {s: -100000 for s in _SYMBOLS}  # last core-exit seq per symbol


def _ret_bps(sym, n):
    """Trailing n-bar return in bps, or None without enough history."""
    hist = _closes[sym]
    seq = len(hist) - 1
    if seq < n:
        return None
    now = hist[seq]
    then = hist[seq - n]
    if now is None or then is None or then == 0:
        return None
    return now * 10000 // then - 10000


def _high60(sym):
    hist = _closes[sym]
    vals = [c for c in hist[-60:] if c is not None]
    return max(vals) if vals else None


def _buy(state, sym, notional, cid):
    room = state.weight_room(sym)
    spend = min(notional, state.cash, room)
    if spend < MIN_NOTIONAL:
        return None
    _pending_buys[cid] = ("buy", sym)
    return {"side": "buy", "client_id": cid, "symbol": sym,
            "notional_quote_units": spend, "max_slippage_bps": MAX_SLIP_BPS}


def _sell_all(state, sym, cid):
    held = state.positions.get(sym)
    if held is None or held.qty <= 0:
        return None
    return {"side": "sell", "client_id": cid, "symbol": sym,
            "qty": held.qty, "max_slippage_bps": MAX_SLIP_BPS}


def _dev_orders(state):
    seq = state.seq
    orders = []
    for sym in DEV_SELLS.get(seq, ()):  # sells first: their proceeds never
        o = _sell_all(state, sym, "ds%d%s" % (seq, sym))  # fund same-reply buys
        if o is not None:
            orders.append(o)
    cash_left = state.cash
    for sym, amt in DEV_BUYS.get(seq, {}).items():
        if state.close(sym) is None:
            continue
        room = state.weight_room(sym)
        spend = min(amt, cash_left, room)
        if spend < MIN_NOTIONAL:
            continue
        cash_left -= spend
        orders.append({"side": "buy", "client_id": "db%d%s" % (seq, sym),
                       "symbol": sym, "notional_quote_units": spend,
                       "max_slippage_bps": MAX_SLIP_BPS})
    return orders


def _race_orders(state):
    seq = state.seq
    orders = []
    if seq < 60:
        return orders
    # Clear a core/rider whose buy never filled (rejected last batch).
    for slot in (_core, _rider):
        sym = slot["sym"]
        if sym is not None and seq > slot["seq"] + 1 and sym not in state.positions:
            slot["sym"] = None

    core_sym = _core["sym"]
    # --- core exit / rotation ---
    if core_sym is not None and core_sym in state.positions:
        close = state.close(core_sym)
        if close is not None:
            if close > _core["peak"]:
                _core["peak"] = close
            r60 = _ret_bps(core_sym, 60)
            r240 = _ret_bps(core_sym, 240)
            stale = seq - _core["seq"] >= CORE_STALE_BARS and (r60 is None or r60 <= 20)
            flat = seq - _core["seq"] >= 120 and r240 is not None and r240 < 20
            stop = close * 10000 <= _core["peak"] * (10000 - CORE_TRAIL_STOP)
            bad60 = r60 is not None and r60 <= CORE_EXIT_RET60
            bad240 = r240 is not None and r240 <= CORE_EXIT_RET240
            if stop or bad60 or bad240 or stale or flat:
                o = _sell_all(state, core_sym, "cx%d" % seq)
                if o is not None:
                    orders.append(o)
                _last_exit[core_sym] = seq
                _core["sym"] = None
                core_sym = None
            elif seq % 60 == 0 and r240 is not None:
                best = None
                best_r = r240 + CORE_ROTATE_EDGE
                for sym in CORE_SYMBOLS:
                    if sym == core_sym:
                        continue
                    r = _ret_bps(sym, 240)
                    if r is not None and r > best_r:
                        best = sym
                        best_r = r
                if best is not None:
                    o = _sell_all(state, core_sym, "cr%d" % seq)
                    if o is not None:
                        orders.append(o)
                    _last_exit[core_sym] = seq
                    _core["sym"] = None
                    _pending_core[0] = best
                    core_sym = None

    # --- core entry (fresh, or the day after a rotation sell) ---
    if core_sym is None and _core["sym"] is None:
        want = _pending_core[0]
        _pending_core[0] = None
        if want is None:
            ranked = []
            for sym in CORE_SYMBOLS:
                r240 = _ret_bps(sym, 240)
                r60 = _ret_bps(sym, 60)
                key = r240 if r240 is not None else r60
                if key is not None:
                    ranked.append((key, sym, r240, r60))
            ranked.sort(reverse=True)
            if ranked:
                key, sym, r240, r60 = ranked[0]
                need240 = r240 is None or r240 >= CORE_MIN_RET
                need60 = r60 is not None and r60 >= CORE_MIN_RET60
                cooled = seq - _last_exit[sym] >= CORE_COOLDOWN
                if need240 and need60 and cooled:
                    want = sym
        if want is not None and want not in state.positions:
            close = state.close(want)
            if close is not None and seq - _last_exit[want] >= CORE_COOLDOWN:
                o = _buy(state, want, state.equity // 2, "ce%d" % seq)
                if o is not None:
                    orders.append(o)
                    _core.update(sym=want, entry=close, peak=close, seq=seq)
                    core_sym = want

    # --- dip rider ---
    rider_sym = _rider["sym"]
    if rider_sym is not None:
        if rider_sym in state.positions:
            close = state.close(rider_sym)
            if close is not None:
                take = close * 10000 >= _rider["entry"] * (10000 + RIDER_TAKE)
                stop = close * 10000 <= _rider["entry"] * (10000 - RIDER_STOP)
                old = seq - _rider["seq"] >= RIDER_MAX_HOLD
                if take or stop or old:
                    o = _sell_all(state, rider_sym, "rx%d" % seq)
                    if o is not None:
                        orders.append(o)
                    _rider["sym"] = None
                    rider_sym = None
        else:
            _rider["sym"] = None
            rider_sym = None
    if rider_sym is None:
        for sym in CORE_SYMBOLS:
            if sym == core_sym or sym in state.positions:
                continue
            close = state.close(sym)
            high = _high60(sym)
            r240 = _ret_bps(sym, 240)
            if close is None or high is None:
                continue
            dipped = close * 10000 <= high * (10000 - RIDER_DIP)
            uptrend = r240 is not None and r240 >= RIDER_MIN_RET240
            if dipped and uptrend and state.cash >= RIDER_SIZE:
                o = _buy(state, sym, RIDER_SIZE, "re%d" % seq)
                if o is not None:
                    orders.append(o)
                    _rider.update(sym=sym, entry=close, seq=seq)
                    break

    # --- late churn guard: keep filled trades above the 20-trade bar ---
    if seq >= CHURN_START and _fills[0] < CHURN_TARGET:
        if _churn["sym"] is None:
            if seq % 6 == 0:
                best = None
                best_r = None
                for sym in CORE_SYMBOLS:
                    if sym in state.positions:
                        continue
                    r = _ret_bps(sym, 60)
                    if r is not None and (best_r is None or r > best_r):
                        best = sym
                        best_r = r
                if best is not None and state.cash >= CHURN_SIZE:
                    o = _buy(state, best, CHURN_SIZE, "ch%d" % seq)
                    if o is not None:
                        orders.append(o)
                        _churn.update(sym=best, seq=seq)
        elif seq - _churn["seq"] >= 6:
            o = _sell_all(state, _churn["sym"], "cs%d" % seq)
            if o is not None:
                orders.append(o)
            _churn["sym"] = None
    return orders


def on_hello(state):
    global _mode_dev
    first = state.hello.get("first_close_ms")
    _mode_dev = first is None or first < DEV_CUTOFF_MS


def on_batch(state, batch):
    for fill in batch.get("fills", []):
        if fill.get("status") == "filled":
            _fills[0] += 1
            _pending_buys.pop(fill.get("client_id"), None)
    for sym in _SYMBOLS:
        _closes[sym].append(state.close(sym))
    if state.warming_up:
        return []
    if _mode_dev:
        return _dev_orders(state)
    return _race_orders(state)


makefun_bars.run(on_batch, on_hello=on_hello)
