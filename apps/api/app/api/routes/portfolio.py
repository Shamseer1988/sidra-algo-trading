"""The monthly portfolio desk (paper) for the Portfolio screens.

Reads write nothing. The one write is Settings > Portfolio desk (on/off, the
monthly contribution, which rules run), saved like every setting: a revision
plus an audit entry. Paper only: nothing here reaches a broker or a live risk
gate, and the desk's output is the mechanical result of the chosen rule, not
investment advice.
"""

from datetime import date, timedelta
from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field, ValidationError

from app.api.deps import AppSettings, CurrentUser, DbSession, require_roles
from app.db.models import ApplicationSetting, AuditLog, User, UserRole
from app.services import portfolio_desk as pd
from app.services import portfolio_gold as pg
from app.services import portfolio_gold_runner as pgr
from app.services import portfolio_runner as pr
from app.services.market_calculations import MARKET_TIMEZONE
from app.services.settings_history import record_revision, summarise
from app.services.swing_universe import nifty200

router = APIRouter(prefix="/portfolio", tags=["Portfolio desk (paper)"])


def _today() -> date:
    from datetime import datetime

    return datetime.now(MARKET_TIMEZONE).date()


@router.get("")
async def portfolio_overview(session: DbSession, settings: AppSettings, _: CurrentUser) -> dict:
    """Each rule's paper book: holdings at the last stored close, against the same SIP in NIFTY."""
    data = await pr.overview(session, settings.upstox_nifty_benchmark_key, nifty200(), _today())
    data["variants"] = [
        {"id": v.id, "name": v.name, "evidence": v.evidence, "note": v.note} for v in pd.VARIANTS.values()
    ]
    data["disclaimer"] = "Paper only. The mechanical output of the rule chosen in Settings, not investment advice."
    return data


@router.get("/runs/{book_id}")
async def portfolio_runs(book_id: str, session: DbSession, _: CurrentUser) -> list[dict]:
    if book_id not in pd.VARIANTS and book_id != pg.BOOK_ID:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No portfolio rule with that id.")
    return await pr.runs(session, book_id)


@router.get("/preview")
async def portfolio_preview(session: DbSession, settings: AppSettings, _: CurrentUser) -> dict:
    """What each rule would hold from the last stored close. Information only; nothing is recorded or traded."""
    return await pr.preview(session, settings.upstox_nifty_benchmark_key, nifty200(), _today())


class PortfolioSettingsRequest(BaseModel):
    enabled: bool
    monthly_contribution: float
    variants: list[str]
    reason: str | None = None


@router.get("/settings")
async def get_portfolio_settings(session: DbSession, _: CurrentUser) -> dict:
    return (await pr.portfolio_settings(session)).model_dump()


@router.put("/settings")
async def save_portfolio_settings(
    request: PortfolioSettingsRequest,
    session: DbSession,
    user: User = Depends(require_roles(UserRole.ADMIN)),
) -> dict:
    try:
        new = pr.PortfolioSettings(
            enabled=request.enabled, monthly_contribution=request.monthly_contribution, variants=request.variants
        )
    except ValidationError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, exc.errors()[0]["msg"]) from exc
    before = (await pr.portfolio_settings(session)).model_dump()
    after = new.model_dump()
    row = await session.get(ApplicationSetting, pr.PORTFOLIO_KEY)
    if row is None:
        session.add(ApplicationSetting(key=pr.PORTFOLIO_KEY, value=after, updated_by_user_id=user.id))
    else:
        row.value, row.updated_by_user_id = after, user.id
    await record_revision(session, pr.PORTFOLIO_KEY, after, summarise(before, after), changed_by_user_id=user.id)
    session.add(
        AuditLog(
            user_id=user.id,
            event_type="settings.portfolio_desk_changed",
            metadata_json={"from": before, "to": after, "reason": request.reason},
        )
    )
    await session.commit()
    return after


# ---------------------------------------------------------------- V3G 70/30 (paper only)


class V3GSettingsRequest(BaseModel):
    enabled: bool
    capital: float
    reason: str | None = None


@router.get("/v3g/settings")
async def get_v3g_settings(session: DbSession, _: CurrentUser) -> dict:
    return (await pgr.v3g_settings(session)).model_dump() | {"name": pg.NAME, "note": pg.NOTE, "paper_only": True}


