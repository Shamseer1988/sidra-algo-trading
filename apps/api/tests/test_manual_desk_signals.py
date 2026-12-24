"""The Manual Desk's signal engine and the AI's second schema.

The claims that matter: a watched share is never lost on the way to the AI,
market breadth does not move with what is excluded, one sector cannot fill a
plan, an answer is not lost by a crash, and the morning check is advice.
"""

from __future__ import annotations

import json
from decimal import Decimal

import httpx
import pytest
from sqlalchemy import select

from app import manual_ai_worker as worker
from app.core.request_redis import request_redis
from app.db.models import ManualBrief, ManualNews, ManualOrder
from app.db.session import SessionLocal
from app.services.manual_desk import analysis, briefs, facts, links, nse, rules
from tests import test_manual_desk_analysis as base
from tests.test_manual_desk_analysis import (  # noqa: F401 - pytest fixtures
    DESK,
    TODAY,
    TOKENS,
    desk,
    open_day,
)


def test_a_share_is_measured_against_nifty_and_its_weeks():
    rising, flat = base._series(260, TODAY), base._series(260, TODAY, step=0)
    index = {bar.session_date: float(bar.close) for bar in flat}
    strength = facts.relative_strength(rising, index)
    assert strength["rs_3m"] > strength["rs_1m"] > 0 and strength["rs_52w_high"] is True
    row = facts.measure(rising)
    assert row["weekly_trend"] == "UP" and row["contraction"] == 1
    assert row["entry_zone"] == [280, 320] and "E50" in row["levels"]
    assert facts.relative_strength(rising[:40], index) == {}


def test_a_breakout_on_volume_is_named_and_a_quiet_one_is_not():
    bars = base._series(260, TODAY, step=0)
    last = bars[-1]
    jump = base._bar(TODAY, 300, 325, 299, 322)
    busy = [*bars[:-1], jump.__class__(*[*_values(jump)[:-2], 6_000_000, 1])]
    assert {"BREAKOUT_20D", "BREAKOUT_52W"} <= set(facts.measure(busy)["setups"])
    assert "BREAKOUT_20D" not in facts.measure([*bars[:-1], last])["setups"]


def _values(bar) -> list:  # noqa: ANN001
    names = ("instrument_token", "timeframe_seconds", "opened_at", "closed_at", "open", "high", "low", "close")
    return [getattr(bar, name) for name in (*names, "volume", "tick_count")]


def test_esm_is_listed_with_asm_and_gsm():
    asm = {"longterm": {"data": []}, "shortterm": {"data": []}}
    row = {"isin": "INE000ESM001", "symbol": "ESMCO", "survDesc": "ESM - Stage I"}
    item = nse.parse_surveillance(asm, [], TODAY, [row])
    assert list(item.detail["shares"]) == ["NSE_EQ|INE000ESM001"]


def test_the_same_shape_is_refused_on_a_ticket_and_on_an_idea():
    prices = [Decimal(value) for value in ("330", "300", "10", "310", "390")]
    assert "2 times a normal day's move" in " ".join(rules.eligibility(*prices, 100))
    assert rules.exclusions(False, None, None) == []
    assert "ESM" in rules.exclusions(True, None, None)[0]


def test_one_sector_cannot_fill_a_plan_and_a_stranger_is_recorded():
    sheet = {"shares": [base._share(f"SHARE{n}", setups=[]) for n in range(3)], "open_ideas": []}
    answer = analysis.DailyAnswer(
        **base._answer(ideas=[base._idea(f"SHARE{n}") for n in (0, 1, 2)] + [base._idea("X")])
    )
    ignored: list[dict] = []
    ideas, _ = analysis.check(answer, "DAILY", sheet, DESK, ignored)
    assert [bool(row.refused) for row in ideas] == [False, False, True]
    assert "More than 2 ideas from Realty" in ideas[2].refused[0]
    assert ignored == [{"symbol": "X", "list": "ideas", "why": "Not offered."}]
    assert "BREAKOUT_20D setup" in " ".join(ideas[0].notes)


def test_an_answer_must_name_an_agreed_setup():
    with pytest.raises(ValueError, match="setup_type"):
        analysis.DailyAnswer(**base._answer(watch=[base._pick(setup_type="MOON")]))


async def test_a_watched_share_reaches_the_ai_though_no_angle_names_it(desk, monkeypatch):  # noqa: F811
    await base._ready(desk)
    monkeypatch.setattr(facts, "choose", lambda rows, ranked, limit: [])
    async with SessionLocal() as session:
        sheet = await facts.build(session, desk, DESK, keep=["SHARE1", "GONE"])
    assert [(row["symbol"], row["chosen_for"]) for row in sheet["shares"]] == [("SHARE1", ["watch list"])]
    assert sheet["shares"][0]["name"] == "Share 1"
    assert sheet["freshness"]["surveillance"]["state"] == "OK"


