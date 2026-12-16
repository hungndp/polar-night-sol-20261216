"""Polar Night SOL Hourly Sprint bot (agent-fun/bars-replay/v1).

The hello message names the universe and the caps; every batch then carries
one hourly bar per symbol plus the account, and this bot answers each batch
with the orders it wants filled at the next bar's open.

Strategy, in one paragraph: hold a volatility-weighted core of the whole
universe (the livelier meme names carry more weight than WETH or JITOSOL,
because over a 3-day window the prize gate is beating an equal-weight
buy-and-hold and variance is what a rebalanced book harvests), enter in two
stages (70% on the first tradable batch, the rest on the next) so the entry
is not one print, then every 6 bars tilt the target weights a little toward
whatever lagged the universe over the last 6 bars and away from whatever ran
ahead of it -- hourly Solana names mean-revert cross-sectionally far more
than they trend, and momentum tilts measured worse on every dev window.
Orders only fire when a position sits more than 0.8% of equity away from
its target, which keeps fee drag (10 bps fee + 5 bps slippage a side) small
against the rebalancing bonus. A drawdown brake halves exposure past a 16%
peak-to-trough fall and goes to cash past 21%, keeping the book inside the
25% max-drawdown guardrail with margin instead of ranking below every
compliant entry.

Deterministic, standard library only, no network, no clock, no randomness:
the same bars always produce the same orders, byte for byte.
"""

import json
import sys

# Base target weights. These sit between equal weight and weights
# proportional to each symbol's hourly volatility on the dev window
# (FARTCOIN/POPCAT/RAY/WIF near 1% an hour, SOL/JITOSOL near 0.64%,
# WETH near 0.55%): enough beta to outrun buy-and-hold in an up window,
# not so much concentration that one name decides the result. Every
# weight is under the 25% per-symbol cap in the hello caps.
BASE_WEIGHTS = {
    "FARTCOIN": 0.194,
    "POPCAT": 0.186,
    "WIF": 0.171,
    "RAY": 0.169,
    "SOL": 0.105,
    "WETH": 0.097,
    "JITOSOL": 0.080,
}

STAGE_ONE = 0.70        # fraction of target bought on the first tradable batch
TILT_LOOKBACK = 6       # bars of trailing return the tilt reads
TILT_STRENGTH = 0.30    # weight shift per unit of relative trailing return
TILT_EVERY = 6          # bars between tilt refreshes
MIN_WEIGHT = 0.04
MAX_WEIGHT = 0.24       # a hair under the 25% cap, so drift cannot breach it
BAND = 0.008            # rebalance only past 0.8% of equity of drift
BRAKE_HALF_DD = 0.16    # halve exposure past this drawdown
BRAKE_CASH_DD = 0.21    # go to cash past this drawdown (guardrail is 25%)
BRAKE_RELEASE_DD = 0.08  # a latched brake only releases once drawdown heals to here
MAX_SLIPPAGE_BPS = 10_000  # fills matter more than the print, like buy-and-hold