@router.put("/v3g/settings")
async def save_v3g_settings(
    request: V3GSettingsRequest,
    session: DbSession,
    user: User = Depends(require_roles(UserRole.ADMIN)),
) -> dict:
    """On/off and the lump sum of the V3G 70/30 paper book. Paper only: no order, no live setting."""
    try:
        new = pg.V3GSettings(enabled=request.enabled, capital=request.capital)
    except ValidationError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, exc.errors()[0]["msg"]) from exc
    before = (await pgr.v3g_settings(session)).model_dump()
    after = new.model_dump()
    row = await session.get(ApplicationSetting, pg.SETTINGS_KEY)
    if row is None:
        session.add(ApplicationSetting(key=pg.SETTINGS_KEY, value=after, updated_by_user_id=user.id))
    else:
        row.value, row.updated_by_user_id = after, user.id
    await record_revision(session, pg.SETTINGS_KEY, after, summarise(before, after), changed_by_user_id=user.id)
    session.add(
        AuditLog(
            user_id=user.id,
            event_type="settings.portfolio_v3g_changed",
            metadata_json={"from": before, "to": after, "reason": request.reason},
        )
    )
    await session.commit()
    return after


# ---------------------------------------------------------------- live desk (real orders, after Approve)


class LiveSettingsRequest(BaseModel):
    enabled: bool
    variant: str
    capital: float
    limit_band_percent: float = 0.5
    mode: str = "MANUAL"
    broker: str = "ZERODHA"
    monthly_sip: float = 100_000
    tax_regime: str = "NRI_TDS"
    plan_from_day: int = 1
    reason: str


class PlanDecision(BaseModel):
    plan_id: str
    reason: str | None = None


@router.get("/live")
async def portfolio_live(session: DbSession, settings: AppSettings, _: CurrentUser) -> dict:
    """The live desk: its settings, its book, and today's plan with every line's state."""
    from app.services import portfolio_live as pl
    from app.services import portfolio_manual as pm
    from app.services import zerodha_read
    from app.services.trading_calendar import load_trading_calendar

    cfg = await pl.live_settings(session)
    plan = await pl.current_plan(session)
    book = await pl.book(session)
    manual = cfg.mode == pm.MANUAL
    today = _today()
    calendar = await load_trading_calendar(session, settings)
    # A rehearsal's book is cleared before the real desk starts, so it is not counted.
    real_book = None if (book or {}).get("rehearsal") else book
    planned_today = plan is not None and plan["created_on"] == today.isoformat() and not plan.get("refused")
    next_day = pl.next_plan_day(
        real_book, calendar, today + timedelta(days=1) if planned_today else today, cfg.plan_from_day
    )
    return {
        "settings": cfg.model_dump(),
        "book": book,
        "can_rehearse": manual and (book is None or bool(book.get("rehearsal")) or pl.book_unused(book)),
        "plan": plan,
        "today": today.isoformat(),
        "next_plan_day": next_day.isoformat() if next_day else None,
        "calendar_missing_year": next(
            (y for y in (today.year, (today + timedelta(days=45)).year) if not calendar.year_is_usable(y)), None
        ),
        "tax": pm.tax_summary(book),
        "zerodha": {"token_valid_until": await zerodha_read.valid_until()},
        "order_text": pm.copy_text(plan) if plan and plan.get("lines") else "",
        "variants": [
            {"id": v.id, "name": v.name, "evidence": v.evidence, "note": v.note} for v in pd.VARIANTS.values()
        ],
        "disclaimer": (
            "Real money. The mechanical output of the chosen rule, not investment advice. "
            + (
                "Manual mode: you place every order yourself on Kite; the app sends nothing."
                if manual
                else "Nothing is sent until an administrator approves the plan."
            )
        ),
    }


