"""Build the broker adapter a live order would travel through.

Two functions, in their own module, for one reason: this is the single place
where a client capable of placing an order comes into existence. Anything that
can submit has to go through here, which makes the question "what in this system
can reach a broker with intent" answerable by looking at who imports this module.

**The broker is chosen from the database, not from configuration.** An operator
picks it in admin settings, and the default is ``NONE`` — which is a refusal, not
a fallback. A gateway that quietly defaulted to whichever broker had credentials
would send an order to a broker nobody selected, and the operator would find out
from a contract note.

``live_order_adapter`` can place orders; ``live_report_adapter`` cannot. They are
separate so that reconciliation, recovery and the shadow evaluator — all of which
only read — hold something that has no ``submit`` at all, rather than holding a
submitting client and being trusted not to use it.

A fresh login per call is deliberate. The paths that need submission are
human-paced — an operator approving one order — so there is nothing to gain from
caching, and a token obtained moments before use is one fewer thing that can be
stale at the moment it matters. The shadow evaluator, which runs per signal,
caches its own read-only session separately.
"""

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.db.models import ApplicationSetting
from app.services.broker_adapter import (
    BROKER_FIRSTOCK,
    BROKER_FYERS,
    BROKER_UPSTOX,
    SUPPORTED_BROKERS,
    BrokerAdapter,
    FirstockAdapter,
    FyersAdapter,
    UpstoxAdapter,
)
from app.services.desk_accounts import desk_needs_broker
from app.services.desks import INTRADAY_DESK, SWING_DESK, normalise_desk


class BrokerNotSelectedError(RuntimeError):
    """No broker is selected, or the selected one cannot be reached.

    A distinct type so callers can tell "nobody has chosen a broker" apart from
    "the broker refused us", and so neither can be mistaken for a submission
    that failed at the exchange.
    """


async def selected_live_broker(session: AsyncSession, desk: str = INTRADAY_DESK) -> str:
    """Which broker an operator selected for this desk, from the trading controls.

    Read here rather than passed in, so that every submission path resolves it
    the same way and a caller cannot supply a broker the operator did not pick.
    The intraday desk uses ``live_broker``; the portfolio (swing) desk uses
    ``portfolio_live_broker``, where SAME means ``live_broker``.
    """
    # Imported inside the function: the settings route imports the live modules
    # for its own types, and a module-level import would close the cycle.
    from app.api.routes.settings import DEFAULT_TRADING_CONTROLS, TRADING_KEY, TradingControls, desk_routes

    setting = await session.get(ApplicationSetting, TRADING_KEY)
    controls = TradingControls.model_validate(setting.value if setting else DEFAULT_TRADING_CONTROLS)
    intraday, portfolio = desk_routes(controls.model_dump())
    return portfolio if normalise_desk(desk) == SWING_DESK else intraday


async def upstox_account_for(session: AsyncSession, desk: str = INTRADAY_DESK) -> str:
    """Which Upstox account this desk's orders go to: "1" or "2" (Settings > Desks & Trading).

    ``intraday_upstox_account`` SAME is the active (market data) account;
    ``swing_upstox_account`` SAME is the intraday desk's. Raises when the active
    account cannot be read, rather than guess one.
    """
    from app.api.routes.settings import DEFAULT_TRADING_CONTROLS, TRADING_KEY, TradingControls
    from app.services import upstox_accounts

    active = await upstox_accounts.active_account()
    setting = await session.get(ApplicationSetting, TRADING_KEY)
    controls = TradingControls.model_validate(setting.value if setting else DEFAULT_TRADING_CONTROLS)
    intraday = upstox_accounts.resolve_account(controls.intraday_upstox_account, active)
    if normalise_desk(desk) != SWING_DESK:
        return intraday
    return upstox_accounts.resolve_account(controls.swing_upstox_account, intraday)


async def _live_routes(session: AsyncSession) -> list[tuple[str, str, str | None]]:
    """(desk, broker, Upstox account) for each separate book a desk needs today, intraday's first."""
    out: list[tuple[str, str, str | None]] = []
    for desk in (INTRADAY_DESK, SWING_DESK):
        broker = (await selected_live_broker(session, desk) or "").strip().upper()
        if broker not in SUPPORTED_BROKERS or not await desk_needs_broker(session, desk):
            continue
        account = await upstox_account_for(session, desk) if broker == BROKER_UPSTOX else None
        if (broker, account) not in [(b, a) for _, b, a in out]:
            out.append((desk, broker, account))
    return out