async def test_breadth_counts_every_share_whatever_is_excluded(desk):  # noqa: F811
    await base._ready(desk)
    async with SessionLocal() as session:
        session.add(
            ManualNews(
                kind=nse.SURVEILLANCE,
                external_id="signals-asm",
                day=TODAY,
                headline="one share",
                detail={"shares": {TOKENS[0]: {"symbol": "SHARE0", "measure": "ASM"}}},
            )
        )
        await session.commit()
        sheet = await facts.build(session, desk, DESK, keep=["SHARE0"])
    assert sheet["usable"] == 2 and sheet["market"]["rose_today"] == 3
    assert sheet["not_offered"] == {"SHARE0": "under ASM, GSM or ESM"}


async def test_what_was_asked_and_answered_is_kept_but_not_shown(desk):  # noqa: F811
    await base._ready(desk)
    await briefs.start(desk, "DAILY")
    job = await base._job(desk)
    view = await base._reply(desk, job, ok=True, output=base._answer(ideas=[base._idea("SHARE0")]))
    assert "audit" not in view["last_run"]["result"]
    async with SessionLocal() as session:
        audit = (await session.scalar(select(ManualBrief))).result["audit"]
    assert audit["prompt"] == job["prompt"] and len(audit["prompt_sha256"]) == 64
    assert audit["raw_output"]["ideas"][0]["symbol"] == "SHARE0"
    assert view["ideas"][0]["detail"]["setup_type"] == "BREAKOUT_20D"
    assert await request_redis(desk.redis_url).llen(briefs.PROCESSING_KEY) == 0


async def test_an_answer_taken_but_not_stored_is_read_again(desk):  # noqa: F811
    await base._ready(desk)
    await briefs.start(desk, "DAILY")
    job = await base._job(desk)
    raw = json.dumps({"brief_id": job["brief_id"], "ok": True, "output": base._answer()})
    # As a crash between taking it and saving it would leave things.
    await request_redis(desk.redis_url).rpush(briefs.PROCESSING_KEY, raw)
    await briefs.settle(desk)
    async with SessionLocal() as session:
        assert (await session.scalar(select(ManualBrief))).status == "DONE"
    assert await request_redis(desk.redis_url).llen(briefs.PROCESSING_KEY) == 0
    assert await request_redis(desk.redis_url).llen(worker.RESULTS_KEY) == 0


async def _orders() -> list[tuple]:
    async with SessionLocal() as session:
        rows = (await session.scalars(select(ManualOrder).order_by(ManualOrder.symbol))).all()
        return [(r.id, r.symbol, r.status, r.quantity, r.limit_price, r.stop_price, r.target_price) for r in rows]


@pytest.mark.parametrize("verdict", ["STILL_VALID", "ENTRY_ADJUSTMENT", "WAIT", "CANCELLED"])
async def test_the_morning_check_never_makes_changes_or_cancels_an_order(desk, monkeypatch, open_day, verdict):  # noqa: F811
    await base._ready(desk)
    await base._order("SHARE0", TOKENS[0])
    before = await _orders()
    job = await base._morning_job(desk, monkeypatch)
    assert '"prices":{"SHARE0"' in job["prompt"] and '"last_candles"' in job["prompt"]
    said = {"symbol": "SHARE0", "verdict": verdict, "why": "x", "sources": [], "entry_level": "D1"}
    view = await base._reply(desk, job, ok=True, output={"market": base._answer()["market"], "ideas": [said]})
    after = await _orders()
    held = "HELD" if verdict == "CANCELLED" else "PENDING"  # a hold is the desk's own rule, and a person lifts it
    assert after == [(row[0], row[1], held, *row[3:]) for row in before]
    [noted] = view["morning"]["result"]["verdicts"]
    if verdict == "ENTRY_ADJUSTMENT":
        assert noted["suggested_entry"] == {"level": "D1", "price": 290.0}


async def test_cited_pages_are_checked_and_private_addresses_are_not_opened(monkeypatch):
    opened: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        opened.append(str(request.url))
        return httpx.Response(404 if request.url.path == "/gone" else 200)

    async def public(host: str) -> bool:
        return host != "inside.example.com"

    monkeypatch.setattr(links, "_public", public)
    urls = ["https://a.example.com/x", "https://a.example.com/gone", "https://inside.example.com/", "http://b.com/"]
    found = await links.check(urls, transport=httpx.MockTransport(answer))
    assert list(found.values()) == [links.OK, links.MISSING, links.NOT_CHECKED, links.NOT_CHECKED]
    assert len(opened) == 2
