# Institutional Alpha Discovery Campaign — Empirical Results & Sealed Holdout (2026-12-08)

> **Pre-registration:** [`docs/research/alpha-campaign-prereg-2026-12-08.md`](./alpha-campaign-prereg-2026-12-08.md) (including Amendment 1 pre-holdout audit corrections).
> **Engine:** [`apps/api/scripts/alpha_discovery_19y.py`](../../apps/api/scripts/alpha_discovery_19y.py) executed on Proxmox VM 160 (`research-worker`, DuckDB 1.5.6 + PyArrow 20.0.0) against SHA-256-verified ZSTD Parquet lakes (`nse-bhavcopy-19y`: `7,992,415` rows, `4,449` ISINs, `4,682` sessions `2008-01-01..2026-11-30`; `nifty200-1m-2022`: `86.1M` bars).
> **Live Trading Lock:** `APPLICATION_MODE=PAPER`, `LIVE_TRADING_ENABLED=false`, `execution_approval_mode=DISABLED`. Passing strategies deploy strictly in **`PAPER`** mode to earn real forward execution proof; backtests alone never authorize live money.

---

## 1. Pre-Holdout Audit & Scientific Integrity Controls

Before opening the sealed holdout (`2025-07-01..2026-11-30`), a line-by-line audit of the initial Track 1 run caught and corrected two defects (documented in Amendment 1):

1. **Strict Unit-NAV After-Fee / After-Tax Accounting:** Monthly returns track mutual-fund unit NAV (`unit_nav = total_nav / fund_units`), changing `fund_units` *only* on external SIP inflows. Every rupee of Upstox delivery brokerage (`₹20`/leg), `0.10%` STT, exchange/SEBI/GST/stamp, `₹21.83` sell DP fee, `10 bps` per-side slippage, and annual April Indian FIFO capital gains tax (`20%` STCG `<= 365d`, `12.5%` LTCG above `₹1,25,000`/FY) reduces `monthly_rets`, `CAGR`, `Sharpe`, `MaxDD`, `DSR`, and `CPCV/PBO`. When April tax exceeds cash on lumpsum accounts, holdings are trimmed pro-rata to fund the tax payment.
2. **Static-Sector Survivorship Leak Disqualification (`P5_SECTOR_ROTATION_15`):** Auditing `P5_SECTOR_ROTATION_15`'s inflated initial `26.01%` CAGR revealed that excluding `UNMAPPED_` symbols filtered 2010–2024 picks to stocks present in today's 2026 `sectors.py` table (survivorship bias). `P5_SECTOR_ROTATION_15` was **disqualified** (`DISQUALIFIED_STATIC_SECTOR_BIAS`) prior to holdout evaluation until a historical point-in-time NSE sector table is sourced. All six remaining Track 1 candidates (`P1`, `P2`, `P3`, `P4`, `P6`, `P7`) are **100% survivorship-free** (every historical PIT Top-200 stock participates; unmapped historical symbols receive unique per-symbol groups so zero PIT stocks are excluded).

---

## 2. Track 1 — 19-Year Survivorship-Free NSE Equity Portfolio Strategies (`2010–2026`)

### 2.1 Selection Window Results (`2010-01-01` – `2025-06-30`, 15.5 Years, 186 Monthly Rebalances, `₹5,00,000` Reference)

**Benchmark (NIFTY 50, Pre-Tax):** CAGR **`10.81%`**, Total Return `+390.61%`, Ann Vol `16.49%`, Sharpe **`0.708`**, Sortino `1.137`, MaxDD **`29.34%`**, Calmar `0.368`.
**CPCV (`N=10` chronological 18m blocks, `k=2` test blocks, `embargo=1`, `45` splits across the 6 survivorship-free variants):**
- Raw Monthly Returns: **`PBO = 0.2889` (`< 0.35`, PASS)**, `0.0%` negative OOS Sharpe splits (`45/45` positive), IS mean monthly Sharpe `0.3112` → OOS mean monthly Sharpe `0.3003` (virtually zero IS-to-OOS degradation!), `mean_is_oos_spearman = +0.2152`.
- Excess-vs-NIFTY Monthly Returns: `PBO = 0.5778`, `oos_mean_sharpe = +0.0786`, `24.4%` negative excess OOS splits (reflecting regime rotation between high-beta momentum and low-vol momentum across bull/bear blocks).