async def upstox_accounts_in_use(session: AsyncSession) -> list[str]:
    """Every Upstox account that must be logged in today, the active one first.

    The active account is always listed: it carries the market data, which paper
    trading needs too. The other is listed only while a desk on it needs its
    broker (``desk_accounts.desk_needs_broker``).
    """
    from app.services import upstox_accounts

    accounts = [await upstox_accounts.active_account()]
    for _, _, account in await _live_routes(session):
        if account is not None and account not in accounts:
            accounts.append(account)
    return accounts


async def upstox_report_client(settings: Settings, session: AsyncSession, desk: str = INTRADAY_DESK):  # noqa: ANN201
    """A read-only Upstox client on this desk's own account. Raises when that account is not logged in."""
    return await _upstox_client(settings, submitting=False, account=await _named_account(session, desk))


async def upstox_token_for(settings: Settings, session: AsyncSession, desk: str = INTRADAY_DESK) -> str | None:
    """Today's token of the account this desk trades on, or None."""
    from app.services.upstox_oauth import load_access_token

    return await load_access_token(settings, await _named_account(session, desk))


async def _named_account(session: AsyncSession, desk: str) -> str | None:
    """The desk's account, or None when it is the active one: that client is built with no account named."""
    from app.services import upstox_accounts

    account = await upstox_account_for(session, desk)
    return None if account == await upstox_accounts.active_account() else account


async def brokers_in_use(session: AsyncSession) -> list[str]:
    """Every broker a desk currently sends orders to, intraday's first, no NONE."""
    out: list[str] = []
    for desk in (INTRADAY_DESK, SWING_DESK):
        broker = (await selected_live_broker(session, desk) or "").strip().upper()
        if broker in SUPPORTED_BROKERS and broker not in out:
            out.append(broker)
    return out


def _require_supported(broker: str) -> str:
    normalized = (broker or "").strip().upper()
    if normalized not in SUPPORTED_BROKERS:
        raise BrokerNotSelectedError(
            f"No live broker is selected (live_broker is {normalized or 'unset'}). "
            "Choose one in admin settings before anything can be sent."
        )
    return normalized


async def _upstox_client(settings: Settings, *, submitting: bool, account: str | None = None):  # noqa: ANN202
    """A client on ``account``'s token, with that account's own settings (the active account when None)."""
    from app.services import upstox_accounts
    from app.services.credential_store import account_settings
    from app.services.upstox_oauth import load_access_token
    from app.services.upstox_orders import UpstoxOrderClient, UpstoxReportClient, UpstoxSession

    if account is not None:
        settings = await account_settings(settings, account)
    token = await load_access_token(settings, account)
    if not token:
        named = f"Upstox {upstox_accounts.LABELS[account]}" if account else "Upstox"
        raise BrokerNotSelectedError(f"{named} has no stored access token; log it in before trading.")
    broker_session = UpstoxSession(access_token=token)
    factory = UpstoxOrderClient if submitting else UpstoxReportClient
    return factory(settings, broker_session)


async def screen_settings(settings: Settings, broker: str) -> Settings:
    """The Connections-screen credentials for Fyers or Firstock, layered over ``.env``.

    Only these two brokers: their credentials are entered on the screen, and a
    gateway that read ``.env`` alone would trade on whatever the file held while
    the screen showed something else. Upstox keeps its own account handling.
    """
    from app.services import credential_store

    provider = credential_store.FYERS_APP if broker == BROKER_FYERS else credential_store.FIRSTOCK_APP
    return credential_store.apply(settings, provider, await credential_store.load_saved(settings, provider))


async def _fyers_client(settings: Settings, *, submitting: bool):  # noqa: ANN202
    from app.services.fyers_auth import load_access_token
    from app.services.fyers_orders import FyersOrderClient, FyersReportClient, FyersSession

    settings = await screen_settings(settings, BROKER_FYERS)
    token = await load_access_token(settings)
    if not token or not settings.fyers_app_id:
        raise BrokerNotSelectedError("Fyers has no valid access token; log in to Fyers on the Connections screen.")
    factory = FyersOrderClient if submitting else FyersReportClient
    return factory(settings, FyersSession(app_id=settings.fyers_app_id, access_token=token))


