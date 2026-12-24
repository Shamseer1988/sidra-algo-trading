"""Strategies > Subscriptions: the intraday watchlist and benchmark. See ``app.services.watchlist_store``."""

from datetime import datetime

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field

from app.api.deps import AppSettings, CurrentUser, DbSession, require_roles
from app.db.models import ApplicationSetting, AuditLog, User, UserRole
from app.services import universe, watchlist_refresh, watchlist_store
from app.services.trading_calendar import MARKET_TIMEZONE, load_trading_calendar
from app.services.trading_symbols import resolve_script_names

router = APIRouter(prefix="/watchlist", tags=["Watchlist"])


class ShareView(BaseModel):
    instrument_key: str
    symbol: str
    name: str
    in_nifty200: bool
    # The NSE size index it is in; None when it is in none of them.
    index: str | None = None
    known: bool
    sector: str | None
    # Whether a strategy with live orders may evaluate this share. True for
    # every share when no live-eligible list is saved.
    live_eligible: bool = True


class BenchmarkOption(BaseModel):
    key: str
    name: str


class RefreshStatus(BaseModel):
    """The list of NSE's 500 most traded shares: see ``app.services.watchlist_refresh``."""

    automatic: bool
    as_of: str
    short_history: list[str]  # symbols without enough 1-minute candles for a volume rule


class WatchlistView(BaseModel):
    source: str  # "screen" or "server file"
    benchmark: str
    benchmark_name: str
    benchmarks: list[BenchmarkOption]
    shares: list[ShareView]
    applies: str
    max_shares: int
    updated_at: datetime | None
    live_max_shares: int = watchlist_store.LIVE_MAX_SHARES
    # None: every share above is live-eligible (no separate list saved).
    live_instruments: list[str] | None = None
    # Every share, and every share a refresh brings in later, was chosen for live.
    live_all: bool = False
    # Live strategies scan only this many of today's best-ranked shares; None when the daily ranking is off.
    live_ranked_to: int | None = None
    # The NIFTY 200 members, so the screen can add them all for paper strategies.
    nifty200: list[ShareView] = []
    refresh: RefreshStatus


class SearchResult(BaseModel):
    instrument_key: str
    symbol: str
    name: str
    in_nifty200: bool
    index: str | None = None
    source: str
    sector: str | None


class SaveRequest(BaseModel):
    instruments: list[str] = Field(min_length=1, max_length=watchlist_store.MAX_SHARES)
    benchmark: str
    reason: str = Field(min_length=1, max_length=300)
    # Set by the screen only after its confirmation popup, which says the live
    # strategy may trade an added share with real money.
    confirm: bool = False
    # The shares live strategies may evaluate. Left out, a saved live list is
    # kept (narrowed to shares still in the watchlist), so a save from an older
    # screen can never widen what live strategies see.
    live_instruments: list[str] | None = None
    # True: every listed share is live, now and after each refresh. Left out, the saved choice is kept.
    live_all: bool | None = None


def _applies_now() -> str:
    now = datetime.now(MARKET_TIMEZONE)
    if now.weekday() < 5 and (now.hour, now.minute) < watchlist_store.PRE_OPEN_CUTOFF:
        return "A change saved now applies from this morning's session (before 9:00 AM)."
    return "A change saved now applies from the next trading day; today's scan keeps the list it started with."


async def _view(session, settings) -> WatchlistView:  # noqa: ANN001
    saved = await watchlist_store.load(session)
    # Read again: right after a save the row's ``updated_at`` is set by the database and not loaded yet.
    row = await session.get(ApplicationSetting, watchlist_store.WATCHLIST_KEY, populate_existing=True)
    effective = watchlist_store.apply(settings, saved)
    keys = [k for k in watchlist_store.env_instruments(effective) if not watchlist_store.is_index(k)]
    names = await resolve_script_names(session, keys)
    benchmark = effective.upstox_nifty_benchmark_key
    live = watchlist_store.live_eligible(saved)
    refresh = await watchlist_refresh.status(session)
    shares = []
    for share in await watchlist_store.describe(keys, names):
        shares.append(ShareView(**share, live_eligible=live is None or share["instrument_key"] in live))
    return WatchlistView(
        live_instruments=sorted(live) if live is not None else None,
        live_all=bool(saved and saved.live_all),
        live_ranked_to=await universe.configured_universe_size(settings)
        if await universe.ranking_is_on(settings)
        else None,
        nifty200=[
            ShareView(
                instrument_key=member.instrument_token,
                symbol=member.symbol,
                name=member.name,
                in_nifty200=True,
                index=watchlist_store.index_of(member.instrument_token, member.symbol),
                known=True,
                sector=None
                if watchlist_store.sector_of(member.symbol).startswith("UNMAPPED:")
                else watchlist_store.sector_of(member.symbol),
                live_eligible=live is None or member.instrument_token in live,
            )
            for member in watchlist_store.nifty200()
        ],
        refresh=RefreshStatus(
            automatic=refresh["automatic"],
            as_of=refresh["as_of"],
            short_history=[s.symbol for s in shares if s.instrument_key in set(refresh["short_history"])],
        ),
        source="screen" if saved else "server file",
        benchmark=benchmark,
        benchmark_name=watchlist_store.BENCHMARKS.get(benchmark, benchmark.split("|", 1)[-1]),
        benchmarks=[BenchmarkOption(key=k, name=v) for k, v in watchlist_store.BENCHMARKS.items()],
        shares=shares,
        applies=_applies_now(),
        max_shares=watchlist_store.MAX_SHARES,
        updated_at=row.updated_at if row is not None and saved else None,
    )


@router.get("", response_model=WatchlistView)
async def watchlist(session: DbSession, settings: AppSettings, _: CurrentUser) -> WatchlistView:
    return await _view(session, settings)


