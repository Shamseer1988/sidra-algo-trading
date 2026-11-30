"""setup_study.py decides which setup earns a paper trial, so its arithmetic is pinned here.

What matters most, and is tested first:
  * it can never reach the live system -- it imports nothing from ``app``;
  * the sealed holdout stays sealed, and a bar past ``--to`` is never loaded;
  * no setup looks at a bar after the one it enters on (a lookahead would
    manufacture exactly the edge the study is meant to find or refuse);
  * the cost model is the account's, to the paisa.
"""

import ast
import gzip
import json
import math
import random
import sys
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

import setup_study as ss  # noqa: E402

# ---------------------------------------------------------------- helpers


def make_day(token: str, session: date, closes: list[float], volume: float = 1000.0, spread: float = 0.001) -> ss.Day:
    day = ss.Day.empty(token, session)
    prev = closes[0]
    for i, c in enumerate(closes):
        o = prev
        h = max(o, c) * (1 + spread)
        low = min(o, c) * (1 - spread)
        day.put(i, o, h, low, c, volume)
        prev = c
    return day


def flat_day(token: str, session: date, price: float = 100.0, volume: float = 1000.0) -> ss.Day:
    return make_day(token, session, [price] * ss.BARS_PER_SESSION, volume, spread=0.0005)


def walk(rng: random.Random, start: float, n: int, vol: float = 0.0008) -> list[float]:
    out, p = [], start
    for _ in range(n):
        p *= 1 + rng.gauss(0, vol)
        out.append(p)
    return out


# ---------------------------------------------------------------- isolation


def test_the_script_imports_nothing_from_the_application():
    tree = ast.parse((SCRIPTS / "setup_study.py").read_text())
    modules = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            modules.add(node.module or "")
    assert not [m for m in modules if m == "app" or m.startswith("app.")], modules


def test_no_database_url_is_ever_printed():
    source = (SCRIPTS / "setup_study.py").read_text()
    assert "print(args.database_url" not in source
    assert "{args.database_url" not in source
    assert "{url" not in source and "{dsn" not in source


# ---------------------------------------------------------------- costs


@pytest.mark.parametrize("value", [10_000, 30_000, 100_000])
def test_cost_model_matches_the_application_charge_schedule(value):
    from app.services.charges import intraday_round_trip
    from app.services.paper_execution import PaperExecutionControls

    expected = float(intraday_round_trip(PaperExecutionControls(), Decimal(value)).total)
    assert ss.round_trip_charges(value, value) == pytest.approx(expected, abs=0.02)


def test_cost_in_r_is_cost_over_stop_distance():
    params = ss.Params(risk_rupees=250, slippage_bps=2)
    frac = ss.cost_fraction(1, 100.0, 100.0, 0.008, params)
    # about 10.6 bps of charges (brokerage is 0.03% a leg below the cap) plus 4 bps of slippage:
    # the ~14 bps round trip measured from live fills on 29 Nov 2026
    assert 0.0013 < frac < 0.0016
    # the same trade with a stop twice as wide costs about half as much in R
    assert frac / 0.008 == pytest.approx(2 * ss.cost_fraction(1, 100.0, 100.0, 0.016, params) / 0.016, rel=0.1)


# ---------------------------------------------------------------- holdout


def test_to_inside_the_holdout_is_refused(tmp_path):
    assert ss.main(["--data-dir", str(tmp_path), "--to", "2025-07-01"]) == 2


def write_month(root: Path, token_dir: str, days: list[ss.Day]) -> None:
    folder = root / token_dir
    folder.mkdir(parents=True, exist_ok=True)
    by_month: dict[tuple[int, int], list[ss.Day]] = {}
    for d in days:
        by_month.setdefault((d.session.year, d.session.month), []).append(d)
    for (y, m), group in by_month.items():
        with gzip.open(folder / f"{y:04d}-{m:02d}.csv.gz", "wt") as handle:
            handle.write("at,open,high,low,close,volume\n")
            for d in group:
                for i in range(ss.BARS_PER_SESSION):
                    if math.isnan(d.c[i]):
                        continue
                    minute = ss.SESSION_OPEN_MINUTE + i
                    at = datetime(
                        d.session.year, d.session.month, d.session.day, minute // 60, minute % 60, tzinfo=ss.IST
                    )
                    handle.write(f"{at.isoformat()},{d.o[i]},{d.h[i]},{d.low[i]},{d.c[i]},{d.v[i]}\n")


def test_loader_never_returns_a_bar_after_to(tmp_path):
    days = [flat_day("NSE_EQ|X", date(2025, 6, 30)), flat_day("NSE_EQ|X", date(2025, 7, 1))]
    write_month(tmp_path, "NSE_EQ_X", days)
    data = ss.load_csv(tmp_path, date(2025, 6, 1), date(2025, 6, 30))
    assert [d.session for d in data["NSE_EQ|X"]] == [date(2025, 6, 30)]