| Variant (App ID) | True After-Tax CAGR | Excess vs NIFTY | Sharpe | MaxDD | Calmar | 2× Cost CAGR | 5y Subperiods Beat (2010-14 / 15-19 / 20-25) | 95% Excess Block CI (%/mo) | DSR (`trials=7`) | `₹50k` Lumpsum CAGR | `₹50k+10k/mo` SIP CAGR | Selection Gate |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- | --- | ---: | ---: | ---: | --- |
| `P1_MOM20_BASE` (`V1_MOM20`) | 16.64% | +5.83% | 0.739 | 40.18% | 0.414 | 14.98% | 1/3 (`-0.95%` / `-0.20%` / `+19.08%`) | `[-0.13%, +1.32%]` | 0.9273 | 10.55% (`-0.26%`) | 15.03% | **FAIL** (DD >35%, 1/3 eras, ₹50k < NIFTY) |
| **`P2_MOMLV20_BASE` (`V2_MOMLV20`)** | **16.81%** | **+6.00%** | **1.071** | **23.74%** | **0.708** | **16.25%** | **3/3** (`+8.35%` / `+6.86%` / `+3.03%`) | **`[+0.01%, +0.89%]`** | **0.9947** | **14.51%** (`+3.70%`) | **15.88%** | **PASS -> HOLDOUT** |
| **`P3_SHARPE_MOM_SECCAP20` (`V3_SHARPE_MOM20`)** | **18.57%** | **+7.76%** | **0.884** | **31.20%** | **0.595** | **17.39%** | **3/3** (`+5.39%` / `+4.19%` / `+13.65%`) | **`[+0.05%, +1.24%]`** | **0.9762** | **12.58%** (`+1.77%`) | **16.58%** | **PASS -> HOLDOUT** |
| `P4_DUAL_SHARPE_MOM20` | 14.95% | +4.14% | 0.893 | 27.23% | 0.549 | 14.01% | 2/3 (`+4.82%` / `-1.74%` / `+9.42%`) | `[-0.27%, +0.92%]` | 0.9813 | 8.06% (`-2.75%`) | 14.33% | **FAIL** (₹50k < NIFTY) |
| `P6_COMPACT_SHARPE_MOM10` | 18.64% | +7.83% | 0.808 | 35.01% | 0.532 | 17.42% | 3/3 (`+4.58%` / `+6.26%` / `+12.55%`) | `[+0.04%, +1.45%]` | 0.9593 | 16.62% (`+5.81%`) | 17.08% | **FAIL** (DD `35.01%` > 35% by 1 bp; gate held strictly) |
| **`P7_COMPACT_MOMLV12` (`V4_COMPACT_MOMLV12`)** | **15.27%** | **+4.46%** | **1.019** | **23.71%** | **0.644** | **14.60%** | **2/3** (`+9.89%` / `+5.54%` / `-1.45%`) | `[-0.14%, +0.79%]` | **0.9929** | **14.58%** (`+3.77%`) | **14.93%** | **PASS -> HOLDOUT** |
| `P5_SECTOR_ROTATION_15` | — | — | — | — | — | — | — | — | — | — | — | **DISQUALIFIED** (static 2026 sector survivorship bias) |

### 2.2 Capital Scaling Matrix (`2010-01-01` – `2025-06-30`, Closing Gap 2)

| Variant | `₹50,000` Lumpsum Final NAV (CAGR / Total Fees) | `₹50k + ₹10k/mo` SIP (`₹19L` in) Final NAV (CAGR) | `₹2,00,000` Lumpsum Final NAV (CAGR) | `₹5,00,000` Lumpsum Final NAV (CAGR / Tax Paid) |
| --- | --- | --- | --- | --- |
| `V3_SHARPE_MOM20` | `₹3.14L` (`12.58%`, fees `₹52.5k`) | **`₹1.15 Cr`** (`16.58%`) | **`₹26.23L`** (`18.06%`) | **`₹70.07L`** (`18.57%`, tax `₹8.92L`) |
| `V2_MOMLV20` | `₹4.08L` (`14.51%`, fees `₹38.9k`) | `₹83.60L` (`15.88%`) | `₹21.64L` (`16.61%`) | `₹55.59L` (`16.81%`, tax `₹5.34L`) |
| **`V4_COMPACT_MOMLV12`** | **`₹4.12L`** (**`14.58%`**, fees **`₹32.5k`** — only `0.69%` drag!) | `₹68.37L` (`14.93%`) | `₹18.44L` (`15.41%`) | `₹45.22L` (`15.27%`, tax `₹4.44L`) |
| `V1_MOM20` (Legacy) | `₹2.37L` (`10.55%` — **trails NIFTY**) | `₹1.12 Cr` (`15.03%`) | `₹18.57L` (`15.46%`) | `₹54.35L` (`16.64%`, tax `₹7.21L`) |

### 2.3 Single Untouched Sealed Holdout (`2025-07-01` – `2026-11-30`, 17 Months, Opened ONCE ONLY)

**Benchmark (NIFTY 50, Holdout):** Total Return **`+1.78%`** (`1.25%` CAGR), Sharpe `0.153`, MaxDD **`14.60%`**.

