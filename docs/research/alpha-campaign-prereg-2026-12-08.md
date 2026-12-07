# Institutional Alpha Discovery Campaign — Pre-Registration (2026-12-08)

> **Status:** PRE-REGISTERED BEFORE EXECUTION.
> **Live Trading Lock:** `APPLICATION_MODE=PAPER`, `LIVE_TRADING_ENABLED=false`, `execution_approval_mode=DISABLED`. No strategy is enabled for live money from backtests alone; passing strategies enter `PAPER` mode for live forward accumulation.
> **Sealed Holdout Discipline:** Selection ends **`2025-06-30`**. Sealed Holdout (`2025-07-01` to `2026-11-30`, 349 sessions) is NEVER loaded during selection and is opened **ONCE ONLY** for candidates passing **ALL** pre-registered selection gates.

---

## 1. Track 1 — 19-Year Survivorship-Free NSE Equity Portfolio Strategies (`2010-01-01` – `2026-11-30`)

### 1.1 Data & Realism
- **Dataset:** Merged 19-year survivorship-free NSE EQ daily bhavcopy (`nse-bhavcopy-19y` in ZSTD Parquet: `2008-01-01` to `2025-06-30` from `/opt/sidra-lab/cm_data/day` + `2025-07-01` to `2026-11-30` from `/opt/sidra/research_data/reference/bhavcopy`) + full NIFTY 50 daily closes (`2008-01-01` to `2026-11-30`).
- **Warmup:** `2008-01-01` to `2009-12-31` (252+ trading days before first selection rebalance).
- **Selection Window:** **`2010-01-01` to `2025-06-30`** (15.5 years, `~3,830` sessions, 186 monthly rebalances across 3 macro regimes: `2010–2014`, `2015–2019`, `2020–Jun 2025`).
- **Sealed Holdout Window:** **`2025-07-01` to `2026-11-30`** (17 months, `349` sessions — untouched during selection).
- **Corporate Actions:** Exact exchange-`prevclose` back-adjustment + gap anomaly guard. Delisted stocks exit at last traded close with slippage.
- **Full Real Indian Costs & Taxes:**
  - Upstox NSE Equity Delivery: `₹20` brokerage/leg, `0.10%` STT both sides, `0.00307%` NSE+IPFT, `0.0001%` SEBI, `18%` GST, `0.015%` stamp (buy), `₹21.83` DP (sell) + **`10 bps` slippage per side**.
  - Full FIFO Capital Gains Tax per financial year: `20%` STCG (`<= 365` days), `12.5%` LTCG above `₹1,25,000`/FY exemption.
  - Safe-harbor cash parking (only where explicitly specified in strategy rules): `LIQUIDBEES` net annualized yield `6.0%` p.a. (`5 bps` switch cost); otherwise idle cash earns `0%`.
- **Capital Tiers Tested:**
  - **Reference Tier:** `₹5,00,000` initial capital + monthly compounding (also evaluated under `₹1,00,000`/mo SIP for direct comparison against `V1_MOM20` Phase A).
  - **Small-Capital Retail Tier (Gap 2):** **`₹50,000`** initial capital (`₹10,000`/mo SIP & standalone `₹50,000` lumpsum) and **`₹2,00,000`** initial capital — verifying exact fixed-fee drag!

