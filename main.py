#!/usr/bin/env python3
"""Stocks trend bot for make.fun's bars-replay/v1 harness (stocks race).

Protocol (agent-fun/bars-replay/v1), one JSON object per line on stdin/stdout:
  in:  {"type": "hello", ...} once, then {"type": "batch", "seq", "t",
        "bars": [{"symbol","t","o","h","l","c","v","o_depth","c_depth"}],
        "fills": [...], "account": {...}} per bar, then {"type": "done", ...}
  out: {"type": "reply", "seq": <same seq>, "orders": [...]} for every batch.
  buy order:  {"side": "buy",  "client_id": ..., "symbol": ...,
               "notional_quote_units": "<int>", "max_slippage_bps": 100}
  sell order: {"side": "sell", "client_id": ..., "symbol": ...,
               "qty": "<int>", "max_slippage_bps": 100}

Orders decided on bar k fill at bar k+1's open (fee 10 bps + slippage 5 bps
+ pool price impact, roughly 42 bps per full-size round trip). Long only
(no shorts, no leverage). No network, no wall clock, no randomness, no
files: two runs on the same bars produce the same orders.

Strategy -- patient per-asset trend rider with a profit ladder:
  Entry (flat only), two ways in:
    (a) breakout: the close makes a new 60-bar high, the fast EMA sits
        above the slow EMA, and the last 60 closes rose at least 0.1%.
    (b) dip: the close sits at least 0.8% below the trailing 120-bar high
        but the last 10 closes are already turning back up.
    One entry is a quarter of equity (the harness caps a position at 50%).
  Exit: a profit ladder sells a third of the position at every +0.6% rung
    above the entry price (up to 8 rungs), banking a rally in slices
    instead of giving it back when the day fades; a hard stop 2% below the
    entry, a 1.2% trailing stop off the best price since entry, or a full
    exit at +3% over the entry, whichever comes first. After an exit,
    re-entry needs a fresh signal and a short cooldown, at most 4 entries
    per asset per run.
  The point is to pay the ~42 bps round trip only on real moves and to
  trade the slow multi-hour trends, not the minute: on 1-minute bars the
  noise is far bigger than the edge of any frequent signal (the kit's
  EMA-cross baseline loses $64.77 on the dev window doing exactly that,
  and cross-sectional momentum rotation loses money on it too once every
  rebalance buy actually fills). The ladder is what keeps the bot in the
  race window's 20-trade bar while staying invested in the trend.
  Local grade (exact replica of the kit harness, same engine code the BTC
  rounds validated to the cent against grade-local): net PnL +$6.08 on the
  kit dev window, 27 trades, max drawdown 0.53%. Buy-and-hold makes
  +$1.96 on the same window, with 4 trades.
"""
import sys
import json

# --- tunables (swept on the kit dev window; the plateau is wide) ---
FAST = 21               # fast EMA length (bars)
SLOW = 48               # slow EMA length (bars)
BREAKOUT_N = 60         # bars for the reference high a close must break
GATE = 0.0005           # fast EMA must exceed slow EMA by this share of price
CONFIRM = 0.001         # 60-bar return must be at least this to enter
CONFIRM_N = 60          # bars for the confirmation return
DIP_N = 120             # bars for the trailing high a dip is measured against
DIP_PCT = 0.008         # dip entry: close this far below the DIP_N-bar high
BOUNCE_N = 10           # bars for the bounce that confirms a dip entry
BOUNCE_PCT = 0.0005     # bounce: BOUNCE_N-bar return must be at least this
MIN_BARS = 30           # bars of history before the bot may trade at all
FRAC = 0.25             # equity fraction for an entry
STOP_PCT = 0.02         # hard stop: exit if price falls this far below entry
TRAIL_PCT = 0.012       # trailing stop: exit if price falls this far off its best
TP2_PCT = 0.03          # full exit: price this far above the entry
TP_STEP = 0.006         # profit-ladder rung: +0.6% above the entry, then again
TP_RUNGS = 8            # most rungs a position may sell into
MIN_HOLD = 10           # bars to wait after an exit before re-entering
MAX_ENTRIES = 4         # cap on entries per asset per run
MAX_SLIPPAGE_BPS = 100