def test_directory_names_map_to_instrument_tokens():
    assert ss.dir_to_token("NSE_EQ_INE002A01018") == "NSE_EQ|INE002A01018"
    assert ss.dir_to_token("NSE_INDEX_Nifty_50") == ss.NIFTY_TOKEN


def test_a_short_day_is_dropped():
    day = ss.Day.empty("NSE_EQ|X", date(2024, 1, 2))
    for i in range(100):
        day.put(i, 1, 1, 1, 1, 1)
    assert day.bars == 100 < ss.MIN_BARS_FOR_A_DAY


# ---------------------------------------------------------------- exits


SESSION = date(2024, 3, 1)
P = ss.Params()


def test_stop_is_hit_at_the_stop_price():
    closes = [100.0] * 20 + [99.0] * 355
    day = make_day("T", SESSION, closes, spread=0.0)
    fill = ss.simulate_exit(day, 15, 1, 100.0, 0.008, 0.02, "2R", P)
    assert fill.reason == "STOP" and fill.exit_price == pytest.approx(99.2)


def test_a_gap_through_the_stop_fills_at_the_open_not_the_stop():
    day = flat_day("T", SESSION)
    day.o[30], day.h[30], day.low[30], day.c[30] = 97.0, 97.5, 96.5, 97.0
    fill = ss.simulate_exit(day, 15, 1, 100.0, 0.008, 0.02, "2R", P)
    assert fill.reason == "STOP" and fill.exit_price == 97.0


def test_target_at_two_r():
    closes = [100.0] * 20 + [101.0] * 20 + [102.0] * 335
    day = make_day("T", SESSION, closes, spread=0.0)
    fill = ss.simulate_exit(day, 15, 1, 100.0, 0.008, 0.02, "2R", P)
    assert fill.reason == "TARGET" and fill.exit_price == pytest.approx(101.6)


def test_a_bar_touching_both_counts_as_the_stop():
    day = flat_day("T", SESSION)
    day.h[40], day.low[40] = 102.0, 98.0
    fill = ss.simulate_exit(day, 15, 1, 100.0, 0.008, 0.02, "2R", P)
    assert fill.reason == "STOP"


def test_short_side_mirrors():
    closes = [100.0] * 20 + [98.0] * 355
    day = make_day("T", SESSION, closes, spread=0.0)
    fill = ss.simulate_exit(day, 15, -1, 100.0, 0.008, 0.02, "2R", P)
    assert fill.reason == "TARGET" and fill.exit_price == pytest.approx(98.4)


def test_hold_to_close_squares_off_at_1459():
    day = flat_day("T", SESSION)
    day.c[ss.IDX_SQUARE_OFF] = 100.3
    day.c[ss.IDX_SQUARE_OFF + 5] = 105.0  # after 15:00: must not be used
    fill = ss.simulate_exit(day, 15, 1, 100.0, 0.008, 0.02, "CLOSE", P)
    assert fill.reason == "SQUARE_OFF" and fill.exit_idx == ss.IDX_SQUARE_OFF and fill.exit_price == 100.3


def test_time_stop_leaves_after_thirty_minutes():
    day = flat_day("T", SESSION)
    fill = ss.simulate_exit(day, 15, 1, 100.0, 0.008, 0.02, "TIME30", P)
    assert fill.reason == "TIME" and fill.exit_idx == 15 + 29


def test_atr_target_uses_half_the_daily_atr():
    closes = [100.0] * 20 + [101.1] * 355
    day = make_day("T", SESSION, closes, spread=0.0)
    fill = ss.simulate_exit(day, 15, 1, 100.0, 0.008, 0.02, "ATR", P)
    assert fill.reason == "TARGET" and fill.exit_price == pytest.approx(101.0)  # 0.5 x 2% ATR from 100


# ---------------------------------------------------------------- features and setups


def history(token: str, n: int, start: date, price: float = 100.0, volume: float = 1000.0) -> list[ss.Day]:
    rng = random.Random(7)
    days, d, p = [], start, price
    while len(days) < n:
        if d.weekday() < 5:
            closes = walk(rng, p, ss.BARS_PER_SESSION)
            days.append(make_day(token, d, closes, volume))
            p = closes[-1]
        d += timedelta(days=1)
    return days


def test_features_use_only_prior_sessions():
    days = history("T", 30, date(2024, 1, 1))
    before = ss.compute_features(days, P)[days[-1].session]
    days[-1].h[200] = 10_000.0  # today's range must not move today's ATR
    after = ss.compute_features(days, P)[days[-1].session]
    assert before.atr_pct == after.atr_pct and before.prev_close == after.prev_close