@router.put("/live/settings")
async def save_portfolio_live_settings(
    request: LiveSettingsRequest,
    session: DbSession,
    user: User = Depends(require_roles(UserRole.ADMIN)),
) -> dict:
    """A live trading setting: administrators only, with a reason, revisioned and audited."""
    from app.services import portfolio_live as pl

    if len(request.reason.strip()) < 10:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Give a reason of at least 10 characters.")
    try:
        new = pl.PortfolioLiveSettings(
            enabled=request.enabled,
            variant=request.variant,
            capital=request.capital,
            limit_band_percent=request.limit_band_percent,
            mode=request.mode,
            broker=request.broker,
            monthly_sip=request.monthly_sip,
            tax_regime=request.tax_regime,
            plan_from_day=request.plan_from_day,
        )
    except ValidationError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, exc.errors()[0]["msg"]) from exc
    before = (await pl.live_settings(session)).model_dump()
    after = new.model_dump()
    if (before["mode"], before["broker"]) != (after["mode"], after["broker"]):
        plan = await pl.current_plan(session)
        if plan is not None and plan["status"] in (*pl.ACTIVE, pl.CLOSING, pl.PROPOSED, "OPEN"):
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                f"The mode or broker cannot change while a plan is {plan['status']}. Close or finish it first.",
            )
        if ((await pl.book(session)) or {}).get("rehearsal"):
            raise HTTPException(status.HTTP_409_CONFLICT, "Clear the rehearsal before changing the mode or broker.")
    row = await session.get(ApplicationSetting, pl.SETTINGS_KEY)
    if row is None:
        session.add(ApplicationSetting(key=pl.SETTINGS_KEY, value=after, updated_by_user_id=user.id))
    else:
        row.value, row.updated_by_user_id = after, user.id
    await record_revision(session, pl.SETTINGS_KEY, after, summarise(before, after), changed_by_user_id=user.id)
    session.add(
        AuditLog(
            user_id=user.id,
            event_type="settings.portfolio_live_changed",
            metadata_json={"from": before, "to": after, "reason": request.reason},
        )
    )
    await session.commit()
    return after


@router.post("/live/approve")
async def approve_portfolio_plan(
    request: PlanDecision, session: DbSession, user: User = Depends(require_roles(UserRole.ADMIN))
) -> dict:
    """Approve exactly the plan on screen (by id). Orders go from 9:30 AM, sells first."""
    from app.services import portfolio_live as pl

    try:
        return await pl.approve(session, request.plan_id, user.id, _today())
    except ValueError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc


@router.post("/live/reject")
async def reject_portfolio_plan(
    request: PlanDecision, session: DbSession, user: User = Depends(require_roles(UserRole.ADMIN))
) -> dict:
    """Skip this month's rebalance. Nothing is sent; the next plan is next month's."""
    from app.services import portfolio_live as pl

    if not request.reason or len(request.reason.strip()) < 10:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Give a reason of at least 10 characters.")
    try:
        return await pl.reject(session, request.plan_id, user.id, request.reason)
    except ValueError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc


# ---------------------------------------------------------------- manual mode (he places the orders; nothing is sent)


class ManualReplan(BaseModel):
    skip_broker_check: bool = False


class ManualUpload(BaseModel):
    plan_id: str
    filename: str = Field(default="tradebook.csv", max_length=200)
    text: str = Field(max_length=1_000_000)


class ManualLine(BaseModel):
    n: int
    filled: int = Field(ge=0, le=10_000_000)
    average_price: str | None = None


class ManualConfirm(BaseModel):
    plan_id: str
    lines: list[ManualLine]


class ManualClose(BaseModel):
    plan_id: str
    finish_month: bool = False
    reason: str = Field(min_length=3, max_length=300)


class TaxEntry(BaseModel):
    day: date
    amount: Decimal = Field(ge=0, le=100_000_000)
    note: str = Field(default="", max_length=200)


def _conflict(exc: Exception) -> HTTPException:
    return HTTPException(status.HTTP_409_CONFLICT, str(exc))


@router.post("/live/manual/replan")
async def manual_replan(
    request: ManualReplan,
    session: DbSession,
    settings: AppSettings,
    user: User = Depends(require_roles(UserRole.ADMIN)),
) -> dict:
    """Make today's plan now: after a refusal, or without reading Zerodha's holdings."""
    from app.services import portfolio_manual as pm
    from app.services.trading_calendar import load_trading_calendar

    try:
        return await pm.replan(
            session,
            settings,
            await load_trading_calendar(session, settings),
            _today(),
            skip_broker_check=request.skip_broker_check,
            user_id=user.id,
        )
    except ValueError as exc:
        raise _conflict(exc) from exc


class RehearsalClear(BaseModel):
    reason: str = Field(min_length=10, max_length=300)
    discard_shares: bool = False