### 1.2 Six Pre-Registered Portfolio Candidates (`trials = 6`)
1. **`P1_MOM20_BASE`** (Control Baseline): 12-1m price momentum (`ret(252->21)`), PIT Top-200 (`close >= ₹20`, `>= 230/252` sessions), hold top `20`, keep top `40`, monthly rebalance.
2. **`P2_MOMLV20_BASE`** (Control Baseline): 50/50 percentile rank of 12-1m momentum + low 252d volatility, hold `20`, keep `40`, monthly rebalance.
3. **`P3_SHARPE_MOM_SECCAP20`** (Volatility-Adjusted Momentum + Sector Cap): Ranks PIT Top-200 by **12-1m Risk-Adjusted Momentum** (`MOM_12_1 / vol_252`, Barroso & Santa-Clara 2015), hold `20`, keep `40`, **max `4` stocks per `sectors.py` group** (prevents single-sector blowups like 2018 NBFC or 2024 PSU banks).
4. **`P4_DUAL_SHARPE_MOM20`** (Dual Momentum + Defensive Safe Harbor): Same `P3_SHARPE_MOM_SECCAP20` ranking, plus **point-in-time NIFTY 50 trend filter**: when NIFTY 50 month-end close `< SMA200`, hold `50%` top-10 risk-adjusted low-vol leaders + `50%` `LIQUIDBEES` (`6%` p.a.); when NIFTY `< SMA200` AND PIT Top-200 breadth `< 35%`, shift `100%` to `LIQUIDBEES` until NIFTY reclaims `SMA200` or breadth `>= 45%`.
5. **`P5_SECTOR_ROTATION_15`** (19-Year Validation of Phase 6 B5): Monthly rebalance; ranks `sectors.py` groups (`>= 3` PIT Top-200 members) by composite 6m (`126d`) + 3m (`63d`) sector return (requiring `>= 50%` sector members above SMA100); selects top `5` leading sectors × top `3` stocks per sector by risk-adjusted momentum (`15` stocks, keep top `25` within qualifying sectors).
6. **`P6_COMPACT_SHARPE_MOM10`** (Small-Capital `₹50k–₹2L` Concentrated Core): Same volatility-adjusted momentum (`MOM_12_1 / vol_252`) with **max `2` stocks per sector**, hold `10` stocks, keep top `25` buffer, monthly rebalance — engineered specifically so fixed delivery charges (`₹69`/trade) stay tiny even on a `₹50,000`–`₹2,00,000` account!

### 1.3 Track 1 Selection Pass Criteria (ALL Required to Open Sealed Holdout Once)
1. After-cost, after-tax **CAGR exceeds NIFTY 50 by `>= +3.0%`/yr** over 2010–Jun 2025.
2. **Annualized Sharpe Ratio exceeds NIFTY 50** AND **Max Drawdown `<= 35%`** (preferring `< 28%` for risk-managed variants).
3. Beats NIFTY 50 in **at least 2 of 3 five-year sub-periods** (`2010–14`, `2015–19`, `2020–Jun 2025`), with **positive CAGR in all 3 sub-periods**.
4. Survives **1.5× and 2.0× transaction cost stress** (`CAGR_2x > NIFTY_CAGR + 2.0%`).
5. **Deflated Sharpe Ratio (DSR, `trials=6`) `>= 0.90`** AND **CPCV PBO (`N=10` chronological 18-month blocks, `k=2` test blocks, `embargo=1`, 45 splits) `< 0.35`** AND circular moving-block bootstrap (`block_size=6` months) 95% CI of **excess monthly return vs NIFTY > 0** (or Sharpe excess > 0).
6. Positive excess return verified across **`₹50,000`**, **`₹2,00,000`**, and **`₹5,00,000`** capital tiers (proving retail capital viability!).

---

## 2. Track 2 — High-Stop-Width (`>= 1.5%`) Cost-Filtered Intraday Setups (`nifty200-1m-2022`, `2022–2026`)

### 2.1 Realism & Slippage Hardening (Addressing Phase 5's `+39.14 bps` Live Gap!)
- **Dataset:** `nifty200-1m-2022` ZSTD Parquet (`86.1M` 1-minute bars, `201` instruments) via DuckDB.
- **Selection Window:** **`2022-04-01` to `2025-06-30`** (~800 sessions).
- **Sealed Holdout Window:** **`2025-07-01` to `2026-11-26`** (untouched unless ALL selection gates pass).
- **Hardened Cost Model:** Full Upstox NSE intraday charges (`₹20` cap / `0.03%`, `0.025%` sell STT, exchange, SEBI, GST, stamp) PLUS **hardened `8 bps` per-side slippage (`16 bps` RT — 4× stricter than legacy `2 bps`!)** PLUS mandatory **`>= 1.5%` stop floor** (so cost-to-risk stays `<= 12%` even at `₹50,000`!).
- **Three Pre-Registered Wide-Stop Intraday Candidates (`trials = 3`):**
  1. **`I1_GAP_DOWN_VWAP_RECLAIM`** (LONG): Daily uptrend (`prior_close > SMA50`), opening gap `-2.0%` to `-7.0%`, 15m `RVOL >= 2.0`, enters on 1m close reclaiming above VWAP (`09:30–11:30`), stop below session low with `>= 1.5%` floor, target `2.0R`, square-off `15:05`.
  2. **`I2_OPEN_SURGE_FADE_SHORT`** (SHORT): Stock surges `>= +3.0%` above prior close during `09:30–11:00` on `RVOL >= 2.0`, breaks below VWAP on red 1m bar, stop above session high with `>= 1.5%` floor, target `2.0R`, square-off `15:05`.
  3. **`I3_MIDDAY_HIGH_BREAKOUT`** (LONG): Avoids `09:15–10:15` opening slippage completely! Between `10:30–13:15`, stock trading above VWAP and `>= +1.0%` RS vs NIFTY 50 breaks morning high after `>= 30m` tight range (`< 1.0%`), `>= 2.0×` bar volume, `>= 1.5%` stop floor, target `2.0R`, square-off `15:05`.