| Variant (App ID) | Holdout Return (`₹5L`) | Holdout CAGR | Excess CAGR vs NIFTY | Holdout Sharpe | Holdout MaxDD | Holdout Excess 95% Block CI | `₹50k` Lumpsum Holdout Return | Final Verdict |
| --- | ---: | ---: | ---: | ---: | ---: | --- | ---: | --- |
| **`V3_SHARPE_MOM20` (`P3`)** | **`+41.47%`** | **`+27.75%`** | **`+26.50%`** | **`1.291`** | **`13.12%`** | **`[+0.09%, +3.82%]`/mo** | **`+27.92%`** | **`PASS` (VALIDATED)** |
| **`V2_MOMLV20` (`P2`)** | **`+7.66%`** | **`+5.35%`** | **`+4.10%`** | **`0.386`** | **`14.46%`** | `[-0.85%, +1.69%]`/mo | `+0.09%` | **`PASS` (VALIDATED)** |
| **`V4_COMPACT_MOMLV12` (`P7`)** | **`+7.23%`** | **`+5.05%`** | **`+3.80%`** | **`0.391`** | **`11.83%`** | `[-0.95%, +1.55%]`/mo | `-0.03%` | **`PASS` (VALIDATED)** |

- **Data Integrity Audit of `V3_SHARPE_MOM20` (`+41.47%` Holdout):** Verified every holding across all 17 holdout months. Zero split/bonus data artifacts; only 4 single-month holdings exceeded `+35%` (`MTARTECH +73.6%`, `CUPID +52.3% / +49.2%`, `ATHERENERG +36.0%`), all confirmed real NSE rallies. `V3_SHARPE_MOM20` finished positive in `13/17` months and beat NIFTY 50 in `11/17` months. *(Note: FY2026–27 realized/unrealized capital gains tax accrues for April 2027 settlement and is not yet deducted inside the Nov 2026 mark.)*

---

## 3. Track 2 — Wide-Stop (`>= 1.5%`) 1m Intraday Setups at Hardened `8 bps` Slippage (`2022–2025`)

Tested on `nifty200-1m-2022` Parquet (`86.1M` 1m bars, `201` instruments) over `2022-04-01..2025-06-30` with full Upstox NSE intraday charges + **hardened `8 bps` per-side slippage (`16 bps` RT)** and mandatory `>= 1.5%` stop floor (`risk = ₹250`, proving `₹50k` account viability). Matched random-entry control: Long `-0.1582R`, Short `-0.1736R`.

| Intraday Candidate | Trades | Gross Mean R | Cost + 8 bps Slip R | Net Mean R | Block 95% CI | 1.5× Cost Net R | DSR (`trials=3`) | By Year (`2022-23` / `2024` / `2025 H1`) | Holdout State | Verdict |
| --- | ---: | ---: | ---: | ---: | --- | ---: | ---: | --- | --- | --- |
| `I1_GAP_DOWN_VWAP_RECLAIM` | 291 | `-0.0522R` | `0.1444R` | **`-0.1966R`** | `[-0.285, -0.108]` | `-0.2688R` | `0.0000` | `-0.233` / `-0.253` / `-0.059` | **Sealed** | **FAIL** |
| `I2_OPEN_SURGE_FADE_SHORT` | 1,397 | `+0.0612R` | `0.1346R` | **`-0.0734R`** | `[-0.125, -0.023]` | `-0.1407R` | `0.0002` | `-0.055` / `-0.062` / `-0.159` | **Sealed** | **FAIL** |
| `I3_MIDDAY_HIGH_BREAKOUT` | 2,269 | `+0.0655R` | `0.1770R` | **`-0.1115R`** | `[-0.143, -0.081]` | `-0.2001R` | `0.0000` | `-0.106` / `-0.081` / `-0.185` | **Sealed** | **FAIL** |

**Key Lesson:** Even with wide `>= 1.5%` stops, Upstox intraday charges plus realistic `8 bps` per-side slippage consume `0.135R–0.177R` per trade, extinguishing modest `+0.06R` gross intraday edges. Generic technical intraday setups remain retired; intraday paper is restricted strictly to structural/catalyst setups (`gap-fade-vwap-v1` and `results-orb-v1`) collecting forward live-market paper trades.

---

## 4. Production Deployment Actions (PAPER ONLY — Live Locked OFF)

1. **Implemented & Activated in `PAPER` Mode (`portfolio_desk`):** `V3_SHARPE_MOM20` (Flagship Risk-Adjusted Momentum 20, max 4/sector), `V2_MOMLV20` (upgraded to `VALIDATED`), and `V4_COMPACT_MOMLV12` (`₹50k–₹2L` low-DD specialist, 12 stocks, max 2/sector). `V1_MOM20` retained in code for historical compatibility.
2. **Removed Unwanted/Failing Strategies from Active Paper Config:** Removed the 6 proven-FAIL intraday strategies (`orb-retest-default`, `vwap-pullback-default`, `ema-momentum-default`, `rs-pullback-default`, `cpr-breakout-paper`, `sip-momentum-v1`) from `application_settings["paper_strategies"]` (preserving all historical trade rows & revision audit trail) and switched both failing swing strategies (`swing-trend-pullback-v1`, `swing-base-breakout-v1`) to `OFF`.
3. **Live Promotion Requirement:** Live automatic trading remains quadruple-locked **OFF**. Forward paper accumulation (monthly paper fills for Portfolio Desk + `>= 100` forward paper trades for `gap-fade-vwap-v1` / `results-orb-v1`) is required before any real-money authorization.