def gap_day(prev_close: float, gap: float, session: date, volume: float = 5000.0) -> ss.Day:
    start = prev_close * (1 + gap)
    rng = random.Random(3)
    closes = [start * (1 + 0.0004 * i) for i in range(15)] + walk(rng, start * 1.006, ss.BARS_PER_SESSION - 15)
    return make_day("T", session, closes, volume)


def test_gap_rvol_fires_on_a_gap_with_volume_and_not_without():
    days = history("T", 25, date(2024, 1, 1))
    prev = days[-1].last_close()
    today = gap_day(prev, 0.02, date(2024, 2, 15))
    feats = ss.compute_features(days + [today], P)[today.session]
    events = ss.detect_gap_rvol(today, feats, "T", P)
    assert len(events) == 1 and events[0].side == 1 and events[0].entry_idx == ss.IDX_0930
    quiet = gap_day(prev, 0.02, date(2024, 2, 15), volume=1000.0)
    feats = ss.compute_features(days + [quiet], P)[quiet.session]
    assert ss.detect_gap_rvol(quiet, feats, "T", P) == []


def scramble_after(day: ss.Day, index: int, seed: int) -> ss.Day:
    rng = random.Random(seed)
    copy = ss.Day.empty(day.token, day.session)
    for i in range(ss.BARS_PER_SESSION):
        o, h, low, c, v = day.o[i], day.h[i], day.low[i], day.c[i], day.v[i]
        if i >= index and not math.isnan(c):
            c = c * (1 + rng.uniform(-0.03, 0.03))
            o = c
            h, low = c * 1.01, c * 0.99
            v = v * rng.uniform(0.1, 10)
        copy.put(i, o, h, low, c, v)
    return copy


@pytest.mark.parametrize("seed", range(8))
def test_no_single_share_setup_reads_a_bar_after_its_entry(seed):
    rng = random.Random(seed)
    days = history("T", 25, date(2024, 1, 1))
    prev = days[-1].last_close()
    session = date(2024, 2, 15)
    today = gap_day(prev, rng.choice([0.02, -0.02, 0.005]), session, volume=rng.choice([1000.0, 5000.0]))
    nifty = make_day(ss.NIFTY_TOKEN, session, walk(rng, 20_000, ss.BARS_PER_SESSION, 0.0003))
    feats = ss.compute_features(days + [today], P)[session]
    detectors = [
        lambda d: ss.detect_gap_rvol(d, feats, "T", P),
        lambda d: ss.detect_orb_rvol(d, feats, "T", P),
        lambda d: ss.detect_rs_pullback(d, feats, nifty, "T", P),
    ]
    for detect in detectors:
        events = detect(today)
        for e in events:
            # change everything from the entry bar's close onwards; the decision must not move
            altered = scramble_after(today, e.entry_idx + 1, seed)
            altered.o[e.entry_idx] = today.o[e.entry_idx]
            again = detect(altered)
            assert [(x.entry_idx, x.side, x.stop_pct) for x in again] == [(e.entry_idx, e.side, e.stop_pct)]
        # and a day that did not fire must not fire because of the future either
        if not events:
            assert detect(scramble_after(today, ss.IDX_1130 + 2, seed)) == []


def test_sector_leader_picks_the_strongest_share_of_the_strongest_sector():
    session = date(2024, 2, 15)
    universe = {"A1": ("A1", "Metals"), "A2": ("A2", "Metals"), "B1": ("B1", "IT"), "B2": ("B2", "IT")}
    rising = [100 * (1 + 0.0002 * i) for i in range(ss.BARS_PER_SESSION)]
    strong = [100 * (1 + 0.0003 * i) for i in range(ss.BARS_PER_SESSION)]
    falling = [100 * (1 - 0.0002 * i) for i in range(ss.BARS_PER_SESSION)]
    weak = [100 * (1 - 0.0003 * i) for i in range(ss.BARS_PER_SESSION)]
    days = {
        "A1": make_day("A1", session, strong),
        "A2": make_day("A2", session, rising),
        "B1": make_day("B1", session, falling),
        "B2": make_day("B2", session, weak),
    }
    feats = {t: ss.Features(prev_close=100, atr_pct=0.02, rvol15=1.0) for t in days}
    nifty = flat_day(ss.NIFTY_TOKEN, session, 20_000)
    events = ss.detect_sector_leaders(days, feats, nifty, universe, P)
    assert {(e.token, e.side) for e in events} == {("A1", 1), ("B2", -1)}
    assert all(e.entry_idx == ss.IDX_1015 for e in events)
    assert all(e.stop_pct == pytest.approx(0.01) for e in events)  # 0.5 x 2% ATR, above the 0.8% floor