@router.get("/search", response_model=list[SearchResult])
async def search(_: CurrentUser, q: str = Query(min_length=2, max_length=40)) -> list[SearchResult]:
    """Shares matching a symbol or a company name, with the full name to confirm against."""
    rows = []
    for listing in await watchlist_store.search(q):
        group = watchlist_store.sector_of(listing.symbol)
        rows.append(
            SearchResult(
                instrument_key=listing.instrument_key,
                symbol=listing.symbol,
                name=listing.name,
                in_nifty200=listing.in_nifty200,
                index=watchlist_store.index_of(listing.instrument_key, listing.symbol),
                source=listing.source,
                sector=None if group.startswith("UNMAPPED:") else group,
            )
        )
    return rows


@router.put("", response_model=WatchlistView)
async def save(
    request: SaveRequest,
    session: DbSession,
    settings: AppSettings,
    user: User = Depends(require_roles(UserRole.ADMIN)),
) -> WatchlistView:
    """Replace the watchlist and benchmark. Needs ``confirm`` and a reason."""
    if not request.confirm:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Confirm the change first.")
    previous = await watchlist_store.load(session)
    live = request.live_instruments
    live_all = request.live_all
    if live_all is None:
        live_all = live is None and previous is not None and previous.live_all
    if not live_all and live is None and previous is not None and previous.live_instruments is not None:
        wanted = set(request.instruments)
        live = [key for key in previous.live_instruments if key in wanted]
    try:
        saved = await watchlist_store.validate(request.instruments, request.benchmark, live, live_all)
    except watchlist_store.WatchlistError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from exc
    before = watchlist_store.apply(settings, previous)
    old_keys = set(watchlist_store.env_instruments(before))
    new_keys = set(saved.instruments)
    row = await session.get(ApplicationSetting, watchlist_store.WATCHLIST_KEY)
    if row is None:
        session.add(
            ApplicationSetting(key=watchlist_store.WATCHLIST_KEY, value=saved.model_dump(), updated_by_user_id=user.id)
        )
    else:
        row.value, row.updated_by_user_id = saved.model_dump(), user.id
    session.add(
        AuditLog(
            user_id=user.id,
            event_type="watchlist.updated",
            metadata_json={
                "added": sorted(new_keys - old_keys),
                "removed": sorted(old_keys - new_keys),
                "benchmark_from": before.upstox_nifty_benchmark_key,
                "benchmark_to": saved.benchmark,
                "count": len(saved.instruments),
                "live_eligible": None if saved.live_instruments is None else len(saved.live_instruments),
                "live_all": saved.live_all,
                "reason": request.reason,
            },
        )
    )
    await session.commit()
    return await _view(session, settings)


@router.delete("", response_model=WatchlistView)
async def use_server_file(
    session: DbSession, settings: AppSettings, user: User = Depends(require_roles(UserRole.ADMIN))
) -> WatchlistView:
    """Forget the saved list and benchmark; the server's ``.env`` applies again."""
    row = await session.get(ApplicationSetting, watchlist_store.WATCHLIST_KEY)
    if row is not None:
        await session.delete(row)
        session.add(AuditLog(user_id=user.id, event_type="watchlist.reset_to_env", metadata_json={}))
        await session.commit()
    return await _view(session, settings)


class RefreshPreview(BaseModel):
    as_of: str
    added: list[ShareView]
    removed: list[ShareView]
    count: int


class RefreshRequest(BaseModel):
    as_of: str  # the date the preview showed
    reason: str = Field(min_length=1, max_length=300)
    confirm: bool = False


class AutomaticRequest(BaseModel):
    enabled: bool


@router.post("/refresh/preview", response_model=RefreshPreview)
async def preview_refresh(
    session: DbSession, settings: AppSettings, _: User = Depends(require_roles(UserRole.ADMIN))
) -> RefreshPreview:
    """Rank from NSE's files and show what would change. Saves nothing."""
    try:
        change = await watchlist_refresh.plan(session, await load_trading_calendar(session, settings))
    except watchlist_refresh.RefreshError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    names = await resolve_script_names(session, change.removed)
    return RefreshPreview(
        as_of=change.as_of.isoformat(),
        added=[ShareView(**s, live_eligible=change.live_all) for s in await watchlist_store.describe(change.added)],
        removed=[ShareView(**s, live_eligible=False) for s in await watchlist_store.describe(change.removed, names)],
        count=len(change.instruments),
    )


@router.post("/refresh", response_model=WatchlistView)
async def apply_refresh(
    request: RefreshRequest,
    background: BackgroundTasks,
    session: DbSession,
    settings: AppSettings,
    user: User = Depends(require_roles(UserRole.ADMIN)),
) -> WatchlistView:
    """Save the previewed refresh, then load the new shares' candles in the background."""
    if not request.confirm:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Confirm the change first.")
    calendar = await load_trading_calendar(session, settings)
    try:
        change = await watchlist_refresh.plan(session, calendar)
        if change.as_of.isoformat() != request.as_of:
            raise watchlist_refresh.RefreshError("NSE has a newer day now. Refresh again to see it.")
        await watchlist_refresh.apply_plan(session, change, user=user, reason=request.reason)
    except watchlist_refresh.RefreshError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    background.add_task(watchlist_refresh.fill_history_quietly, settings, calendar)
    return await _view(session, settings)


@router.put("/refresh/automatic", response_model=WatchlistView)
async def set_automatic_refresh(
    request: AutomaticRequest,
    session: DbSession,
    settings: AppSettings,
    user: User = Depends(require_roles(UserRole.ADMIN)),
) -> WatchlistView:
    await watchlist_refresh.set_automatic(session, request.enabled, user)
    return await _view(session, settings)
