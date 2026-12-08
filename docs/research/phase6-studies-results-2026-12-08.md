# Phase 6 Quantitative Research Results & Infrastructure Report (2026-12-08)

> **Pre-registration:** `docs/research/phase6-studies-prereg-2026-12-08.md`
> **Execution Host:** Proxmox VM 160 (`research`, 8 vCPU, 10 GiB RAM, `/mnt/hdd-research/parquet`, zero broker credentials, operational NAS PostgreSQL untouched).
> **Live Trading Lock:** `APPLICATION_MODE=PAPER`, `LIVE_TRADING_ENABLED=false`, `execution_approval_mode=DISABLED`, `0` live strategies.

---

## 1. Versioned Apache Parquet Lake & DuckDB Benchmarks

Three core historical datasets (**103,742,839 rows**) were converted into ZSTD-compressed, hive-partitioned Apache Parquet with deterministic SHA-256 `manifest.json` verification on `/mnt/hdd-research/parquet`:

| Dataset | Timeframe | Rows | Instruments | Source gzip CSV | ZSTD Parquet | Ratio | SHA-256 (prefix) | Verified |
| :--- | :--- | ---: | ---: | ---: | ---: | ---: | :--- | :--- |
| `nse-bhavcopy-daily` | `day` (`2022-10-03` – `2026-11-30`) | `2,380,585` | `3,595` ISINs | `72.5 MB` | `47.9 MB` | `1.51×` | `1b1c8f7926ee8364` | PASS (`5/5`) |
| `watchlist33-1m-2022` | `1minute` (`2022-01-03` – `2026-11-26`) | `15,267,748` | `34` | `173.2 MB` | `169.9 MB` | `1.02×` | `fba01e836862b348` | PASS (`59/59`) |
| `nifty200-1m-2022` | `1minute` (`2022-01-03` – `2026-11-26`) | `86,094,506` | `201` | `979.6 MB` | `935.4 MB` | `1.05×` | `113120b1660c4523` | PASS (`59/59`) |

### Measured Read & Analytical Benchmarks (VM 160)

| Benchmark Workload | Rows Scanned | Legacy gzip CSV | DuckDB + Parquet | Speedup | Parity |
| :--- | ---: | ---: | ---: | ---: | :--- |
| Row-fetch (`fetchall` Python tuples): `watchlist33-1m-2022`, 10 stocks, FY 2024 | `832,639` | `2,274.14 ms` | `1,342.01 ms` | **1.69×** | Exact (`rows_match=True`) |
| Row-fetch (`fetchall` Python tuples): `nifty200-1m-2022`, 10 stocks, 18 months | `1,386,386` | `3,798.49 ms` | `2,660.29 ms` | **1.43×** | Exact (`rows_match=True`) |
| Full-universe columnar aggregation (`nifty200-1m-2022`, all `201` instruments, FY 2024 daily OHLCV + VWAP, `46,778` instrument-sessions) | `17,378,154` | `51,568.56 ms` | **`655.33 ms`** | **78.69×** | Exact |

*(Row-fetch materialization into Python tuples is Python-object-allocation bound; columnar SQL aggregation inside DuckDB eliminates per-row Python overhead and yields dramatically higher speedups.)*

---

## 2. Automated Corporate-Actions & Point-in-Time Survivorship Audit

Running `research_corporate_actions.py` across `970` PIT sessions (`2022-12-28` to `2026-11-30`):

- **Survivorship Bias Quantified**:
  - Static current NIFTY 200 list: `200` symbols.
  - True Point-in-Time Top-200 union: **`451` unique symbols** (`460` ISINs) — **`+253` stocks** were liquid Top-200 at the time and later dropped, renamed, or delisted!
  - Mean daily overlap between static NIFTY 200 and PIT Top-200: **`75.09%`** (minimum **`68.0%`** in 2023-Q1). Backtesting on today's static NIFTY 200 misses ~25–32% of historical liquid candidates.
- **Corporate Actions & Symbol Renames Detected**:
  - All NSE EQ corporate actions detected: **`2,233`** (`117` inside PIT Top-200: **`71` exact exchange-`prevclose` adjustments**, `46` suspected unadjusted overnight gap anomalies).
  - Currently recorded in NAS `public.corporate_events`: **`0` rows** (`71` exact PIT Top-200 actions missing from the operational table — directly explaining the unadjusted 2:1 `TECHM` split observed in swing paper).
  - Symbol renames tracked via ISIN continuity: **`29`** in PIT Top-200 (e.g., `ZOMATO -> ETERNAL`, `TATAMOTORS -> TMPV`, `LTIM -> LTM`, `GUJGASLTD -> GUJENERGY`, `ICICIPRULI -> ICICILIFE`).
  - **Bonus Data-Quality Catch**: Detected a synchronized cluster of `prevclose` discrepancies on `2026-02-02` (`prev_date=2026-01-30`) caused by a missing special **Sunday Union Budget Trading Session (`2026-02-01`)** bhavcopy file in `reference/bhavcopy`.

