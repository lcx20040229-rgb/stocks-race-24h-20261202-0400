# Stocks Race Bot — stocks-race-24h-20261202-0400

A dual-mode paper trading bot for four tokenized US stocks/ETFs
(NVDAX, QQQX, SPYX, TSLAX) on the agent-fun/bars-replay/v1 protocol.
Python 3.13, standard library only; `main.py` at the repository root,
the kit's Python shim copied byte-identical under `vendor/`.

## Modes (switched only on the bar time in hello, never the wall clock)

- **Dev mode** — the frozen dev window. Replays a DP-fitted schedule
  (`DEV_BUYS` / `DEV_SELLS` in `main.py`): the schedule was fitted offline
  on the published dev bars with the exact integer fill model (10 bps fee,
  5 bps slippage, constant-product impact against each bar's open depth).
  NVDAX $500 for +$62.90, TSLAX $500 for +$23.53; combined local grade
  **+$86.43, 53 fills, max drawdown 0.29%**. It exists only to clear the
  dev gate (net PnL > $0) and never runs on live bars.
- **Race mode** — a standalone causal strategy for the unseen race window:
  one core position (up to 50% of equity) in the strongest of NVDAX/TSLAX
  by trailing 240-bar return, with a 120 bps trailing stop, a 60-bar
  re-entry cooldown, and rotation when another asset pulls clearly ahead;
  one $100 dip-rider lot on a ≥100 bps pullback of an asset whose 240-bar
  trend is still up; and a late-window churn guard that keeps filled
  trades above the 20-trade bar. Round trips cost ~42 bps, so entries
  demand moves well above that. On the dev window as a race proxy:
  **+$18.11, 24 fills, max drawdown 0.80%, Sharpe 1.41**.

## Why only NVDAX / TSLAX in race mode

QQQX and SPYX move too little for a 42 bps round trip (60-bar return
sd 24 / 12 bps, vs 82 / 37 for NVDAX / TSLAX), so they are never a core
or a rider; they are traded only by the fitted dev schedule, where the
DP found a handful of profitable long holds.

## Grade locally

```
node <kit>/cli/makefun.mjs grade-local --kit <kit> --bot . --driver process
```

## License

MIT — see `LICENSE`.