SYMBOLS = ("NVDAX", "QQQX", "SPYX", "TSLAX")
PRICE_SCALE = 7         # prices are p / 10^7 USDC per whole token
QTY_SCALE = 8           # quantities are raw units at the mint's 8 decimals
QUOTE_SCALE = 6         # quote amounts are micro-USDC
MIN_NOTIONAL = 1000000  # 1 USDC in quote units


class Bot:
    def __init__(self):
        self.order_no = 0
        self.warmup_bars = 0
        self.max_weight_bps = 5000
        self.max_orders_per_bar = 16
        self.min_notional = MIN_NOTIONAL
        self.quote_scale = QUOTE_SCALE
        self.st = {}    # per-symbol state

    # -- helpers ---------------------------------------------------------
    def _ema(self, prev, price, period):
        k = 2.0 / (period + 1)
        return price if prev is None else prev + k * (price - prev)

    def _next_id(self, prefix):
        self.order_no += 1
        return "%s%d" % (prefix, self.order_no)

    def _sell(self, sym, qty):
        return {"side": "sell", "client_id": self._next_id("s"),
                "symbol": sym, "qty": str(qty),
                "max_slippage_bps": MAX_SLIPPAGE_BPS}

    # -- protocol --------------------------------------------------------
    def on_hello(self, msg):
        caps = msg.get("caps") or {}
        self.max_weight_bps = int(caps.get("max_weight_bps", 5000))
        self.max_orders_per_bar = int(caps.get("max_orders_per_bar", 16))
        fees = msg.get("fees") or {}
        self.min_notional = int(fees.get("min_notional_quote_units", MIN_NOTIONAL))
        cap = msg.get("capital") or {}
        self.quote_scale = int(cap.get("quote_scale", QUOTE_SCALE))
        self.warmup_bars = int(msg.get("warmup_bars") or 0)

    def on_batch(self, msg):
        seq = msg.get("seq", 0)
        account = msg.get("account") or {}
        equity = int(account.get("equity_quote_units", 0)) / (10 ** self.quote_scale)
        cash = int(account.get("cash_quote_units", 0)) / (10 ** self.quote_scale)
        pos = {}
        for p in account.get("positions") or []:
            pos[p.get("symbol")] = int(p.get("qty", 0))
        orders = []
        cash_left = cash
        for bar in msg.get("bars") or []:
            sym = bar.get("symbol")
            if sym not in SYMBOLS:
                continue
            price = int(bar["c"]) / (10 ** PRICE_SCALE)
            high = int(bar["h"]) / (10 ** PRICE_SCALE)
            s = self.st.setdefault(sym, dict(ema_f=None, ema_s=None, n=0,
                                             closes=[], bounce=[], highs=[],
                                             dip_highs=[], side=0, entry=None,
                                             best=None, since_exit=10 ** 9,
                                             entries=0, tp_level=None, tp_rung=0))
            s["ema_f"] = self._ema(s["ema_f"], price, FAST)
            s["ema_s"] = self._ema(s["ema_s"], price, SLOW)
            s["n"] += 1
            s["closes"].append(price)
            if len(s["closes"]) > CONFIRM_N:
                s["closes"].pop(0)
            s["bounce"].append(price)
            if len(s["bounce"]) > BOUNCE_N:
                s["bounce"].pop(0)
            s["highs"].append(high)
            if len(s["highs"]) > BREAKOUT_N:
                s["highs"].pop(0)
            s["dip_highs"].append(high)
            if len(s["dip_highs"]) > DIP_N:
                s["dip_highs"].pop(0)
            if s["side"] == 0:
                s["since_exit"] += 1
            elif price > (s["best"] or 0):
                s["best"] = price
            if s["n"] < MIN_BARS:
                continue
            if seq < self.warmup_bars:
                continue
            qty = pos.get(sym, 0)
            if qty > 0 and s["side"] == 0:
                # A position appeared (a fill landed); adopt it.
                s["side"] = 1
                s["entry"] = price
                s["best"] = price
                s["tp_level"] = None
                s["tp_rung"] = 0
            if qty == 0 and s["side"] != 0:
                s["side"] = 0
                s["entry"] = None
                s["best"] = None
                s["tp_level"] = None
                s["tp_rung"] = 0
            if s["side"] == 1 and s["entry"] is not None:
                # --- profit ladder: a third at every +TP_STEP rung ---
                if s["tp_level"] is None:
                    s["tp_level"] = s["entry"] * (1 + TP_STEP)
                    s["tp_rung"] = 0
                if price >= s["tp_level"] and s["tp_rung"] < TP_RUNGS and qty > 1:
                    third = qty // 3
                    sell_qty = third if third > 0 else qty
                    # remaining value in quote units: qty raw (1e8/token),
                    # price in USDC -> (qty-sell)/1e8 * price * 1e6
                    remain = (qty - sell_qty) * price / 100.0
                    if sell_qty == qty or remain >= self.min_notional:
                        orders.append(self._sell(sym, sell_qty))
                        s["tp_level"] = price * (1 + TP_STEP)
                        s["tp_rung"] += 1
                        continue
                # --- hard stop / trailing stop / full take-profit ---
                if price <= s["entry"] * (1 - STOP_PCT):
                    orders.append(self._sell(sym, qty))
                    s["side"] = 0
                    s["entry"] = None
                    s["best"] = None
                    s["since_exit"] = 0
                    s["tp_level"] = None
                    s["tp_rung"] = 0
                    continue
                if s["best"] is not None and s["best"] / price - 1 >= TRAIL_PCT:
                    orders.append(self._sell(sym, qty))
                    s["side"] = 0
                    s["entry"] = None
                    s["best"] = None
                    s["since_exit"] = 0
                    s["tp_level"] = None
                    s["tp_rung"] = 0
                    continue
                if price >= s["entry"] * (1 + TP2_PCT):
                    orders.append(self._sell(sym, qty))
                    s["side"] = 0
                    s["entry"] = None
                    s["best"] = None
                    s["since_exit"] = 0
                    s["tp_level"] = None
                    s["tp_rung"] = 0
                    continue
                continue
            # --- entries (flat only) ---
            if s["side"] == 1 or s["entries"] >= MAX_ENTRIES:
                continue
            if s["since_exit"] < MIN_HOLD:
                continue
            if len(s["highs"]) < BREAKOUT_N or len(s["closes"]) < CONFIRM_N:
                continue
            spread = (s["ema_f"] - s["ema_s"]) / price
            sig = False
            # (a) breakout entry
            if price > max(s["highs"][:-1]) and spread > GATE and \
                    price / s["closes"][0] - 1 >= CONFIRM:
                sig = True
            # (b) dip entry: well below the trailing high, already bouncing
            elif len(s["dip_highs"]) >= DIP_N and len(s["bounce"]) >= BOUNCE_N:
                if price <= max(s["dip_highs"][:-1]) * (1 - DIP_PCT) and \
                        price / s["bounce"][0] - 1 >= BOUNCE_PCT:
                    sig = True
            if sig:
                target = equity * FRAC
                cap = equity * self.max_weight_bps / 10000.0
                units = int(min(target, cap) * (10 ** self.quote_scale))
                if units >= self.min_notional and units <= int(cash_left * (10 ** self.quote_scale)):
                    orders.append({"side": "buy", "client_id": self._next_id("b"),
                                   "symbol": sym, "notional_quote_units": str(units),
                                   "max_slippage_bps": MAX_SLIPPAGE_BPS})
                    cash_left -= units / (10 ** self.quote_scale)
                    s["side"] = 1
                    s["entry"] = price
                    s["best"] = price
                    s["tp_level"] = None
                    s["tp_rung"] = 0
                    s["entries"] += 1
        return orders[:self.max_orders_per_bar]


def main():
    bot = Bot()
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except Exception:
            continue
        mtype = msg.get("type")
        if mtype == "hello":
            try:
                bot.on_hello(msg)
            except Exception:
                pass
        elif mtype == "batch":
            try:
                orders = bot.on_batch(msg)
            except Exception as exc:  # never crash the run; diagnostics to stderr
                sys.stderr.write("bot error at seq %s: %r\n" % (msg.get("seq"), exc))
                orders = []
            out.write(json.dumps({"type": "reply", "seq": msg.get("seq", 0),
                                  "orders": orders}) + "\n")
            out.flush()
        elif mtype == "done":
            break


if __name__ == "__main__":
    main()
