"""The numbers that say whether a backtest's average means anything.

Pure functions, standard library only. Every input is a list of per-trade R
multiples (net of charges) unless stated.

* ``summary`` -- count, mean, standard deviation, t-statistic, win rate.
* ``bootstrap_interval`` -- a seeded 95% interval for the mean R
  (``backtest_sweep.bootstrap_interval``, reused).
* ``deflated_sharpe`` -- Bailey and López de Prado's deflated Sharpe ratio:
  the probability that the true per-trade Sharpe ratio is above zero *after*
  accounting for having chosen the best of ``trials`` variants, and for the
  returns' skew and fat tails. The best of forty random strategies has a
  positive Sharpe ratio by construction; this is how far above that
  expectation the chosen one has to be before it counts.
* ``cost_sensitivity`` -- mean R had charges been 1x, 1.5x and 2x.
* ``regime_split`` -- the same summary on days the benchmark rose and days it
  fell, so an edge that exists only in one market is visible as such.

References: D. H. Bailey and M. López de Prado, "The Deflated Sharpe Ratio:
Correcting for Selection Bias, Backtest Overfitting and Non-Normality",
Journal of Portfolio Management 40(5), 2014.
"""

from __future__ import annotations

import itertools
import math
import random
from collections.abc import Iterable, Sequence
from datetime import date
from decimal import Decimal
from statistics import NormalDist

from app.services.backtest_sweep import bootstrap_interval

EULER_GAMMA = 0.5772156649015329
_NORMAL = NormalDist()


def _floats(values: Iterable) -> list[float]:
    return [float(value) for value in values]


def summary(r_values: Iterable) -> dict:
    values = _floats(r_values)
    n = len(values)
    if n == 0:
        return {"trades": 0, "mean_r": None, "stdev_r": None, "t_stat": None, "win_rate": None}
    mean = sum(values) / n
    stdev = math.sqrt(sum((x - mean) ** 2 for x in values) / (n - 1)) if n > 1 else 0.0
    t_stat = mean / (stdev / math.sqrt(n)) if n > 1 and stdev > 0 else None
    return {
        "trades": n,
        "mean_r": round(mean, 4),
        "stdev_r": round(stdev, 4),
        "t_stat": round(t_stat, 3) if t_stat is not None else None,
        "win_rate": round(sum(1 for x in values if x > 0) / n, 4),
        "ci95_mean_r": bootstrap_interval(values),
    }


def _moments(values: list[float]) -> tuple[float, float, float, float]:
    n = len(values)
    mean = sum(values) / n
    variance = sum((x - mean) ** 2 for x in values) / n
    stdev = math.sqrt(variance)
    if stdev == 0:
        return mean, 0.0, 0.0, 3.0
    skew = sum(((x - mean) / stdev) ** 3 for x in values) / n
    kurtosis = sum(((x - mean) / stdev) ** 4 for x in values) / n
    return mean, stdev, skew, kurtosis


def expected_max_sharpe(trials: int, sharpe_variance: float) -> float:
    """The Sharpe ratio the best of ``trials`` skill-less variants is expected to show."""
    if trials <= 1 or sharpe_variance <= 0:
        return 0.0
    first = _NORMAL.inv_cdf(1 - 1 / trials)
    second = _NORMAL.inv_cdf(1 - 1 / (trials * math.e))
    return math.sqrt(sharpe_variance) * ((1 - EULER_GAMMA) * first + EULER_GAMMA * second)