### 2.2 Track 2 Selection Pass Criteria (ALL Required to Open Sealed Holdout Once)
1. `trades >= 120` in selection.
2. Net mean R `> +0.05R` at hardened `8 bps` slippage AND circular block-bootstrap (`block_size=5`) 95% CI lower bound `> 0`.
3. Beats matched random-entry baseline (`same stop floor, same universe, same exit time`) by `> +0.03R` with CI > control.
4. Positive at **1.5× cost/slippage stress** (`mean_r_1_5x > 0`).
5. **DSR (`trials=3`) `>= 0.90`** AND positive in at least `2` of `3` calendar years (`2022–23`, `2024`, `2025 H1`).

---

## 3. Amendment 1 — Pre-Holdout Audit Corrections (2026-12-08, Sealed Holdout Still 100% Untouched)

Before the sealed holdout (`2025-07-01` – `2026-11-30`) was ever opened (first run had `passing_selection = []`, `holdout_state = sealed` for all variants), an internal code audit of `apps/api/scripts/alpha_discovery_19y.py` uncovered two simulator defects that MUST be fixed prior to evaluating selection gates or opening the holdout:

1. **Monthly Return Accounting (`unit_nav` fix):** The initial run reset `prev_nav = book.nav(sig_i, px)` *after* subtracting rebalance fees and April FIFO taxes, excluding rebalance costs and capital gains taxes from `monthly_rets` (making `cagr_pct` ~2–3% higher than true `final_nav / initial_capital` and breaking monotonicity under `2×` cost stress). Fixed to strict mutual-fund **unit-NAV accounting** (`fund_units` change *only* on external `monthly_sip` inflows; every rupee of brokerage, STT, DP charges, slippage, and STCG/LTCG tax flows directly into `monthly_rets`, `cagr_pct`, `sharpe`, `max_dd`, `DSR`, and `CPCV`, with pro-rata equity liquidation if April tax exceeds cash).
2. **Static-Sector Survivorship Leak in `P5_SECTOR_ROTATION_15`:** Line 375 skipped `UNMAPPED_` symbols (historical PIT Top-200 stocks absent from today's 2026 `SECTORS` map), accidentally introducing survivorship bias into `P5` only. `P5_SECTOR_ROTATION_15` is **disqualified from survivorship-free selection** until a historical point-in-time NSE sector table is sourced (and flagged as `DISQUALIFIED_STATIC_SECTOR_BIAS`).
3. **Retail-Capital Low-DD Companion (`P7_COMPACT_MOMLV12`, `trials = 7`):** Added one 100% survivorship-free 12-stock variant specifically engineered for `₹50,000`–`₹2,00,000` retail accounts: 50/50 percentile rank of `sharpe_mom` (`MOM_12_1 / vol_252`) and `-vol_252`, hold `12`, keep `25`, max `2` per known sector (unmapped PIT stocks each get a unique key so zero PIT stocks are excluded). DSR multiple-testing penalty is tightened to **`trials = 7`** across all Track 1 candidates.
4. **Clarified Track 1 Selection Gates (applied to the 6 survivorship-free variants `P1, P2, P3, P4, P6, P7`):**
   - True after-cost, after-tax CAGR exceeds NIFTY 50 by `>= +3.0%`/yr (`2010–Jun 2025`).
   - Annualized Sharpe exceeds NIFTY 50 AND Max Drawdown `<= 35%`.
   - Beats NIFTY in `>= 2/3` five-year sub-periods, with positive CAGR in all `3/3`.
   - Survives `2.0×` cost stress (`CAGR_2x > NIFTY_CAGR + 2.0%`, strictly monotonic `CAGR_2x <= CAGR_1x`).
   - **DSR (`trials=7`) `>= 0.90`** AND **CPCV (`N=10, k=2, embargo=1`, 45 splits)**: `oos_pct_negative_sharpe == 0.0` and strict `pbo < 0.35`.
   - Positive after-fee, after-tax excess CAGR over NIFTY across **`₹50,000`**, **`₹2,00,000`**, and **`₹5,00,000`** lumpsum tiers.