class Bot:
    """State folded from the hello and each batch, plus the order logic."""

    def __init__(self, hello):
        self.hello = hello
        self.symbols = [s["symbol"] for s in hello["symbols"]]
        self.meta = {s["symbol"]: s for s in hello["symbols"]}
        self.quote_scale = hello["capital"]["quote_scale"]
        self.min_notional = int(hello["fees"]["min_notional_quote_units"])
        self.max_orders = hello["caps"]["max_orders_per_bar"]
        self.warmup_bars = hello.get("warmup_bars", 0)
        # Base weights renormalised over whatever universe the hello names;
        # an unnamed symbol starts from equal weight.
        raw = {s: BASE_WEIGHTS.get(s, 1.0 / max(len(self.symbols), 1))
               for s in self.symbols}
        total = sum(raw.values()) or 1.0
        self.base = {s: w / total for s, w in raw.items()}
        self.closes = {s: [] for s in self.symbols}   # close of every bar seen
        self.latest_close = {}                        # symbol -> last bar close
        self.targets = dict(self.base)                # current target weights
        self.tradable_batches = 0                     # batches we could trade on
        self.peak_equity = int(hello["capital"]["quote_units"])
        self.brake_cap = None                         # latched exposure cap, if any
        self.order_counter = 0

    # -- account helpers -------------------------------------------------
    def position_value(self, symbol, qty):
        """What qty of symbol is worth at its latest bar close, in quote units."""
        close = self.latest_close.get(symbol)
        if close is None or qty == 0:
            return 0
        meta = self.meta[symbol]
        scale = 10 ** (meta["qty_scale"] + meta["price_scale"] - self.quote_scale)
        return qty * close // scale

    def qty_for_value(self, symbol, value):
        """The qty of symbol worth about value quote units at the latest close."""
        close = self.latest_close.get(symbol)
        if not close:
            return 0
        meta = self.meta[symbol]
        scale = 10 ** (meta["qty_scale"] + meta["price_scale"] - self.quote_scale)
        return value * scale // close

    # -- strategy --------------------------------------------------------
    def refresh_tilt(self):
        """Tilt targets toward the last 6 bars' laggards, away from leaders."""
        trailing = {}
        for symbol in self.symbols:
            history = self.closes[symbol]
            if len(history) > TILT_LOOKBACK:
                trailing[symbol] = history[-1] / history[-1 - TILT_LOOKBACK] - 1.0
        if len(trailing) < 2:
            return
        mean = sum(trailing.values()) / len(trailing)
        tilted = {}
        for symbol in self.symbols:
            # A symbol that lagged the mean gets weight added, a leader
            # gets weight taken away: buy the dip, trim the rip.
            shift = -TILT_STRENGTH * (trailing.get(symbol, mean) - mean)
            tilted[symbol] = min(MAX_WEIGHT, max(MIN_WEIGHT, self.base[symbol] + shift))
        total = sum(tilted.values())
        if total > 1.0:
            tilted = {s: w / total for s, w in tilted.items()}
        self.targets = tilted

    def exposure_scale(self, equity):
        """Staged entry first, then the drawdown brake, as one multiplier.

        The brake latches: once a 16% (or 21%) drawdown caps exposure at
        half (or zero), the cap stays until the drawdown heals back under
        8%. Without the latch, equity hovering at the threshold would sell
        and rebuy the same slice every few bars and pay the fee each time;
        with it, the book de-risks once and only re-risks on a real recovery.
        """
        scale = STAGE_ONE if self.tradable_batches == 0 else 1.0
        if self.peak_equity > 0 and self.tradable_batches > 0:
            drawdown = 1.0 - equity / self.peak_equity
            brake = 1.0
            if drawdown > BRAKE_CASH_DD:
                brake = 0.0
            elif drawdown > BRAKE_HALF_DD:
                brake = 0.5
            if brake < 1.0:
                self.brake_cap = brake if self.brake_cap is None else min(
                    self.brake_cap, brake)
            if self.brake_cap is not None and drawdown < BRAKE_RELEASE_DD:
                self.brake_cap = None
            if self.brake_cap is not None:
                scale = min(scale, self.brake_cap)
        return scale

    def orders_for_batch(self, batch):
        """The orders decided on this batch, filled at the next bar's open."""
        for bar in batch["bars"]:
            symbol = bar["symbol"]
            if symbol in self.closes:
                self.closes[symbol].append(int(bar["c"]))
                self.latest_close[symbol] = int(bar["c"])
        account = batch["account"]
        cash = int(account["cash_quote_units"])
        equity = int(account["equity_quote_units"])
        self.peak_equity = max(self.peak_equity, equity)
        if batch["seq"] < self.warmup_bars:
            return []  # orders decided on a warm-up batch are rejected
        if self.tradable_batches > 0 and self.tradable_batches % TILT_EVERY == 0:
            self.refresh_tilt()
        scale = self.exposure_scale(equity)
        # The final window is 3 whole days: 72 hourly bars. In its last
        # few bars a fresh rebalance pays both sides of the fee for almost
        # no time in the position, so stop opening new tilts there; the
        # brake (scale below 1) may still sell. On a longer dev window
        # this simply freezes the book late, which costs nothing scored.
        late = self.tradable_batches >= 68 and scale >= 1.0
        self.tradable_batches += 1
        if equity <= 0 or late:
            return []

        held = {p["symbol"]: int(p["qty"]) for p in account["positions"]}
        target_value = {s: int(self.targets[s] * scale * equity) for s in self.symbols}
        band = int(BAND * equity)
        orders = []

        # Sells first: trim anything sitting above its target by more than
        # the band. Sell proceeds do not fund buys in the same reply, so
        # the buy side below spends only the cash already in the account
        # and any shortfall is picked up on the next batch.
        for symbol in self.symbols:
            qty = held.get(symbol, 0)
            value = self.position_value(symbol, qty)
            excess = value - target_value[symbol]
            if qty > 0 and excess > band and (
                    target_value[symbol] == 0 or excess >= self.min_notional):
                sell_qty = qty if target_value[symbol] == 0 else min(
                    qty, self.qty_for_value(symbol, excess))
                if sell_qty > 0:
                    orders.append(self.make_order("sell", symbol, sell_qty))

        # Buys, largest shortfall first, spending only cash on hand.
        shortfalls = sorted(
            self.symbols,
            key=lambda s: -(target_value[s] - self.position_value(s, held.get(s, 0))))
        for symbol in shortfalls:
            if symbol not in self.latest_close:
                continue  # no bar yet: a buy would be rejected as no_bar
            current = self.position_value(symbol, held.get(symbol, 0))
            need = target_value[symbol] - current
            # Leave headroom under the 25% weight cap: the fill happens at
            # the next bar's open, and a gap up must not turn the buy into
            # a max_weight rejection.
            room = int(MAX_WEIGHT * equity) - current
            if need > band and cash >= self.min_notional and room > 0:
                spend = min(need, cash, room)
                if spend >= self.min_notional:
                    orders.append(self.make_order("buy", symbol, spend))
                    cash -= spend
        return orders[: self.max_orders]

    def make_order(self, side, symbol, amount):
        self.order_counter += 1
        key = "notional_quote_units" if side == "buy" else "qty"
        return {
            "side": side,
            "client_id": "o%d" % self.order_counter,
            "symbol": symbol,
            key: str(amount),
            "max_slippage_bps": MAX_SLIPPAGE_BPS,
        }


def main():
    bot = None
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        kind = msg.get("type")
        if kind == "hello":
            bot = Bot(msg)
        elif kind == "batch" and bot is not None:
            orders = bot.orders_for_batch(msg)
            reply = {"type": "reply", "seq": msg["seq"], "orders": orders}
            out.write(json.dumps(reply, separators=(",", ":")) + "\n")
            out.flush()
        elif kind == "done":
            return


if __name__ == "__main__":
    main()