def test_a_stop_wider_than_three_percent_skips_the_event():
    assert ss._stop(0.031, P) is None
    assert ss._stop(0.002, P) == P.min_stop_pct


# ---------------------------------------------------------------- statistics and walk-forward


def test_walk_forward_folds_never_overlap_and_move_forward():
    months = ss._month_range(date(2022, 4, 1), date(2025, 6, 30))
    folds = ss.folds(months, 12, 3)
    assert folds
    for train, test in folds:
        assert not set(train) & set(test)
        assert max(train) < min(test)
    tested = [m for _, test in folds for m in test]
    assert len(tested) == len(set(tested)) and tested[0] == (2023, 4)


def test_walk_forward_scores_only_the_months_after_the_choice():
    months = ss._month_range(date(2022, 1, 1), date(2022, 12, 31))

    def trade(d: date, r: float) -> ss.Trade:
        return ss.Trade("S", "2R", "T", "T", d, 15, 1, 100, 0.01, 100, "X", r, 0.0)

    good_early = [trade(date(2022, m, 5), 1.0 if m <= 6 else -1.0) for m in range(1, 13) for _ in range(5)]
    bad_early = [trade(date(2022, m, 5), -1.0 if m <= 6 else 1.0) for m in range(1, 13) for _ in range(5)]
    wf = ss.walk_forward({"2R": good_early, "CLOSE": bad_early}, months, train=6, test=6, min_train_trades=5)
    assert wf.chosen[0][2] == "2R"  # chosen on Jan-Jun
    assert all(t.session.month > 6 for t in wf.oos)
    assert sum(t.net_r for t in wf.oos) < 0  # and honestly scored on Jul-Dec, where it lost


def test_session_bootstrap_interval_contains_the_mean():
    rng = random.Random(1)
    values = [(date(2024, 1, 1) + timedelta(days=i // 3), rng.gauss(0.1, 1)) for i in range(600)]
    s = ss.summarise(values, 5)
    assert s.ci_low < s.mean < s.ci_high
    assert s.n == 600 and s.days == 200


def test_the_verdict_needs_a_hundred_trades():
    trades = [
        ss.Trade(
            "S",
            "2R",
            "T",
            "T",
            date(2024, 1, 1) + timedelta(days=i),
            15,
            1,
            100,
            0.01,
            100,
            "X",
            2.0,
            0.1,
            baseline_r=-0.5,
        )
        for i in range(50)
    ]
    passed, checks, _ = ss.verdict(trades, 1)
    assert not passed and checks[0].startswith("fail")


# ---------------------------------------------------------------- end to end


def test_end_to_end_on_a_small_synthetic_dataset(tmp_path, capsys):
    rng = random.Random(11)
    data_dir = tmp_path / "data"
    start = date(2023, 1, 2)
    tokens = {"NSE_EQ_AAA": ("Metals"), "NSE_EQ_BBB": ("Metals"), "NSE_EQ_CCC": ("IT"), "NSE_EQ_DDD": ("IT")}
    for folder in list(tokens) + ["NSE_INDEX_Nifty_50"]:
        token = ss.dir_to_token(folder)
        days, d, p = [], start, 100.0 if folder != "NSE_INDEX_Nifty_50" else 20_000.0
        while d <= date(2023, 6, 30):
            if d.weekday() < 5:
                gap = rng.choice([0.0, 0.0, 0.0, 0.02, -0.02]) if "EQ" in folder else 0.0
                closes = walk(rng, p * (1 + gap), ss.BARS_PER_SESSION, 0.0008)
                days.append(make_day(token, d, closes, rng.choice([800.0, 1000.0, 4000.0])))
                p = closes[-1]
            d += timedelta(days=1)
        write_month(data_dir, folder, days)
    universe = tmp_path / "u.json"
    universe.write_text(json.dumps([[ss.dir_to_token(f), f[7:], s] for f, s in tokens.items()]))
    out = tmp_path / "out.json"
    trades_csv = tmp_path / "trades.csv"
    code = ss.main(
        [
            "--data-dir",
            str(data_dir),
            "--universe",
            str(universe),
            "--from",
            "2023-03-01",
            "--to",
            "2023-06-30",
            "--train-months",
            "2",
            "--test-months",
            "1",
            "--json",
            str(out),
            "--trades-csv",
            str(trades_csv),
        ]
    )
    assert code == 0
    summary = json.loads(out.read_text())
    assert set(summary["setups"]) == set(ss.SETUPS)
    assert trades_csv.read_text().startswith("setup,variant,session")
    printed = capsys.readouterr().out
    assert "VERDICT" in printed and "holdout" in printed


def test_the_application_database_is_refused_without_an_explicit_flag(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://u:secret@db:5432/live")
    code = ss.main(["--database-url", "postgresql://u:secret@db:5432/live"])
    assert code == 2
