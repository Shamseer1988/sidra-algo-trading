"""The top movers study: its registered rules on synthetic bars, and the study job's guards."""

from __future__ import annotations

import gzip
from datetime import date

import pytest
from sqlalchemy import delete

from app.db.models import ResearchDataset, ResearchJob, ResearchJobEvent
from app.db.session import SessionLocal
from app.services import research_jobs, research_runs
from app.services import research_study_jobs as studies
from app.services import study_top_movers as tm

D = date(2024, 3, 4)


def _bars(path: list[tuple[str, float, float, float, float]], volume: float = 1000.0) -> list[tm.Bar]:
    return [(hhmm, o, h, lo, c, volume) for hhmm, o, h, lo, c in path]


def _minutes(start: str, end: str) -> list[str]:
    h, m = map(int, start.split(":"))
    out = []
    while f"{h:02d}:{m:02d}" <= end:
        out.append(f"{h:02d}:{m:02d}")
        m += 1
        if m == 60:
            h, m = h + 1, 0
    return out


def _day(opening_hi=103.0, opening_lo=101.0, close15=102.5, prev=100.0, relvol=5.0, key="NSE_EQ|INE000000001") -> tm.Day:
    return tm.Day(D, key, prev, 101.5, opening_hi, opening_lo, close15, 50000.0, 15, 104.0, relvol)


def _session(after: list[tuple[str, float, float, float, float]]) -> list[tm.Bar]:
    opening = [(t, 101.5, 103.0, 101.0, 102.5) for t in _minutes("09:15", "09:29")]
    filled = {t: (t, 102.5, 102.6, 102.4, 102.5) for t in _minutes("09:30", "15:29")}
    for bar in after:
        filled[bar[0]] = bar
    return _bars(opening + [filled[t] for t in sorted(filled)])


def test_a_month_file_parses_into_sessions_in_time_order():
    lines = [
        "at,open,high,low,close,volume\n",
        "2024-03-04T09:16:00+05:30,2,3,1,2,5\n",
        "2024-03-04T09:15:00+05:30,1,2,1,2,4\n",
        "2024-03-05T09:15:00+05:30,9,9,9,9,1\n",
    ]
    days = tm.parse_month(lines)
    assert [bar[0] for bar in days[D]] == ["09:15", "09:16"]
    assert days[date(2024, 3, 5)][0][1] == 9.0


def test_relative_volume_uses_only_earlier_sessions():
    rows = [tm.Day(date(2024, 1, d), "K", 100, 100, 101, 99, 100, vol, 15, 100) for d, vol in zip(range(1, 13), [100.0] * 11 + [500.0], strict=True)]
    out = tm.with_relvol(rows)
    assert out[9].relvol is None  # nine earlier sessions: not enough history
    assert out[10].relvol == pytest.approx(1.0)
    assert out[11].relvol == pytest.approx(5.0)


def test_candidates_are_eligible_filtered_and_the_top_five_by_score():
    rows = [_day(key=f"NSE_EQ|INE00000000{i}", close15=100 + i, relvol=3.0) for i in range(2, 10)]
    rows.append(_day(key="NSE_EQ|INE000000099", close15=120.0, relvol=9.0))  # not eligible
    rows.append(_day(key="NSE_EQ|INE000000001", close15=100.5, relvol=9.0))  # under 1.5%
    eligible = {row.key for row in rows if not row.key.endswith("99")}
    picked = tm.candidates(rows, eligible)
    assert [row.key for row in picked] == [f"NSE_EQ|INE00000000{i}" for i in (9, 8, 7, 6, 5)]


def test_continuation_hits_its_2r_target():
    row = _day()  # up mover: long at the 9:30 open 102.5, stop 101.0, R 1.5, target 105.5
    bars = _session([("10:00", 104.0, 105.6, 103.9, 105.5)])
    trade = tm.simulate(row, bars, "CONT_MKT")
    assert trade.side == 1 and trade.reason == "target" and trade.gross_r == pytest.approx(2.0)
    assert trade.cost_r == pytest.approx(0.0014 * 102.5 / 1.5)