async def _firstock_client(settings: Settings, *, submitting: bool):  # noqa: ANN202
    from app.services.firstock.client import FirstockClient
    from app.services.firstock.orders import FirstockOrderClient, FirstockReportClient

    settings = await screen_settings(settings, BROKER_FIRSTOCK)
    if not settings.firstock_is_configured:
        raise BrokerNotSelectedError("Firstock credentials are not configured")
    broker_session = await FirstockClient(settings).login()
    factory = FirstockOrderClient if submitting else FirstockReportClient
    return factory(settings, broker_session)


async def _adapter(
    settings: Settings,
    session: AsyncSession,
    broker: str | None,
    *,
    submitting: bool,
    desk: str = INTRADAY_DESK,
) -> BrokerAdapter:
    name = _require_supported(broker if broker is not None else await selected_live_broker(session, desk))
    if name == BROKER_UPSTOX:
        # The desk's own account, which need not be the one the market data comes from.
        named = await _named_account(session, desk)
        return UpstoxAdapter(await _upstox_client(settings, submitting=submitting, account=named))
    if name == BROKER_FIRSTOCK:
        return FirstockAdapter(await _firstock_client(settings, submitting=submitting), session)
    if name == BROKER_FYERS:
        return FyersAdapter(await _fyers_client(settings, submitting=submitting), session)
    # Unreachable while SUPPORTED_BROKERS and this branch agree. Kept so that
    # adding a broker to the set without adding it here refuses rather than
    # falling through to whichever adapter happened to be last.
    raise BrokerNotSelectedError(f"Broker {name} has no adapter")


async def live_order_adapter(
    settings: Settings,
    session: AsyncSession,
    broker: str | None = None,
    *,
    desk: str = INTRADAY_DESK,
) -> BrokerAdapter:
    """Authenticate and return a submission-capable adapter.

    Raises rather than returning None. A caller that forgot to check a None
    would proceed as though it had an adapter; a raise cannot be ignored by
    accident. ``desk`` picks that desk's broker when ``broker`` is not given.
    """
    return await _adapter(settings, session, broker, submitting=True, desk=desk)


async def live_report_adapter(
    settings: Settings,
    session: AsyncSession,
    broker: str | None = None,
    *,
    desk: str = INTRADAY_DESK,
) -> BrokerAdapter:
    """Authenticate and return a read-only adapter.

    The client underneath has no placement method at all, so reconciliation and
    recovery cannot place an order however they are edited. That matters most
    during recovery, where the thing being resolved is an order that may already
    exist: code that could send one there turns an uncertain order into two.
    """
    return await _adapter(settings, session, broker, submitting=False, desk=desk)


async def live_report_adapters(settings: Settings, session: AsyncSession) -> list[BrokerAdapter]:
    """One read-only adapter per book a desk needs today, intraday's first.

    For reconciliation: with the desks on two brokers or two Upstox accounts,
    checking only one would leave the other's orders and positions unchecked.
    A desk that can send nothing and holds nothing is left out, so its account
    need not log in. Raises ``BrokerNotSelectedError`` when no desk has a
    broker, and lets a login failure on any of them propagate: a book that
    cannot be read is a reason not to trade, not one to skip.
    """
    routes = await _live_routes(session)
    if not routes:
        # Nothing live on either desk. The check still runs, on the first
        # broker chosen; for Upstox that is the account the market data uses,
        # the one that logs in whatever the desks do.
        brokers = await brokers_in_use(session)
        if not brokers:
            _require_supported(await selected_live_broker(session))
        if brokers[0] == BROKER_UPSTOX:
            return [UpstoxAdapter(await _upstox_client(settings, submitting=False))]
        return [await _adapter(settings, session, brokers[0], submitting=False)]
    adapters = []
    two_accounts = sum(broker == BROKER_UPSTOX for _, broker, _ in routes) > 1
    for desk, broker, _ in routes:
        adapter = await _adapter(settings, session, broker, submitting=False, desk=desk)
        if two_accounts and broker == BROKER_UPSTOX:
            # Each Upstox account is its own book: tag which desk's orders it holds, so
            # reconciliation checks each only against its own submissions.
            adapter.desk = desk
        adapters.append(adapter)
    return adapters