@router.post("/live/manual/rehearse")
async def manual_rehearse(
    session: DbSession, settings: AppSettings, user: User = Depends(require_roles(UserRole.ADMIN))
) -> dict:
    """A one-share plan (buy, then on a later day sell) on a book of its own. Nothing is sent."""
    from app.services import portfolio_manual as pm
    from app.services.trading_calendar import load_trading_calendar
    from app.services.zerodha_read import ZerodhaError

    try:
        return await pm.rehearse(session, settings, await load_trading_calendar(session, settings), _today(), user.id)
    except (ValueError, ZerodhaError) as exc:
        raise _conflict(exc) from exc


@router.post("/live/manual/rehearse/clear")
async def manual_rehearsal_clear(
    request: RehearsalClear, session: DbSession, user: User = Depends(require_roles(UserRole.ADMIN))
) -> dict:
    """Remove the rehearsal's book and plan so the real desk starts empty. Never removes a real book."""
    from app.services import portfolio_manual as pm

    try:
        await pm.clear_rehearsal(session, user.id, request.reason, request.discard_shares)
    except ValueError as exc:
        raise _conflict(exc) from exc
    return {"cleared": True}


@router.post("/live/manual/read")
async def manual_read(
    request: PlanDecision,
    session: DbSession,
    settings: AppSettings,
    user: User = Depends(require_roles(UserRole.ADMIN)),
) -> dict:
    """Read today's trades from Zerodha and match them to the plan. Books nothing."""
    from app.services import portfolio_manual as pm
    from app.services.zerodha_read import ZerodhaError

    try:
        return await pm.read_from_kite(session, settings, request.plan_id, _today())
    except (ValueError, ZerodhaError) as exc:
        raise _conflict(exc) from exc


@router.post("/live/manual/upload")
async def manual_upload(
    request: ManualUpload, session: DbSession, user: User = Depends(require_roles(UserRole.ADMIN))
) -> dict:
    """A tradebook CSV exported from Kite or Console, matched to the plan. Books nothing."""
    from app.services import portfolio_manual as pm

    try:
        return await pm.read_from_csv(session, request.plan_id, request.filename, request.text)
    except ValueError as exc:
        raise _conflict(exc) from exc


@router.post("/live/manual/confirm")
async def manual_confirm(
    request: ManualConfirm, session: DbSession, user: User = Depends(require_roles(UserRole.ADMIN))
) -> dict:
    """Book the fills as confirmed on screen: lots, cash, charges and estimated TDS."""
    from app.services import portfolio_manual as pm

    try:
        return await pm.confirm(
            session, request.plan_id, [line.model_dump() for line in request.lines], user.id, _today()
        )
    except ValueError as exc:
        raise _conflict(exc) from exc


@router.post("/live/manual/close")
async def manual_close(
    request: ManualClose, session: DbSession, user: User = Depends(require_roles(UserRole.ADMIN))
) -> dict:
    """Close the plan. Unfilled lines are planned again next trading day unless the month is finished."""
    from app.services import portfolio_manual as pm

    try:
        return await pm.close_day(session, request.plan_id, request.finish_month, user.id, request.reason)
    except ValueError as exc:
        raise _conflict(exc) from exc


@router.post("/live/manual/tds")
async def manual_tds(
    request: TaxEntry, session: DbSession, user: User = Depends(require_roles(UserRole.ADMIN))
) -> dict:
    """Zerodha's actual TDS for a day, from its TDS statement; replaces the desk's estimate."""
    from app.services import portfolio_manual as pm

    try:
        return await pm.record_tds(session, request.day, request.amount, user.id)
    except ValueError as exc:
        raise _conflict(exc) from exc


class CashAdjustmentRequest(BaseModel):
    day: date
    amount: Decimal = Field(ge=-100_000_000, le=100_000_000)
    note: str = Field(min_length=10, max_length=200)
    kind: Literal["TRANSFER", "CORRECTION"] = "TRANSFER"


@router.post("/live/cash")
async def live_cash_adjustment(
    request: CashAdjustmentRequest, session: DbSession, user: User = Depends(require_roles(UserRole.ADMIN))
) -> dict:
    """A deposit (+) or withdrawal (-), or a correction to match the broker's cash. Audited."""
    from app.services import portfolio_live as pl

    try:
        return await pl.adjust_cash(session, request.day, request.amount, request.note, user.id, request.kind)
    except ValueError as exc:
        raise _conflict(exc) from exc


