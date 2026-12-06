# Pre-registration: does the NIFTY regime filter help the live intraday strategies? (R1)

Written 6 Dec 2026, before any result exists. Nothing below changes after the run.

## Question

The app has a setting, `regime_filter_enabled` (off today). When it is on, a long is
taken only while NIFTY's regime is BULLISH, a short only while it is BEARISH, and
nothing while NEUTRAL (`strategy_registry.regime_filtered`). Does switching it on
make the two strategies that trade live today better, after costs?

- VWAP Pullback (`vwap-pullback-default`)
- EMA Momentum (`ema-momentum-default`)

## Method

- Engine: the app's own replay (`research_replay.replay_taken`), which evaluates
  through the same strategy code and `regime_filtered` as the scanner. Each strategy
  is replayed as its own account, once with the filter OFF and once ON. Everything
  else is today's stored configuration: strategy settings, trading controls,
  indicator periods and paper execution (fills and charges).
- Data: research dataset `watchlist33-1m-2022` (33 shares, 1-minute, NIFTY 50
  benchmark, Jan 2022 to 26 Nov 2026), on the research VM.
- The filter is a fixed on/off rule with nothing tuned, so there is no selection
  step. The data is still split in two, and the filter must work in both parts:
  - **discovery**: 1 Jan 2022 to 30 Jun 2025
  - **confirmation**: 1 Jul 2025 to 26 Nov 2026
- Net R per trade = (gross P&L − charges × k) / planned risk, at k = 1 and k = 1.5.
  This is the formula `research_statistics.cost_sensitivity` uses.

## Pass rules, per strategy (all must hold)

1. **Enough trades:** with the filter ON, at least 100 trades in discovery and at
   least 30 in confirmation.
2. **Real lift:** mean net R (k = 1) with the filter ON is at least **0.05R above**
   OFF, in discovery and in confirmation.
3. **Profitable, not just less bad:** mean net R with the filter ON is **above zero
   at 1.5× charges**, in discovery and in confirmation.
4. **Consistent:** counting the calendar years in which both ON and OFF have at
   least 10 trades, ON is at least OFF in every such year but one, and there are at
   least 3 such years.

## Verdicts

- **PASS:** all four rules hold. The next step is R2, 2 to 4 weeks of paper forward
  testing. The operator decides whether to switch the setting on; this study changes
  nothing itself.
- **LESS LOSS ONLY:** rules 1, 2 and 4 hold but rule 3 fails. The filter cuts losses,
  but the strategy still loses money with it, so the question becomes the strategy
  itself, not the filter.
- **TOO FEW TRADES:** rule 1 fails, so no conclusion is drawn.
- **FAIL:** anything else.

## Also reported (not part of the verdict)

Trade counts, win rate, the 95% bootstrap interval of mean R, and per-year means.
Also, the share of OFF trades that the filter would have blocked.

## What this study does not do

It reads only. It places no order, changes no setting, and does not touch the live
scanner. It runs on the research VM, outside market hours.

## Amendment A1 (6 Dec 2026, before any result)

At the operator's request, the study covers **every strategy enabled in the app**,
not only the two that trade live. The rules, periods, data and verdicts above are
unchanged and apply to each strategy on its own:

| id | name | live orders today |
|---|---|---|
| `orb-retest-default` | ORB Retest (Default) | no |
| `vwap-pullback-default` | VWAP Pullback | yes |
| `ema-momentum-default` | EMA Momentum | yes |
| `rs-pullback-default` | RS Pullback | no |
| `cpr-breakout-paper` | CPR First-Hour Breakout (paper) | no |
| `baf2fe8c-9d88-44fc-b232-c76be759fd7f` | My Stocks-in-Play Momentum | no |
| `2f76d7d3-9625-4f40-814d-e79a62c872d9` | My Results-day Opening Range Breakout | no |

A strategy that cannot fire in this replay (for example, one needing a results
calendar the dataset does not carry) gets TOO FEW TRADES, by rule 1.

The first run, which covered only the two live strategies, stopped on a technical
error before producing any result. Its multiprocessing workers could not load a
script that had been fed through stdin. No result was seen.

## Amendment A2 (6 Dec 2026, about 11:30 PM IST, before any result of either run)

At the operator's request, the same study also runs on research dataset
`nifty200-1m-2022` (201 shares, same dates). It starts after the watchlist33 run
finishes, so the two runs do not compete for the VM.

The rules, periods, strategies and verdicts are unchanged. The two universes answer
different questions:

- **watchlist33** is the universe the live strategies trade (`live_instruments`). Its
  verdict is the one that bears on a live setting.
- **nifty200** is the universe the paper strategies scan. Its verdict bears on them,
  and it shows whether a watchlist33 result holds in a wider market.

Each dataset gets its own verdict. Neither run overrides the other. A strategy
whose verdicts disagree between the two is reported as disagreeing; nothing is
averaged.