---

## 3. Pre-Registered Research Study Verdicts (Selection: `2023-08-01` – `2025-06-30`)

All 4 studies executed in **58.76 seconds** end-to-end on VM 160 via DuckDB + Parquet.

### Study A — RS Swing 2–10 (`rs-swing-2-10-2026-12-08`) — **VERDICT: `FAIL` (Holdout `SEALED`)**

- **Grid**: 12 pre-registered variants (`PULLBACK` vs `BREAKOUT_RETEST` × `max_positions` 3, 5 × `max_hold_days` 5, 8, 10) on PIT Top-200 with realistic delivery charges & overnight stop-gap execution.
- **Best Selection Variant** (`BREAKOUT_RETEST`, `3` pos, `10d` max hold):
  - `141` trades, gross **`+0.0763R`**, fees `0.0618R` (`₹20,976` on ₹5L), net **`+0.0144R`** (`+₹2,593`, `t = 0.168`, win rate `44.7%`, PF `1.020`, `4` overnight gap-through stops).
  - Circular moving-block 95% CI: **`[-0.1553, +0.1820]`** (includes zero).
  - **DSR (`trials=12`)**: **`0.2017`** (`< 0.80` gate).
  - **1.5× cost stress**: **`-0.0165R`** (`2×`: `-0.0474R`).
  - **CPCV / PBO (`N=8, k=2, embargo=1`, 28 splits)**: **`PBO = 0.3929`** (MODERATE overfit risk), OOS mean Sharpe **`-0.0698`** (`64.3%` of combinatorial OOS splits negative), Spearman IS-vs-OOS rank correlation **`+0.0105`**.
  - **Random-Entry Control (5 seeds)**: Trend-filtered random entries made **`+0.0018R`** (`866` trades); unfiltered PIT Top-200 random entries made **`+0.0255R`** (`874` trades).
  - **Monte Carlo Risk Tiers**: `0.25%` risk -> p95 max DD `6.05%` (`P(DD>=10%) = 0.0%`); `0.50%` risk -> p95 max DD `11.79%` (`P(DD>=10%) = 9.93%`).
- **Capital Scaling Finding (Part 12)**:

| Capital | Trades | Gross Mean R | Cost Drag (R) | Net Mean R | Total Fees | Net P&L |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `₹50,000` | `135` | `+0.0103R` | **`0.3610R`** | **`-0.3507R`** | `₹10,248.58` | `-₹9,843.89` |
| `₹2,00,000` | `141` | `+0.0692R` | `0.1081R` | `-0.0389R` | `₹14,065.02` | `-₹6,245.74` |
| `₹5,00,000` | `141` | `+0.0763R` | `0.0619R` | `+0.0144R` | `₹20,976.06` | `+₹2,592.78` |

> **Key Takeaway:** Fixed NSE delivery charges (`₹40` brokerage + `₹21.83` DP + GST ≈ `₹69`/trade) create an insurmountable **`0.36R` fee drag at ₹50k** for 2–10 day swings, and even at ₹5L the 2–10d RS swing signal does not reliably beat random trend-filtered entries. Sealed holdout was NOT spent.

---

### Study B — Event-Driven Trading (`event-driven-2026-12-08`) — **VERDICT: `FAIL` (Holdout `SEALED`)**

- Loaded **`12,197`** real point-in-time NSE quarterly filings across **`2,040`** matched symbols (`400` late re-filings dropped `> 75d` after quarter end). 5-day random-entry control: **`-0.0541R`** (`2,511` trades).