# ---------------------------------------------------------------- NSE calendar (confirm a year from the official circular)


class CalendarHoliday(BaseModel):
    day: date
    label: str = Field(default="NSE trading holiday", max_length=120)


class CalendarOverridesRequest(BaseModel):
    confirmed_years: list[int] = Field(default_factory=list)
    holidays: list[CalendarHoliday] = Field(default_factory=list)
    reason: str = Field(min_length=10, max_length=300)


@router.get("/calendar")
async def get_calendar(session: DbSession, settings: AppSettings, _: CurrentUser) -> dict:
    """The operator-confirmed NSE calendar years and holidays, and today's coverage verdict."""
    from app.services.trading_calendar import CALENDAR_OVERRIDES_KEY, load_trading_calendar

    row = await session.get(ApplicationSetting, CALENDAR_OVERRIDES_KEY)
    stored = row.value if row and isinstance(row.value, dict) else {"confirmed_years": [], "holidays": []}
    calendar = await load_trading_calendar(session, settings)
    today = _today()
    coverage = calendar.coverage(today)
    return {
        "overrides": stored,
        "env_confirmed_years": sorted(settings.calendar_confirmed_years),
        "usable": {str(y): calendar.year_is_usable(y) for y in (today.year, today.year + 1)},
        "coverage": {
            "state": coverage.state.value,
            "detail": coverage.detail,
            "current_year": coverage.current_year,
            "next_year": coverage.next_year,
            "days_until_next_year": coverage.days_until_next_year,
        },
    }


@router.put("/calendar")
async def save_calendar(
    request: CalendarOverridesRequest,
    session: DbSession,
    user: User = Depends(require_roles(UserRole.ADMIN)),
) -> dict:
    """Confirm a year from NSE's official holiday circular. A year with no holiday list stays unusable."""
    from app.services.trading_calendar import CALENDAR_OVERRIDES_KEY

    holidays_by_year: dict[int, int] = {}
    for item in request.holidays:
        holidays_by_year[item.day.year] = holidays_by_year.get(item.day.year, 0) + 1
    thin = [
        y
        for y in request.confirmed_years
        if y > 2026 and 0 < len({h.day for h in request.holidays if h.day.year == y and h.day.weekday() < 5}) < 8
    ]
    if thin:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            f"{thin[0]} has fewer than 8 weekday holidays here; NSE closes on about 15. Enter the whole circular.",
        )
    bare = [y for y in request.confirmed_years if not holidays_by_year.get(y) and y > 2026]
    if bare:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            f"Add the official NSE holidays for {', '.join(map(str, bare))} before confirming the year.",
        )
    after = {
        "confirmed_years": sorted(set(request.confirmed_years)),
        "holidays": [
            {"date": h.day.isoformat(), "label": h.label.strip() or "NSE trading holiday"}
            for h in sorted(request.holidays, key=lambda h: h.day)
        ],
    }
    row = await session.get(ApplicationSetting, CALENDAR_OVERRIDES_KEY)
    before = row.value if row and isinstance(row.value, dict) else {}
    if row is None:
        session.add(ApplicationSetting(key=CALENDAR_OVERRIDES_KEY, value=after, updated_by_user_id=user.id))
    else:
        row.value, row.updated_by_user_id = after, user.id
    await record_revision(session, CALENDAR_OVERRIDES_KEY, after, summarise(before, after), changed_by_user_id=user.id)
    session.add(
        AuditLog(
            user_id=user.id,
            event_type="settings.nse_calendar_changed",
            metadata_json={"from": before, "to": after, "reason": request.reason},
        )
    )
    await session.commit()
    return after


@router.post("/live/manual/refund")
async def manual_refund(
    request: TaxEntry, session: DbSession, user: User = Depends(require_roles(UserRole.ADMIN))
) -> dict:
    """A tax refund (for example the LTCG exemption) paid back into the desk's cash."""
    from app.services import portfolio_manual as pm

    try:
        return await pm.record_refund(session, request.day, request.amount, request.note, user.id)
    except ValueError as exc:
        raise _conflict(exc) from exc


# ---------------------------------------------------------------- analytics and the sleeve planner (read-mostly)