def test_a_bar_touching_stop_and_target_counts_as_the_stop():
    bars = _session([("10:00", 102.5, 106.0, 100.0, 103.0)])
    assert tm.simulate(_day(), bars, "CONT_MKT").reason == "stop"


def test_a_gap_through_the_stop_fills_at_the_open():
    bars = _session([("10:00", 99.0, 99.5, 98.0, 99.0)])
    trade = tm.simulate(_day(), bars, "CONT_MKT")
    assert trade.exit == 99.0 and trade.gross_r == pytest.approx((99.0 - 102.5) / 1.5)


def test_hold_exits_at_the_1515_open():
    bars = _session([("15:15", 104.0, 104.2, 103.8, 104.1)])
    trade = tm.simulate(_day(), bars, "CONT_HOLD")
    assert trade.reason == "time" and trade.exit == 104.0


def test_fade_is_short_with_its_stop_above_the_opening_high():
    bars = _session([("10:00", 102.0, 102.1, 99.4, 99.5)])  # short 102.5, stop 103, target 101.5
    trade = tm.simulate(_day(), bars, "FADE_MKT")
    assert trade.side == -1 and trade.stop == 103.0 and trade.reason == "target"


def test_the_breakout_waits_for_the_range_and_gives_up_after_1059():
    late = _session([("11:05", 103.0, 104.0, 102.9, 103.5)])
    assert tm.simulate(_day(), late, "CONT_ORB") is None
    early = _session([("10:30", 103.0, 103.5, 102.9, 103.4)])
    trade = tm.simulate(_day(), early, "CONT_ORB")
    assert trade.entry == 103.0 and trade.entry_time == "10:30" and trade.stop == 101.0


def test_a_too_wide_or_too_tight_risk_gives_no_trade():
    wide = _day(opening_lo=90.0)
    assert tm.simulate(wide, _session([]), "CONT_MKT") is None


def test_the_selection_rule_needs_every_registered_condition():
    good = {"trades": 400, "mean": 0.1, "se": 0.03, "t": 3.3, "win": 0.5, "at_1_5x": 0.05, "by_year": {"2023": {"mean": 0.1}, "2024": {"mean": 0.2}, "2025": {"mean": -0.1}}}
    summary = {v: {**good, "mean": 0.01, "t": 0.5} for v in tm.VARIANTS}
    summary["CONT_ORB"] = good
    assert tm.choose(summary) == {"variant": "CONT_ORB", "qualifies": True, "reasons": [], "years_positive": 2}
    summary["CONT_ORB"] = {**good, "t": 2.0}
    assert not tm.choose(summary)["qualifies"]
    summary["CONT_ORB"] = {**good, "at_1_5x": -0.01}
    assert not tm.choose(summary)["qualifies"]


def test_the_holdout_rule():
    assert tm.verdict({"trades": 150, "mean": 0.1, "t": 2.5, "at_1_5x": 0.04})["verdict"] == "PASS"
    assert tm.verdict({"trades": 90, "mean": 0.1, "t": 2.5, "at_1_5x": 0.04})["verdict"] == "FAIL"
    assert tm.verdict({"trades": 150, "mean": 0.1, "t": 1.5, "at_1_5x": 0.04})["verdict"] == "FAIL"


def test_eligibility_is_the_top_names_by_median_value_before_the_day(tmp_path):
    files = []
    for i in range(22):
        day = date(2024, 1, 1 + i)
        path = tmp_path / f"{day}.csv.gz"
        with gzip.open(path, "wt") as handle:
            handle.write("symbol,series,isin,open,high,low,close,prevclose,value\n")
            handle.write("BIG,EQ,INE0000000A1,1,1,1,1,1,300000000\n")
            handle.write("SMALL,EQ,INE0000000B1,1,1,1,1,1,1000000\n")
            handle.write("ETF,EQ,INF0000000C1,1,1,1,1,1,900000000\n")
        files.append((day, path))
    out = tm.eligibility(files)
    assert out[date(2024, 1, 21)] == {"INE0000000A1"}
    assert date(2024, 1, 20) not in out  # 19 earlier sessions only