| Sub-Study | Trades | Gross R | Net R (`1×`) | Net R (`1.5×`) | Block 95% CI | DSR (`5` trials) | Verdict |
| :--- | ---: | ---: | ---: | ---: | :--- | ---: | :--- |
| **B1 — Earnings Gap Cont. (5d)** | `308` | `+0.0259R` | `-0.0292R` | `-0.0567R` | `[-0.1385, +0.0831]` | `0.0014` | `FAIL` |
| **B2 — Results-Day RS (5d)** | `467` | `+0.0100R` | `-0.0457R` | `-0.0735R` | `[-0.1274, +0.0339]` | `0.0000` | `FAIL` |
| **B3 — Abnormal Vol Breakout (7d)** | `354` | `-0.0347R` | `-0.0983R` | `-0.1301R` | `[-0.2237, +0.0400]` | `0.0000` | `FAIL` |
| **B4 — Corporate Action Drift (10d)** | `18` | `-0.0647R` | `-0.1125R` | `-0.1364R` | `[-0.5196, +0.2649]` | `0.1171` | `FAIL` |
| **B5 — Sector Leadership Rotation (10d)** | `186` | **`+0.2331R`** | **`+0.1729R`** | **`+0.1428R`** (`2×`: `+0.1127R`) | `[-0.0404, +0.3783]` | `0.5711` | `FAIL` *(follow-up candidate)* |

> **Scientific Highlight on B5 (`Sector Leadership Rotation 10d`)**: B5 posted `+₹77,055` net on ₹5L (`PF = 1.463`, `54.8%` win rate, positive in ALL 3 trend regimes: `BULL +0.108R`, `SIDEWAYS +0.337R`, `BEAR +0.149R`, and i.i.d. 95% CI `[+0.0229, +0.3223]`). However, our Phase 6 **circular moving-block bootstrap (`block_size=5`)** properly accounted for same-rebalance cross-sectional clustering, widening the 95% CI to `[-0.0404, +0.3783]`, and `DSR = 0.5711 < 0.80`. We strictly honored the pre-registration, kept the sealed holdout **untouched**, and flag Sector Leadership Rotation as the highest-priority candidate for a dedicated 2009–2025 longer-horizon study.

---

### Study C — `gap-fade-vwap-v1` Forward Paper Audit (`gap-fade-forward-review-2026-12-08`) — **CLASSIFICATION: `CONSISTENT – PAPER ONLY` (Holdout `SPENT`)**

- **Hard Invariants Verified**: Sealed holdout (`+0.0087R`, `740` trades) NOT re-optimized; `live_orders = False`; `apps/api/scripts/gap_fade_forward.py` 100% untouched.
- **Current Forward Evidence**:
  - Evening public-data forward desk (`/opt/sidra/research_data/forward/gap-fade`): `1` session processed (`2026-12-04`), **`0` closed trades** (vs `100`-trade pre-registered gate).
  - Real-time scanner paper strategy (`gap-fade-vwap-paper`): registered and enabled post-market `2026-12-07` in Phase 3, protected by Phase 4 (`12%` max cost-to-risk) and Phase 5 (`20 bps` spread / `3.0×` depth) gates; begins live-market paper accumulation on **`2026-12-08`**.
- **Action**: Continue accumulating forward paper trades uninterrupted until `N >= 100` with `mean_net_r - 2 * SE > 0` and verified live/paper slippage parity.

---

### Study D — Relative-Value Pairs & Dispersion (`relative-value-pairs-2026-12-08`) — **VERDICT: `FAIL` (Holdout `SEALED`)**

| Sub-Study | Trades | Avg Hold | Gross Theoretical | Inst. SLBM Net (`55 bps + 50 bps/yr`) | Retail Cash+SLBM Net (`100 bps + 100 bps/yr`) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **D1 — Same-Sector Pairs (`|z|>=2.0`)** | `87` | `8.51d` | **`+66.33 bps`** (`t=2.35`, CI `[+15.0, +125.6]`, `DSR=0.929`) | `+9.64 bps` (`t=0.34`, CI `[-41.7, +68.9]`, `DSR=0.304`) | **`-37.05 bps`** (`t=-1.31`, CI `[-88.4, +22.3]`) |
| **D2 — Sector-Neutral RS (10d)** | `801` | `10.0d` | `-1.21 bps` | `-58.19 bps` (`t=-4.24`) | `-105.18 bps` (`t=-7.66`) |
| **D3 — Index Dispersion Residual (5d)** | `94` | `5.0d` | `-6.60 bps` | `-62.59 bps` (`t=-2.44`) | `-108.58 bps` (`t=-4.24`) |

> **Key Takeaway:** D1 confirms real gross statistical mean-reversion (`+66.3 bps`, `DSR 0.929`) among same-sector NSE peers, but **2-leg execution costs, SLBM borrow scarcity/fees, and Indian retail inability to hold naked overnight cash shorts** completely erase executable profit (`-37.05 bps` retail net). Single-Stock Futures require `₹5L–₹10L` per leg (infeasible at `₹50k–₹5L` capital). Sealed holdout preserved.
