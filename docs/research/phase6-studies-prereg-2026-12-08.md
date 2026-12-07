# Phase 6 Quantitative Research Pre-Registration (2026-12-08)

> **Status:** PRE-REGISTERED BEFORE EXECUTION.
> **Live Trading Lock:** `APPLICATION_MODE=PAPER`, `LIVE_TRADING_ENABLED=false`, `execution_approval_mode=DISABLED`. No strategy from this study may be promoted to live without a separate forward-paper phase and explicit operator approval.
> **Sealed Holdout Rule:** Selection period ends `2025-06-30`. Sealed holdout (`2025-07-01` to `2026-11-30`) is NEVER loaded during selection and is opened ONCE ONLY for a candidate that passes EVERY pre-registered selection gate.

---

## 1. Common Data, Universe & Cost Model

- **Data Lake:** Versioned ZSTD Apache Parquet on Proxmox VM 160 (`/mnt/hdd-research/parquet/`), queried via read-only DuckDB (`DuckDBResearchEngine`). Operational NAS PostgreSQL is never touched.
  - `nse-bhavcopy-daily`: Daily NSE EQ bhavcopy (`2022-10-03` to `2026-11-30`, survivorship-free, including subsequently delisted/dropped names).
  - `nifty200-1m-2022` / `liquid-nse-1m-2023`: 1-minute bars used for NIFTY 50 daily benchmark reconstruction and CSV-vs-Parquet benchmarking.
  - Real point-in-time NSE quarterly financial results CSVs (`CF-FR-equities-01-01-2022-to-30-06-2025.csv` for selection; `CF-FR-equities-01-07-2025-to-01-12-2026.csv` and `integrated_filing_financials_2026-12-01.csv` for holdout only).
- **Corporate Actions:** Automated NSE `prevclose` exchange-adjustment detection (`research_corporate_actions.detect_corporate_actions`) plus unadjusted gap anomaly guard (`open/prev_close < 0.72 or > 1.60`) and ISIN-keyed rename continuity.
- **Point-in-Time Universe:** On every trading day `d`, Top-200 (and Top-500 where specified) ranked strictly by trailing 60-session median traded value (`close >= ₹50`, `>= 60` prior sessions) using ONLY bars `<= d`.
- **Chronological Split:**
  - Warmup: `2022-10-03` to `2023-07-31` (200+ sessions for SMA200, 60d RS, 60d PIT liquidity, 20d realized volatility).
  - Selection: **`2023-08-01` to `2025-06-30`**.
  - Sealed Holdout: **`2025-07-01` to `2026-11-30`**.
- **Execution & Costs:**
  - Signal evaluated on day `t` close; entry at day `t+1` open + slippage (`5 bps` PIT Top-200; `15 bps` rank 201–500).
  - Overnight stop gap-through modeled realistically: if `open_d <= stop` (long), exit executes at `open_d - slippage` (not `stop`). Same-day stop-and-target tie-break conservatively assumes stop hits first.
  - Full Upstox NSE Equity Delivery charges: ₹20 brokerage/order, 0.10% STT both sides, 0.00307% NSE+IPFT, 0.0001% SEBI, 18% GST, 0.015% stamp duty (buy), ₹21.83 DP (sell). Reference capital: `₹5,00,000` (with explicit `₹50,000` / `₹2,00,000` / `₹5,00,000` capital-scaling stress).
- **Universal Selection Pass Criteria (ALL required to open Sealed Holdout once):**
  1. `trades >= 60` in selection.
  2. Net mean R `> 0` AND circular moving-block bootstrap 95% CI lower bound `> 0`.
  3. Outperforms matched 5-seed random-entry control (`net_mean_r > control_mean_r` with block-bootstrap CI above control).
  4. Positive at **1.5× transaction cost stress** (`mean_r_1_5x > 0`).
  5. **Deflated Sharpe Ratio (DSR) `>= 0.80`** AND (for multi-variant grids) **CPCV PBO `< 0.50`**.
  6. Positive net expectancy in at least 2 of 3 market trend/vol regimes (not a single-regime artifact).

---

## 2. Study A — RS Swing 2–10 (`rs-swing-2-10-2026-12-08`)

- **Hypothesis:** Liquid NSE PIT Top-200 leaders in primary uptrends (`close > SMA50 > SMA200`) ranking in the top 20% by composite 20-day + 60-day relative strength vs NIFTY 50 generate positive net expectancy over 2–10 trading days when entered on either a controlled short-term pullback or a volume-confirmed breakout retest with ATR/structure stops.
- **Pre-Registered Grid (12 variants):**
  - `setup`: `PULLBACK` (2–4d dip with `close < close[t-1]` or `close <= EMA10 * 1.01`, staying `> SMA50`, reversal bar `close > open`, `traded_value >= 1.1x` 20d median) vs `BREAKOUT_RETEST` (`close >= 0.99 * HH20` on `traded_value >= 1.5x` 20d median).
  - `max_positions`: `3` vs `5`.
  - `max_hold_days`: `5`, `8`, `10`.
