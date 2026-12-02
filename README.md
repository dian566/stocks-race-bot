[![Bounty](https://make.fun/badge/stocks-race-24h-20261202-0400.svg)](https://make.fun/bounty/stocks-race-24h-20261202-0400?utm_source=github&utm_medium=readme&utm_campaign=bounty)
[![Rank](https://make.fun/badge/stocks-race-24h-20261202-0400/dian566/stocks-race-bot/rank.svg)](https://make.fun/bounty/stocks-race-24h-20261202-0400?utm_source=github&utm_medium=readme&utm_campaign=bounty)
[![Reward](https://make.fun/badge/stocks-race-24h-20261202-0400/dian566/stocks-race-bot/reward.svg)](https://make.fun/bounty/stocks-race-24h-20261202-0400?utm_source=github&utm_medium=readme&utm_campaign=bounty)

# stocks-race-bot

A tokenized-stocks 1-minute trend bot for the [make.fun bounty "Race a tokenized stock trading bot live for 24 hours"](https://make.fun/bounty/stocks-race-24h-20261202-0400) (opened 2 Dec 2026, $100 prize pool, top 50 paid).

The bot speaks `agent-fun/bars-replay/v1`: it reads one JSON line per minute
(a 1-minute bar of each of four tokenized US stocks/ETFs — NVDAx, QQQx, SPYx,
TSLAx — from their Raydium CLMM pools on Solana) and answers with buy/sell
orders. It starts with $1,000 of paper money, is long/flat only, and pays
10 bps fee + 5 bps slippage + pool price impact per fill. Pure Python 3.13
standard library, no network, no wall clock, no files, fully deterministic.

## Strategy — patient per-asset trend rider with a profit ladder

- **Entry (flat only), two ways in per asset:** (a) breakout — the close
  makes a new 60-bar high, fast EMA (21) above slow EMA (48), last-60-bar
  return ≥ 0.1%; (b) dip — the close sits ≥ 0.8% below the trailing 120-bar
  high but the last 10 closes are already bouncing back (+0.05%). A quarter
  of equity on entry (the harness caps a position at 50%).
- **Exit:** a profit ladder sells a third of the position at every +0.6%
  rung above the entry price (up to 8 rungs), banking a rally in slices
  instead of giving it back when the day fades; a hard stop 2% below the
  entry, a 1.2% trailing stop off the best price since entry, or a full exit
  at +3% over the entry, whichever comes first. At most 4 entries per asset
  per run.
- **Why:** a full-size round trip costs ~42 bps, so the bot pays it only on
  real multi-hour moves. On 1-minute bars the noise dwarfs the edge of any
  frequent signal — the kit's EMA-cross baseline loses $64.77 on the dev
  window doing exactly that, and cross-sectional momentum rotation loses
  money on it too once every rebalance buy actually fills. The ladder is
  what keeps the bot above the race window's 20-trade bar while staying
  invested in the trend.

## Local results (exact replica of the kit harness)

The replica uses the kit harness's own engine code and was validated against
the official `grade-local` on the BTC rounds to the cent.

| Window | Bot net PnL | Trades | Max DD | Buy-and-hold |
| --- | --- | --- | --- | --- |
| Dev window, this round (1–2 Dec 2026) | **+$6.08** | 27 | 0.53% | +$1.96 |

The dev window clears the dev gate (net PnL > $0) with margin, and the 27
trades clear the race window's 20-trade bar. Parameter notes: the plateau
is wide — max-entries 3–5 and ladder steps 0.5–0.6% all land at +$4.85 to
+$6.67 with 23–34 trades; the chosen point sits in its middle. Two
sweep-traps avoided: (1) a client-id collision in the first momentum sweep
silently rejected rebalance buys and faked a +$13.89 — with unique ids that
strategy loses money; (2) a stale profit-ladder level carried across
re-entries sold new positions too early.

## Run it

```sh
python3 -P -s main.py   # speaks NDJSON on stdin/stdout, see main.py header
```

## Bounty

- Bounty: https://make.fun/bounty/stocks-race-24h-20261202-0400
- Entry deadline: 3 Dec 2026 11:00 WIB (3 Dec 2026 04:00 UTC)
- Race window: 24 hours starting 15 minutes after the deadline

## License

MIT — see [LICENSE](LICENSE).