@router.get("/live/analytics")
async def live_analytics(session: DbSession, _: CurrentUser) -> dict:
    """Holdings with STCG/LTCG tags, sector allocation, and the rule's growth curve. Writes nothing."""

    from sqlalchemy import select

    from app.db.models import PortfolioRun
    from app.services import portfolio_analytics as pa
    from app.services import portfolio_live as pl
    from app.services.swing_data import load_daily_many

    today = _today()
    cfg = await pl.live_settings(session)
    book = await pl.book(session)
    lots = list((book or {}).get("lots") or [])
    closes: dict[str, float | None] = {}
    close_dates: dict[str, date] = {}
    daily = await load_daily_many(session, sorted({lot["token"] for lot in lots}), from_date=today - timedelta(days=15))
    for token, bars in daily.items():
        last = bars[-1:]
        closes[token] = float(last[0].close) if last else None
        if last:
            close_dates[token] = last[0].session_date
    cash = float((book or {}).get("cash") or 0)
    holdings = pa.live_holdings(lots, closes, today, close_dates)
    # The day of the closes the value really uses; none while every share is still at its buying price.
    used = [close_dates[row["token"]] for row in holdings if row["token"] in close_dates and not row["at_cost"]]
    as_of = max(used).isoformat() if used else None
    value = pa.with_weights(holdings, cash)
    # What was paid in is the starting money plus every monthly SIP; the book
    # keeps them apart. Leaving the SIPs out showed each deposit as profit.
    contributed = float((book or {}).get("contributed") or 0) + float((book or {}).get("sip_total") or 0)
    withdrawn = float((book or {}).get("withdrawn") or 0)

    rows = (
        await session.scalars(
            select(PortfolioRun).where(PortfolioRun.book_id == cfg.variant).order_by(PortfolioRun.month)
        )
    ).all()
    curve = pa.growth_curve(
        [
            pa.MonthPoint(r.month, float(r.contribution), float(r.value_after), float(r.benchmark_value_after))
            for r in rows
        ]
    )
    flows = [(r.fill_date, -float(r.contribution)) for r in rows]
    last_run = rows[-1] if rows else None
    xirr = pd.xirr([*flows, (last_run.fill_date, float(last_run.value_after))]) if last_run else None
    bench_xirr = pd.xirr([*flows, (last_run.fill_date, float(last_run.benchmark_value_after))]) if last_run else None
    tax = (book or {}).get("tax") or {}
    return {
        "today": today.isoformat(),
        "variant": cfg.variant,
        "enabled": cfg.enabled,
        "mode": cfg.mode,
        "book": None
        if book is None
        else {
            "started_on": book.get("started_on"),
            "contributed": contributed,
            "withdrawn": withdrawn,
            "cash": cash,
            "value": round(value, 2),
            "gain": round(value + withdrawn - contributed, 2),
            "prices_as_of": as_of,
            "months": book.get("months") or {},
        },
        "holdings": holdings,
        "sectors": pa.sector_allocation(holdings, cash),
        "ledger": sorted(
            [{"kind": "CASH", **entry} for entry in (book or {}).get("cash_adjustments") or []]
            + [{"kind": "TAX_REFUND", **entry} for entry in tax.get("refunds") or []],
            key=lambda e: e["date"],
            reverse=True,
        ),
        "rule_curve": {
            "source": f"Paper book of {cfg.variant}: the same rule, filled monthly on paper.",
            "points": curve,
            "xirr": xirr,
            "benchmark_xirr": bench_xirr,
            "max_drawdown_pct": pa.max_drawdown_pct(curve),
        },
    }


class SleevePlanRequest(BaseModel):
    sleeves: list[dict]
    rebalance_day: int = 1
    reason: str = Field(min_length=10, max_length=300)


