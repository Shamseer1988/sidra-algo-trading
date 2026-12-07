# Cost-Filtered Gap-Up Fade on VWAP Breakdown (`V1_GAP_FADE_VWAP`)

Pre-registered and evaluated on the Research VM (`liquid-nse-1m-2023`, 1,107 NSE EQ ISINs + point-in-time Top-500 NSE bhavcopy) on 7 December 2026.

## Rules

- **Universe:** Top 500 liquid NSE EQ shares (non-ETF) by prior 20-day median turnover >= Rs 20 Cr, prior candle close >= Rs 50, `|gap| < 9.5%`.
- **Pre-Filter (`09:30 IST`):** Overnight gap `(session_open / prev_close - 1)` between `+2.0%` and `+9.5%`, and first-15m relative volume `opening_15m_rvol >= 1.5`.
- **Entry (`09:30–11:00 IST`):** First completed 1-minute candle closing below intraday VWAP; SHORT at next bar open.
- **Stop:** `max(day_high_so_far * 1.001, entry * 1.015)`; skip if stop distance > `5.0%`.
- **Target & Square-off:** `1.5R` limit target, squared off by `15:00` (`15:05` in research run). Max `3` trades/day.
- **Costs:** `14 bps` round-trip (`0.14%` of notional), pessimistic stop-before-target intra-bar resolution.

## Results

| Split | Sessions | Trades | Win% | Gross R | Cost R | Net R (1x) | 1.5x Cost | t-stat | DSR | Max DD |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Selection (`2023-01` – `2025-06`) | 618 | 1,315 | 55.4% | +0.1326R | 0.0580R | **+0.0746R** | +0.0456R | +3.04 | 0.968 | -7.1% |
| Sealed Holdout (`2025-07` – `2026-11`) | 349 | 740 | 51.2% | +0.0663R | 0.0576R | **+0.0087R** | -0.0200R | +0.27 | 0.177 | -9.1% |

- Selection passed every gate (`2023: +0.0626R`, `2024: +0.1018R`, `2025 H1: +0.0308R`; `+0.0167R` even at `2.0x` costs).
- Sealed Holdout beat the random-short control (`-0.0178R`) by `+0.0265R` and stayed positive in both `2025 H2` (`+0.0115R`) and `2026` (`+0.0074R`), but gross edge decayed from `+0.1326R` to `+0.0663R`.

## Verdict: `CONSISTENT` (Paper Only)

Implemented in the application as `gap-fade-vwap-v1` with `live_orders: false`. Requires 100+ forward paper trades with `mean net R - 2 SE > 0` before any live allocation.