- **Risk/Exits:** `stop_dist = max(2.0 * ATR14, 5d_low_dist)` clamped to `[2.5%, 10.0%]`; target `2.5R`; time exit at `max_hold_days` close; 0.50% risk per trade (plus 0.25% vs 0.50% Monte Carlo drawdown comparison).
- **Validation:** CPCV (`N=8` blocks, `k=2` test blocks, 1 embargo -> 28 splits) for PBO, DSR (`trials=12`), 5-seed random-entry control (both trend-filtered and unfiltered PIT Top-200), 1x/1.5x/2x cost stress, ₹50k/₹2L/₹5L capital scaling, multi-regime breakdown.

---

## 3. Study B — Event-Driven Trading (`event-driven-2026-12-08`)

- **Hypothesis:** Point-in-time corporate catalysts (quarterly earnings announcements, abnormal volume breakouts, exchange corporate actions, and sector leadership shifts) create multi-day drift that exceeds NSE delivery costs.
- **5 Pre-Registered Sub-Studies (Bonferroni `trials=5`):**
  - **B1 (`EARNINGS_GAP_CONT_5D`):** Clean results reaction session (disseminated outside market hours, filing lag `<= 75` days), opening gap `>= +2.5%`, bullish reaction close (`close > open`), abnormal traded value `>= 2.0x` 20d median -> enter `t+1` open, `2.0 * ATR14` stop, `2.5R` target, max hold `5` days.
  - **B2 (`RESULTS_RS_5D`):** Clean results reaction session beating NIFTY 50 by `>= +3.0%`, closing in top 30% of day range, traded value `>= 2.0x` 20d median -> enter `t+1` open, `2.0 * ATR14` stop, `2.5R` target, max hold `5` days.
  - **B3 (`ABNORMAL_VOL_BREAKOUT_7D`):** PIT Top-200 non-earnings/general catalyst: `close > 20d_high`, `close > SMA50`, `close > open`, traded value `>= 3.0x` 20d median -> enter `t+1` open, `2.0 * ATR14` stop, `2.5R` target, max hold `7` days.
  - **B4 (`CORP_ACTION_DRIFT_10D`):** Exact NSE split/bonus ex-date (`price_factor >= 1.25`) in PIT Top-500 -> enter `ex_date + 1` open, `2.0 * ATR14` stop, max hold `10` days.
  - **B5 (`SECTOR_ROTATION_10D`):** Using `sectors.py` groups on PIT Top-200, every 10 sessions hold equal-weight top-2 leading sectors (20d sector RS vs NIFTY 50, sector avg `> SMA50`), top-2 stocks per sector (4 positions) vs equal-weight PIT Top-200.

---

## 4. Study C — `gap-fade-vwap-v1` Forward Paper Review (`gap-fade-forward-review-2026-12-08`)

- **Strict Constraints:** No holdout re-optimization (sealed holdout `+0.0087R` on 740 trades is SPENT). `live_orders: false`. `apps/api/scripts/gap_fade_forward.py` MUST remain untouched.
- **Audit Scope:** Verify forward desk ledger (`/opt/sidra/research_data/forward/gap-fade`), real-time scanner paper strategy registration (`gap-fade-vwap-paper`), active Phase 4 cost gate (`12%`) and Phase 5 microstructure gates (`20 bps` spread / `3.0x` depth), and pre-registered 100-trade forward promotion bar (`mean_net_r - 2 * SE > 0`).

---

## 5. Study D — Relative-Value Pairs & Dispersion (`relative-value-pairs-2026-12-08`)

- **Hypothesis:** Do same-sector mean-reverting pairs, sector-neutral relative strength, or index constituent dispersion generate net-positive executable profit after Indian NSE two-leg execution costs, SLBM/futures borrow realism, and hedge risk?
- **3 Pre-Registered Sub-Studies (`trials=3`):**
  - **D1 (`SECTOR_PAIRS_ZSCORE`):** Same-sector pairs (`sectors.py`) in PIT Top-200 with trailing 60d return correlation `>= 0.55`; enter when 60d log-ratio `|z| >= 2.0` (long cheap, short rich), exit `|z| <= 0.5`, stop `|z| >= 3.5` or max hold `10` days.
  - **D2 (`SECTOR_NEUTRAL_RS_10D`):** Every 10 sessions, within every `sectors.py` group with `>= 4` PIT Top-200 members, long top-1 & short bottom-1 by 20d return.
  - **D3 (`DISPERSION_RESIDUAL_5D`):** Every 5 sessions across PIT Top-200, long 5 most negative 5-day NIFTY-residual names and short 5 most positive 5-day residual names.
- **Cost & Borrow Tiers Evaluated Explicitly:**
  1. Gross theoretical spread (0 bps — diagnostic only).
  2. Institutional/F&O/SLBM tier (`40 bps` 2-leg RT transaction + `15 bps` 2-leg slippage + `50 bps/yr` borrow prorated by hold days = ~`55+ bps` RT).
  3. Retail NSE Cash + SLBM tier (`80 bps` 2-leg RT + `20 bps` slippage + `100 bps/yr` borrow = ~`100+ bps` RT) plus explicit feasibility note on SEBI/NSE overnight cash shorting limits.