@router.get("/sleeves")
async def get_sleeves(session: DbSession, settings: AppSettings, _: CurrentUser) -> dict:
    """The saved sleeve split, its presets, and the blended targets from the last stored close."""
    from app.services import portfolio_analytics as pa
    from app.services import portfolio_live as pl

    row = await session.get(ApplicationSetting, pa.SLEEVES_KEY)
    try:
        plan = pa.SleevePlan.model_validate(row.value if row and isinstance(row.value, dict) else {})
    except ValidationError:
        plan = pa.SleevePlan()
    preview = await pr.preview(session, settings.upstox_nifty_benchmark_key, nifty200(), _today())
    picks = {v: [item["symbol"] for item in items] for v, items in (preview.get("variants") or {}).items()}
    live = await pl.live_settings(session)
    return {
        **plan.model_dump(),
        "preset": plan.preset(),
        "presets": [
            {"id": key, "label": pa.PRESET_LABELS[key], "sleeves": sleeves} for key, sleeves in pa.PRESETS.items()
        ],
        "targets": pa.blend_targets(plan, picks),
        "as_of": preview.get("as_of"),
        "live_variant": live.variant,
        "applies_to_live": False,
        "note": (
            "Planner only. The live desk keeps running the single rule in Live settings "
            f"({live.variant}) and rebalances on the first trading day on or after day {live.plan_from_day} of the month."
        ),
    }


@router.put("/sleeves")
async def save_sleeves(
    request: SleevePlanRequest,
    session: DbSession,
    user: User = Depends(require_roles(UserRole.ADMIN)),
) -> dict:
    """Save the sleeve split. Revisioned and audited; it does not change the live desk's plan."""
    from app.services import portfolio_analytics as pa

    try:
        plan = pa.SleevePlan(sleeves=request.sleeves, rebalance_day=request.rebalance_day)
    except ValidationError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, exc.errors()[0]["msg"]) from exc
    row = await session.get(ApplicationSetting, pa.SLEEVES_KEY)
    before = row.value if row and isinstance(row.value, dict) else {}
    after = plan.model_dump()
    if row is None:
        session.add(ApplicationSetting(key=pa.SLEEVES_KEY, value=after, updated_by_user_id=user.id))
    else:
        row.value, row.updated_by_user_id = after, user.id
    await record_revision(session, pa.SLEEVES_KEY, after, summarise(before, after), changed_by_user_id=user.id)
    session.add(
        AuditLog(
            user_id=user.id,
            event_type="settings.portfolio_sleeves_changed",
            metadata_json={"from": before, "to": after, "reason": request.reason},
        )
    )
    await session.commit()
    return {**after, "preset": plan.preset()}


# --- Monthly portfolio > Backtest ------------------------------------------------------


async def _research_gate_open(session, settings) -> bool:  # noqa: ANN001
    from datetime import UTC, datetime

    from app.services import research_jobs
    from app.services.trading_calendar import load_trading_calendar

    return research_jobs.research_allowed(datetime.now(UTC), await load_trading_calendar(session, settings)).open


async def _backtests_view(session, settings) -> dict:  # noqa: ANN001
    from app.services import portfolio_backtest as pbt

    gate_open = await _research_gate_open(session, settings)
    return {
        "variants": [
            {"id": key, "name": pd.VARIANTS[key].name, "study_name": study}
            for key, study in pbt.STUDY_NAMES.items()
            if key in pd.VARIANTS
        ],
        "earliest": pbt.EARLIEST.isoformat(),
        "today": _today().isoformat(),
        "research_window_open": gate_open,
        "note": pbt.NOTE,
        "runs": [pbt.view(job, gate_open) for job in await pbt.recent(session)],
    }


@router.get("/backtests")
async def portfolio_backtests(session: DbSession, settings: AppSettings, _user: CurrentUser) -> dict:
    """The rules that can be backtested and the last runs, newest first. Reads only."""
    return await _backtests_view(session, settings)


@router.post("/backtests")
async def queue_portfolio_backtest(
    request: dict,
    session: DbSession,
    settings: AppSettings,
    user: User = Depends(require_roles(UserRole.ADMIN)),
) -> dict:
    """Queue one backtest for the research VM. Research only: nothing reaches a broker or a setting."""
    from app.services import portfolio_backtest as pbt

    try:
        parsed = pbt.BacktestRequest.model_validate({**request, "end_date": request.get("end_date") or _today()})
    except ValidationError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, exc.errors()[0]["msg"]) from exc
    if parsed.end_date > _today():
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "The end date cannot be in the future.")
    try:
        await pbt.enqueue(session, user.id, parsed)
    except pbt.PortfolioBacktestError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    session.add(
        AuditLog(user_id=user.id, event_type="portfolio.backtest_queued", metadata_json=parsed.model_dump(mode="json"))
    )
    await session.commit()
    return await _backtests_view(session, settings)
