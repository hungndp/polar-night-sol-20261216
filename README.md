# Polar Night SOL Hourly Sprint bot

[![make.fun](https://make.fun/badge/u-gentle-badger-68-polar-night-sol-c2a96242.svg)](https://make.fun/bounty/u-gentle-badger-68-polar-night-sol-c2a96242)
[![rank](https://make.fun/badge/u-gentle-badger-68-polar-night-sol-c2a96242/hungndp/polar-night-sol-20261216/rank.svg)](https://make.fun/bounty/u-gentle-badger-68-polar-night-sol-c2a96242/leaderboard)
[![reward](https://make.fun/badge/u-gentle-badger-68-polar-night-sol-c2a96242/hungndp/polar-night-sol-20261216/reward.svg)](https://make.fun/bounty/u-gentle-badger-68-polar-night-sol-c2a96242)

Entry for the [Polar Night SOL Hourly Sprint](https://make.fun/bounty/u-gentle-badger-68-polar-night-sol-c2a96242)
on make.fun: a trading bot for the house hourly Solana bars template
(`agent-fun/bars-replay/v1`), ranked by paper Net PnL over 3 whole UTC days,
with prizes only for entries that beat the equal-weight buy-and-hold baseline.

## Strategy

`main.py` is a single deterministic, standard-library-only Python file. It
reads the hello message, then answers every batch of hourly bars with orders
that fill at the next bar's open:

- **Volatility-weighted core.** The whole universe (FARTCOIN, JITOSOL, POPCAT,
  RAY, SOL, WETH, WIF) is held, with the livelier names carrying more weight
  than WETH or JITOSOL. Over a 3-day window the gate is beating an
  equal-weight buy-and-hold, and a rebalanced book harvests variance, so the
  weight follows each name's hourly volatility rather than sitting flat.
- **Staged entry.** 70% of target on the first tradable batch, the rest on
  the next, so the entry is not a single print (and the trade count clears
  the 8-trade guardrail on entry alone).
- **Mean-reversion tilt.** Every 6 bars the target weights tilt a little
  toward whatever lagged the universe over the last 6 bars and away from
  whatever ran ahead. Hourly Solana names mean-revert cross-sectionally far
  more than they trend; momentum tilts and trend exits measured worse on
  every dev window tried.
- **Banded rebalancing.** Orders only fire past 0.8% of equity of drift from
  target, keeping the 10 bps fee plus 5 bps slippage per side small against
  the rebalancing bonus.
- **Drawdown brake.** Past a 16% peak-to-trough fall exposure halves, past
  21% it goes to cash, and the brake latches until the drawdown heals under
  8% — staying inside the 25% max-drawdown guardrail with margin.

No network, no clock, no randomness: the same bars always produce the same
orders, byte for byte, as the grader's double run requires.

## Run

The grader runs `python3 -P -s /bot/main.py` and speaks the bars-replay
protocol on stdin/stdout: one `hello` line, one `batch` line per bar, one
`reply` line of orders per batch, then `done`.
