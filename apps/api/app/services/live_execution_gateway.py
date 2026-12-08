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
    """Which Upstox account this desk's orders go to: "1" or "2".

    The intraday desk always uses the active account (Settings > Connections),
    as it always has. The swing desk uses ``swing_upstox_account``: SAME (the
    default) follows the active account, "1" or "2" names one outright. Raises
    when the active account cannot be read, rather than guess one.
    """
    from app.api.routes.settings import DEFAULT_TRADING_CONTROLS, TRADING_KEY, TradingControls
    from app.services import upstox_accounts

    active = await upstox_accounts.active_account()
    if normalise_desk(desk) != SWING_DESK:
        return active
    setting = await session.get(ApplicationSetting, TRADING_KEY)
    controls = TradingControls.model_validate(setting.value if setting else DEFAULT_TRADING_CONTROLS)
    return upstox_accounts.resolve_swing_account(controls.swing_upstox_account, active)


async def upstox_accounts_in_use(session: AsyncSession) -> list[str]:
    """Every Upstox account a desk sends orders to, the active one first.

    The active account is always listed: it also carries the market-data feed,
    which every desk depends on whether or not it trades on Upstox.
    """
    from app.services import upstox_accounts

    accounts = [await upstox_accounts.active_account()]
    if (await selected_live_broker(session, SWING_DESK) or "").strip().upper() == BROKER_UPSTOX:
        swing = await upstox_account_for(session, SWING_DESK)
        if swing not in accounts:
            accounts.append(swing)
    return accounts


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
        # The desk's own account: the swing desk may trade on the account that is
        # not active. The intraday desk resolves to the active account, so its
        # client is built exactly as before (no account named).
        named = None
        if normalise_desk(desk) == SWING_DESK:
            from app.services import upstox_accounts

            account = await upstox_account_for(session, desk)
            # On the active account the client is built exactly as the intraday
            # desk's is; only the other account is named.
            named = None if account == await upstox_accounts.active_account() else account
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
    """One read-only adapter per broker a desk sends orders to, intraday's first.

    For reconciliation: with the desks on two brokers, checking only one would
    leave the other account's orders and positions unchecked. Raises
    ``BrokerNotSelectedError`` when no desk has a broker, as the single-broker
    call does, and lets a login failure on any of them propagate: a broker that
    cannot be read is a reason not to trade, not one to skip.
    """
    brokers = await brokers_in_use(session)
    if not brokers:
        _require_supported(await selected_live_broker(session))
    adapters = [await _adapter(settings, session, broker, submitting=False) for broker in brokers]
    # Two Upstox accounts are two books: the swing desk's account, when it is not
    # the active one, is read too, or its orders and positions go unchecked.
    accounts = await upstox_accounts_in_use(session)
    if len(accounts) > 1:
        # Each Upstox account is its own book: tag which desk's orders it holds, so
        # reconciliation checks Account 1 and Account 2 only against their own submissions.
        for adapter in adapters:
            if adapter.name == BROKER_UPSTOX and getattr(adapter, "desk", None) is None:
                adapter.desk = INTRADAY_DESK
        swing = await _adapter(settings, session, BROKER_UPSTOX, submitting=False, desk=SWING_DESK)
        swing.desk = SWING_DESK
        adapters.append(swing)
    return adapters