def deflated_sharpe(r_values: Iterable, *, trials: int, sharpe_variance: float | None = None) -> dict:
    """Probability that the true per-trade Sharpe ratio exceeds what the best of ``trials`` would show by luck.

    ``sharpe_variance`` is the variance of the Sharpe ratios across the
    variants tried. Without it, the variance a single Sharpe estimate of this
    length would have under the null (1 / (n - 1)) is used, which is the
    conservative textbook default when the other variants' results are not
    to hand.

    Returns the observed Sharpe ratio, the threshold the selection bias
    implies, and the deflated probability (DSR). A DSR below 0.95 means the
    result cannot be told apart from the luck of choosing the best of many.
    """
    values = _floats(r_values)
    n = len(values)
    if n < 3:
        return {"sharpe": None, "threshold": None, "dsr": None, "trials": trials, "trades": n}
    mean, stdev, skew, kurtosis = _moments(values)
    if stdev == 0:
        return {"sharpe": None, "threshold": None, "dsr": None, "trials": trials, "trades": n}
    sharpe = mean / stdev
    variance = sharpe_variance if sharpe_variance is not None and sharpe_variance > 0 else 1.0 / (n - 1)
    threshold = expected_max_sharpe(max(trials, 1), variance)
    denominator = 1 - skew * sharpe + (kurtosis - 1) / 4 * sharpe**2
    if denominator <= 0:
        return {
            "sharpe": round(sharpe, 4),
            "threshold": round(threshold, 4),
            "dsr": None,
            "trials": trials,
            "trades": n,
        }
    z = (sharpe - threshold) * math.sqrt(n - 1) / math.sqrt(denominator)
    return {
        "sharpe": round(sharpe, 4),
        "threshold": round(threshold, 4),
        "dsr": round(_NORMAL.cdf(z), 4),
        "trials": trials,
        "trades": n,
        "skew": round(skew, 3),
        "kurtosis": round(kurtosis, 3),
    }


def sharpe_variance(variant_r_lists: Iterable[Iterable]) -> float | None:
    """Variance of the per-trade Sharpe ratios across the variants that were tried."""
    sharpes = []
    for values in variant_r_lists:
        floats = _floats(values)
        if len(floats) < 3:
            continue
        mean, stdev, _, _ = _moments(floats)
        if stdev > 0:
            sharpes.append(mean / stdev)
    if len(sharpes) < 2:
        return None
    centre = sum(sharpes) / len(sharpes)
    return sum((s - centre) ** 2 for s in sharpes) / (len(sharpes) - 1)


def cost_sensitivity(trades: Iterable) -> dict:
    """Mean R at 1x, 1.5x and 2x charges, from gross P&L, fees and planned risk."""
    rows = [trade for trade in trades if getattr(trade, "risk_amount", None) and trade.risk_amount > 0]
    if not rows:
        return {"x1": None, "x1_5": None, "x2": None}

    def mean_at(multiplier: Decimal) -> float:
        total = sum(((t.gross_pnl - t.fees_total * multiplier) / t.risk_amount for t in rows), start=Decimal("0"))
        return round(float(total / len(rows)), 4)

    return {"x1": mean_at(Decimal("1")), "x1_5": mean_at(Decimal("1.5")), "x2": mean_at(Decimal("2"))}


def benchmark_day_direction(benchmark_candles: Iterable) -> dict:
    """Session date -> "UP" or "DOWN" by the benchmark's close against its open that day."""
    first: dict = {}
    last: dict = {}
    for candle in benchmark_candles:
        day = candle.session_date
        if day not in first or candle.opened_at < first[day].opened_at:
            first[day] = candle
        if day not in last or candle.opened_at > last[day].opened_at:
            last[day] = candle
    return {day: "UP" if last[day].close >= first[day].open else "DOWN" for day in first}


def regime_split(trades: Iterable, directions: dict) -> dict:
    """The per-trade summary on benchmark-up days and benchmark-down days."""
    buckets: dict[str, list] = {"UP": [], "DOWN": [], "UNKNOWN": []}
    for trade in trades:
        day = date.fromisoformat(str(trade.session_date))
        buckets[directions.get(day, "UNKNOWN")].append(trade.realized_r)
    return {name: summary(values) for name, values in buckets.items() if values}


# --- Phase 6 institutional validation statistics ----------------------------------------