def test_the_selection_never_reads_a_holdout_session(tmp_path):
    key = "NSE_EQ|INE000000001"
    folder = tm.share_dir(tmp_path, key)
    folder.mkdir(parents=True)
    with gzip.open(folder / "2026-01.csv.gz", "wt") as handle:
        handle.write("at,open,high,low,close,volume\n")
        for d in (5, 6):
            for t in _minutes("09:15", "15:29"):
                handle.write(f"2026-01-{d:02d}T{t}:00+05:30,100,101,99,100,10\n")
    out = tm.run_selection(tmp_path, [key], {}, tm.SELECTION, lambda fn, keys: [fn(str(tmp_path), k) for k in keys])
    assert out["sessions"] == 0 and out["candidates"] == 0


def test_the_worker_runs_study_jobs():
    assert research_runs.HANDLERS[studies.STUDY_JOB] is studies.study_job


@pytest.fixture
async def clean():
    async def wipe() -> None:
        async with SessionLocal() as session:
            ids = ResearchJob.__table__.select().with_only_columns(ResearchJob.id).where(ResearchJob.job_type == studies.STUDY_JOB)
            await session.execute(delete(ResearchJobEvent).where(ResearchJobEvent.job_id.in_(ids)))
            await session.execute(delete(ResearchJob).where(ResearchJob.job_type == studies.STUDY_JOB))
            await session.execute(delete(ResearchDataset).where(ResearchDataset.name == "liquid-nse-1m-2023"))
            await session.commit()

    await wipe()
    yield
    await wipe()


async def _dataset(session, status: str) -> ResearchDataset:  # noqa: ANN001
    dataset = ResearchDataset(
        name="liquid-nse-1m-2023", source="upstox-public-v3", timeframe="1minute",
        price_adjustment="ADJUSTED_BY_PROVIDER", benchmark_key="NSE_INDEX|Nifty 50",
        start_date=date(2022, 12, 1), end_date=date(2026, 11, 30), status=status,
        storage_path="liquid-nse-1m-2023", provenance={},
    )
    session.add(dataset)
    await session.flush()
    return dataset


async def test_a_study_waits_for_its_dataset_and_the_holdout_for_a_qualified_selection(clean):
    request = studies.StudyRequest(study="top_movers", phase="selection")
    async with SessionLocal() as session:
        dataset = await _dataset(session, "BUILDING")
        with pytest.raises(studies.StudyRefused, match="not complete"):
            await studies.queue(session, request, None)
        dataset.status, dataset.content_sha256 = "COMPLETE", "a" * 64
        job = await studies.queue(session, request, None)
        await session.commit()
        with pytest.raises(studies.StudyRefused, match="already queued"):
            await studies.queue(session, request, None)
        job.status = research_jobs.SUCCEEDED
        job.result = {"choice": {"variant": "CONT_ORB", "qualifies": False, "reasons": ["t"]}}
        await session.commit()
        holdout = studies.StudyRequest(study="top_movers", phase="holdout")
        with pytest.raises(studies.StudyRefused, match="stays sealed"):
            await studies.queue(session, holdout, None)
        job.result = {"choice": {"variant": "CONT_ORB", "qualifies": True, "reasons": []}}
        await session.commit()
        scored = await studies.queue(session, holdout, None)
        assert scored.payload["variant"] == "CONT_ORB"
        scored.status = research_jobs.SUCCEEDED
        await session.commit()
        with pytest.raises(studies.StudyRefused, match="scored already"):
            await studies.queue(session, holdout, None)