def _percentile(sorted_vals: Sequence[float], q: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return float(sorted_vals[0])
    idx = max(0.0, min(1.0, q)) * (len(sorted_vals) - 1)
    lo = int(math.floor(idx))
    hi = min(len(sorted_vals) - 1, lo + 1)
    frac = idx - lo
    return float(sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac)


def _mid_ranks(values: Sequence[float]) -> list[float]:
    """1-based average ranks (higher value -> higher rank; ties share mean rank)."""
    n = len(values)
    order = sorted(range(n), key=lambda idx: values[idx])
    ranks = [0.0] * n
    i = 0
    while i < n:
        j = i
        while j + 1 < n and values[order[j + 1]] == values[order[i]]:
            j += 1
        avg_rank = (i + 1 + j + 1) / 2.0
        for k in range(i, j + 1):
            ranks[order[k]] = avg_rank
        i = j + 1
    return ranks


def _spearman_corr(xs: Sequence[float], ys: Sequence[float]) -> float | None:
    if len(xs) != len(ys) or len(xs) < 2:
        return None
    rx = _mid_ranks(xs)
    ry = _mid_ranks(ys)
    mx = sum(rx) / len(rx)
    my = sum(ry) / len(ry)
    cov = sum((a - mx) * (b - my) for a, b in zip(rx, ry, strict=True))
    vx = sum((a - mx) ** 2 for a in rx)
    vy = sum((b - my) ** 2 for b in ry)
    if vx <= 0 or vy <= 0:
        return None
    return cov / math.sqrt(vx * vy)


def _sharpe_of(values: Sequence[float]) -> float:
    n = len(values)
    if n < 2:
        return 0.0
    mean = sum(values) / n
    var = sum((x - mean) ** 2 for x in values) / (n - 1)
    sd = math.sqrt(var)
    if sd <= 0:
        return 0.0
    return mean / sd


def cpcv_splits(
    n_groups: int,
    n_test_groups: int,
    *,
    purge_groups: int = 0,
    embargo_groups: int = 0,
) -> list[tuple[tuple[int, ...], tuple[int, ...]]]:
    """Generate all C(n_groups, n_test_groups) Combinatorial Purged CV splits.

    Each returned item is ``(train_group_indices, test_group_indices)``.
    * ``purge_groups`` drops training blocks immediately preceding any test block
      to eliminate label-overlap leakage across boundaries.
    * ``embargo_groups`` drops training blocks immediately following any test block
      to suppress serial autocorrelation leakage.
    """
    if n_groups < 3:
        raise ValueError("CPCV requires at least 3 chronological groups.")
    if not (1 <= n_test_groups < n_groups):
        raise ValueError("n_test_groups must satisfy 1 <= n_test_groups < n_groups.")
    if purge_groups < 0 or embargo_groups < 0:
        raise ValueError("purge_groups and embargo_groups must be non-negative.")

    splits: list[tuple[tuple[int, ...], tuple[int, ...]]] = []
    for test_tuple in itertools.combinations(range(n_groups), n_test_groups):
        test_set = set(test_tuple)
        excluded = set(test_set)
        for t_idx in test_set:
            for offset in range(1, purge_groups + 1):
                if t_idx - offset >= 0:
                    excluded.add(t_idx - offset)
            for offset in range(1, embargo_groups + 1):
                if t_idx + offset < n_groups:
                    excluded.add(t_idx + offset)
        train_tuple = tuple(idx for idx in range(n_groups) if idx not in excluded)
        if train_tuple:
            splits.append((train_tuple, test_tuple))
    return splits


def combinatorial_purged_cv(
    variant_block_returns: Sequence[Sequence[Sequence[float]]],
    *,
    n_test_groups: int = 2,
    purge_groups: int = 0,
    embargo_groups: int = 1,
) -> dict:
    """Combinatorial Purged Cross-Validation (CPCV) & Probability of Backtest Overfitting (PBO).

    ``variant_block_returns[v][g]`` holds the list of realized R-multiples (or periodic
    returns) for variant ``v`` inside chronological block ``g``.

    Across every valid purged/embargoed C(N, k) split:
    1. Pick the in-sample optimal variant ``v*`` by IS Sharpe ratio on ``train`` blocks.
    2. Measure ``v*``'s out-of-sample relative rank ``omega in (0, 1)`` across all
       variants on the ``test`` blocks and its logit ``lambda = ln(omega / (1 - omega))``.
    3. PBO = fraction of splits where ``lambda <= 0`` (the IS winner landed in the
       bottom half out-of-sample).

    Reference: D. H. Bailey, J. M. Borwein, M. López de Prado, Q. J. Zhu,
    "The Probability of Backtest Overfitting", Journal of Computational Finance, 2016.
    """
    n_variants = len(variant_block_returns)
    if n_variants < 2:
        return {"available": False, "reason": "CPCV/PBO requires at least 2 strategy variants."}
    n_groups = len(variant_block_returns[0])
    if n_groups < 4 or any(len(row) != n_groups for row in variant_block_returns):
        return {
            "available": False,
            "reason": "CPCV/PBO requires at least 4 equal chronological groups across all variants.",
        }

    splits = cpcv_splits(
        n_groups,
        min(n_test_groups, n_groups - 2),
        purge_groups=purge_groups,
        embargo_groups=embargo_groups,
    )
    if not splits:
        return {"available": False, "reason": "No valid train/test splits remain after purge/embargo."}

    logits: list[float] = []
    oos_sharpes: list[float] = []
    oos_means: list[float] = []
    is_sharpes: list[float] = []
    spearmans: list[float] = []
    overfit_splits = 0

    for train_blocks, test_blocks in splits:
        split_is_sharpes: list[float] = []
        split_oos_sharpes: list[float] = []
        split_oos_means: list[float] = []
        for variant_blocks in variant_block_returns:
            train_vals = [float(x) for g in train_blocks for x in variant_blocks[g]]
            test_vals = [float(x) for g in test_blocks for x in variant_blocks[g]]
            split_is_sharpes.append(_sharpe_of(train_vals))
            split_oos_sharpes.append(_sharpe_of(test_vals))
            split_oos_means.append(sum(test_vals) / len(test_vals) if test_vals else 0.0)

        best_idx = max(range(n_variants), key=lambda v: (split_is_sharpes[v], -v))
        oos_ranks = _mid_ranks(split_oos_sharpes)
        omega = oos_ranks[best_idx] / (n_variants + 1.0)
        omega = max(1e-6, min(1.0 - 1e-6, omega))
        logit = math.log(omega / (1.0 - omega))

        logits.append(logit)
        is_sharpes.append(split_is_sharpes[best_idx])
        oos_sharpes.append(split_oos_sharpes[best_idx])
        oos_means.append(split_oos_means[best_idx])
        if logit <= 0.0:
            overfit_splits += 1
        rho = _spearman_corr(split_is_sharpes, split_oos_sharpes)
        if rho is not None:
            spearmans.append(rho)

    n_splits = len(splits)
    pbo = overfit_splits / n_splits
    sorted_logits = sorted(logits)
    sorted_oos_sharpes = sorted(oos_sharpes)
    sorted_oos_means = sorted(oos_means)

    # Linear degradation slope: OOS Sharpe vs IS Sharpe across splits
    mean_is = sum(is_sharpes) / n_splits
    mean_oos = sum(oos_sharpes) / n_splits
    var_is = sum((x - mean_is) ** 2 for x in is_sharpes)
    degradation_slope = (
        sum((a - mean_is) * (b - mean_oos) for a, b in zip(is_sharpes, oos_sharpes, strict=True)) / var_is
        if var_is > 1e-12
        else None
    )

    if pbo < 0.25:
        overfit_risk = "LOW"
    elif pbo < 0.50:
        overfit_risk = "MODERATE"
    else:
        overfit_risk = "HIGH"

    return {
        "available": True,
        "variants": n_variants,
        "n_groups": n_groups,
        "n_test_groups": min(n_test_groups, n_groups - 2),
        "purge_groups": purge_groups,
        "embargo_groups": embargo_groups,
        "n_splits": n_splits,
        "pbo": round(pbo, 4),
        "overfit_risk": overfit_risk,
        "median_logit": round(_percentile(sorted_logits, 0.5), 4),
        "mean_logit": round(sum(logits) / n_splits, 4),
        "is_mean_sharpe": round(mean_is, 4),
        "oos_mean_sharpe": round(mean_oos, 4),
        "oos_median_sharpe": round(_percentile(sorted_oos_sharpes, 0.5), 4),
        "oos_pct_negative_sharpe": round(sum(1 for x in oos_sharpes if x <= 0) / n_splits, 4),
        "oos_mean_r": round(sum(oos_means) / n_splits, 4),
        "oos_median_r": round(_percentile(sorted_oos_means, 0.5), 4),
        "oos_pct_negative_r": round(sum(1 for x in oos_means if x <= 0) / n_splits, 4),
        "mean_is_oos_spearman": round(sum(spearmans) / len(spearmans), 4) if spearmans else None,
        "degradation_slope": round(degradation_slope, 4) if degradation_slope is not None else None,
    }


def cpcv_from_variant_trades(
    trades_by_index: dict[int, Sequence],
    sessions: Sequence[date],
    *,
    n_groups: int = 8,
    n_test_groups: int = 2,
    purge_groups: int = 0,
    embargo_groups: int = 1,
) -> dict:
    """Partition chronological sessions into blocks and run CPCV/PBO over variant trades."""
    ordered_sessions = sorted(set(sessions))
    if len(trades_by_index) < 2:
        return {"available": False, "reason": "Fewer than 2 variants in parameter grid."}
    effective_groups = min(n_groups, len(ordered_sessions) // 2)
    if effective_groups < 4:
        return {"available": False, "reason": f"Need at least 8 sessions for CPCV (got {len(ordered_sessions)})."}

    day_to_group: dict[date, int] = {}
    total = len(ordered_sessions)
    for idx, day in enumerate(ordered_sessions):
        grp = min(effective_groups - 1, (idx * effective_groups) // total)
        day_to_group[day] = grp

    matrix: list[list[list[float]]] = []
    for variant_idx in sorted(trades_by_index):
        blocks: list[list[float]] = [[] for _ in range(effective_groups)]
        for trade in trades_by_index[variant_idx]:
            d = trade.session_date if isinstance(trade.session_date, date) else date.fromisoformat(str(trade.session_date))
            grp = day_to_group.get(d)
            if grp is not None:
                blocks[grp].append(float(trade.realized_r))
        matrix.append(blocks)

    return combinatorial_purged_cv(
        matrix,
        n_test_groups=n_test_groups,
        purge_groups=purge_groups,
        embargo_groups=embargo_groups,
    )


def block_bootstrap_interval(
    r_values: Iterable,
    *,
    block_size: int = 5,
    resamples: int = 2000,
    confidence: float = 0.95,
    seed: int = 20261208,
) -> dict:
    """Circular moving-block bootstrap confidence interval for mean R.

    Preserves short-horizon autocorrelation and regime clustering across consecutive
    trades where i.i.d. resampling understates variance.
    """
    values = _floats(r_values)
    n = len(values)
    if n < 2:
        return {"low": None, "high": None, "block_size": block_size, "resamples": resamples, "confidence": confidence}
    b = max(1, min(block_size, n))
    rng = random.Random(seed)
    blocks_needed = math.ceil(n / b)
    means: list[float] = []
    for _ in range(resamples):
        acc = 0.0
        taken = 0
        for _blk in range(blocks_needed):
            start = rng.randrange(n)
            for offset in range(b):
                if taken >= n:
                    break
                acc += values[(start + offset) % n]
                taken += 1
        means.append(acc / n)
    means.sort()
    alpha = (1.0 - confidence) / 2.0
    return {
        "low": round(_percentile(means, alpha), 4),
        "high": round(_percentile(means, 1.0 - alpha), 4),
        "block_size": b,
        "resamples": resamples,
        "confidence": confidence,
    }


def monte_carlo_drawdown(
    r_values: Iterable,
    *,
    risk_per_trade_pct: float = 0.5,
    simulations: int = 2000,
    block_size: int = 1,
    seed: int = 20261208,
) -> dict:
    """Monte Carlo equity-path & drawdown simulation (both fixed-R and compounded % equity)."""
    values = _floats(r_values)
    n = len(values)
    if n == 0:
        return {"available": False, "trades": 0, "risk_per_trade_pct": risk_per_trade_pct}
    b = max(1, min(block_size, n))
    risk_frac = float(risk_per_trade_pct) / 100.0
    rng = random.Random(seed)
    blocks_needed = math.ceil(n / b)

    max_dds_r: list[float] = []
    max_dds_pct: list[float] = []
    terminal_rets_pct: list[float] = []

    for _ in range(simulations):
        cum_r = 0.0
        peak_r = 0.0
        max_dd_r = 0.0

        eq = 1.0
        peak_eq = 1.0
        max_dd_pct = 0.0

        taken = 0
        for _blk in range(blocks_needed):
            start = rng.randrange(n)
            for offset in range(b):
                if taken >= n:
                    break
                r = values[(start + offset) % n]
                taken += 1
                cum_r += r
                if cum_r > peak_r:
                    peak_r = cum_r
                dd_r = peak_r - cum_r
                if dd_r > max_dd_r:
                    max_dd_r = dd_r

                eq = max(0.0, eq * (1.0 + risk_frac * r))
                if eq > peak_eq:
                    peak_eq = eq
                dd_pct = (peak_eq - eq) / peak_eq * 100.0 if peak_eq > 0 else 100.0
                if dd_pct > max_dd_pct:
                    max_dd_pct = dd_pct

        max_dds_r.append(max_dd_r)
        max_dds_pct.append(max_dd_pct)
        terminal_rets_pct.append((eq - 1.0) * 100.0)

    max_dds_r.sort()
    max_dds_pct.sort()
    terminal_rets_pct.sort()
    return {
        "available": True,
        "trades": n,
        "simulations": simulations,
        "block_size": b,
        "risk_per_trade_pct": risk_per_trade_pct,
        "median_max_dd_r": round(_percentile(max_dds_r, 0.50), 2),
        "p95_max_dd_r": round(_percentile(max_dds_r, 0.95), 2),
        "p99_max_dd_r": round(_percentile(max_dds_r, 0.99), 2),
        "median_max_dd_pct": round(_percentile(max_dds_pct, 0.50), 2),
        "p95_max_dd_pct": round(_percentile(max_dds_pct, 0.95), 2),
        "p99_max_dd_pct": round(_percentile(max_dds_pct, 0.99), 2),
        "median_terminal_return_pct": round(_percentile(terminal_rets_pct, 0.50), 2),
        "prob_dd_ge_10pct": round(sum(1 for d in max_dds_pct if d >= 10.0) / simulations, 4),
        "prob_dd_ge_20pct": round(sum(1 for d in max_dds_pct if d >= 20.0) / simulations, 4),
        "prob_positive_terminal": round(sum(1 for r in terminal_rets_pct if r > 0.0) / simulations, 4),
        "risk_of_ruin_50pct": round(sum(1 for d in max_dds_pct if d >= 50.0) / simulations, 4),
    }


def capital_risk_sizing_comparison(
    r_values: Iterable,
    *,
    risk_levels: Sequence[float] = (0.25, 0.50),
    simulations: int = 2000,
    block_size: int = 1,
    seed: int = 20261208,
) -> dict[str, dict]:
    """Compare Monte Carlo drawdown & terminal outcomes across risk-per-trade tiers (Part 12)."""
    vals = _floats(r_values)
    return {
        f"risk_{level:.2f}pct": monte_carlo_drawdown(
            vals,
            risk_per_trade_pct=level,
            simulations=simulations,
            block_size=block_size,
            seed=seed,
        )
        for level in risk_levels
    }


def classify_daily_market_regimes(
    benchmark_daily_bars: Sequence[tuple[date, float, float]],
    *,
    breadth_above_sma200: dict[date, float] | None = None,
) -> dict[date, dict[str, str]]:
    """Classify each trading session into strictly point-in-time Trend, Volatility, Direction & Breadth regimes.

    ``benchmark_daily_bars`` is a chronological sequence of ``(session_date, open, close)``.
    """
    ordered = sorted(benchmark_daily_bars, key=lambda item: item[0])
    closes = [float(c) for _, _, c in ordered]
    regimes: dict[date, dict[str, str]] = {}

    for idx, (day, op, cl) in enumerate(ordered):
        direction = "UP" if cl >= op else "DOWN"

        if idx + 1 >= 200:
            sma50 = sum(closes[idx - 49 : idx + 1]) / 50.0
            sma200 = sum(closes[idx - 199 : idx + 1]) / 200.0
            if cl > sma50 > sma200:
                trend = "BULL_TREND"
            elif cl < sma50 and cl < sma200:
                trend = "BEAR_TREND"
            else:
                trend = "SIDEWAYS"
        elif idx + 1 >= 50:
            sma50 = sum(closes[idx - 49 : idx + 1]) / 50.0
            trend = "BULL_TREND" if cl > sma50 else "BEAR_TREND"
        else:
            trend = "WARMUP"

        if idx >= 20:
            log_rets = [
                math.log(closes[j] / closes[j - 1])
                for j in range(idx - 19, idx + 1)
                if closes[j - 1] > 0 and closes[j] > 0
            ]
            if len(log_rets) >= 10:
                m = sum(log_rets) / len(log_rets)
                sd = math.sqrt(sum((r - m) ** 2 for r in log_rets) / (len(log_rets) - 1))
                ann_vol = sd * math.sqrt(252.0) * 100.0
                if ann_vol < 12.0:
                    vol_label = "LOW_VOL"
                elif ann_vol <= 18.0:
                    vol_label = "NORMAL_VOL"
                else:
                    vol_label = "HIGH_VOL"
            else:
                vol_label = "UNKNOWN"
        else:
            vol_label = "WARMUP"

        entry: dict[str, str] = {"direction": direction, "trend": trend, "volatility": vol_label}
        if breadth_above_sma200 is not None and day in breadth_above_sma200:
            br = breadth_above_sma200[day]
            if br >= 0.60:
                entry["breadth"] = "STRONG_BREADTH"
            elif br >= 0.40:
                entry["breadth"] = "NEUTRAL_BREADTH"
            else:
                entry["breadth"] = "WEAK_BREADTH"
        regimes[day] = entry
    return regimes


def multi_regime_breakdown(trades: Iterable, day_regimes: dict[date, dict[str, str]]) -> dict[str, dict]:
    """Compute per-trade summary statistics sliced across trend, volatility, direction, and breadth regimes."""
    dimensions: dict[str, dict[str, list[float]]] = {
        "trend": {},
        "volatility": {},
        "direction": {},
        "breadth": {},
    }
    for trade in trades:
        raw_day = getattr(trade, "session_date", None)
        if raw_day is None and isinstance(trade, dict):
            raw_day = trade.get("session_date")
        day = raw_day if isinstance(raw_day, date) else date.fromisoformat(str(raw_day))
        r_val = float(trade["realized_r"] if isinstance(trade, dict) else trade.realized_r)
        info = day_regimes.get(day, {})
        for dim in dimensions:
            label = info.get(dim)
            if label:
                dimensions[dim].setdefault(label, []).append(r_val)
    return {
        dim: {label: summary(vals) for label, vals in sorted(buckets.items()) if vals}
        for dim, buckets in dimensions.items()
        if buckets
    }
