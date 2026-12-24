"""Phase 4: each desk sends orders to its own broker.

The claims:

1. With ``portfolio_live_broker`` at its default (SAME), every desk resolves to
   ``live_broker`` exactly as before. Nothing changes until an operator splits
   them.
2. When split, the portfolio desk's orders go to its broker, fills are read from
   the broker each order was sent to, and the reconcile checks every broker in
   use. It is safe to trade only if every one of them is.
3. Moving a desk to another broker is refused while that could strand an open
   position. Moving it to NONE (the stop lever) never is.
"""

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from app.api.routes import settings as settings_routes
from app.api.routes.settings import DEFAULT_TRADING_CONTROLS, TradingControls, broker_change_refusal, desk_routes
from app.services import live_execution_gateway as gateway
from app.services import live_fills, live_reconciliation
from app.services.desks import INTRADAY_DESK, SWING_DESK
from app.services.live_reconciliation import (
    BLOCKING,
    REVIEW,
    Finding,
    LiveReconciliationReport,
    reconcile_brokers,
)


def controls(**values) -> dict:
    return TradingControls.model_validate({**DEFAULT_TRADING_CONTROLS, **values}).model_dump()


# --- 1. defaults are today's behaviour -------------------------------------------------


def test_same_follows_live_broker_and_is_the_default():
    assert DEFAULT_TRADING_CONTROLS["portfolio_live_broker"] == "SAME"
    assert desk_routes(controls(live_broker="UPSTOX")) == ("UPSTOX", "UPSTOX")
    assert desk_routes(controls(live_broker="NONE")) == ("NONE", "NONE")
    # a row saved before the setting existed
    assert desk_routes({"live_broker": "UPSTOX"}) == ("UPSTOX", "UPSTOX")


def test_a_split_routes_each_desk_and_bad_values_are_refused():
    assert desk_routes(controls(live_broker="UPSTOX", portfolio_live_broker="fyers")) == ("UPSTOX", "FYERS")
    assert desk_routes(controls(live_broker="UPSTOX", portfolio_live_broker="NONE")) == ("UPSTOX", "NONE")
    with pytest.raises(ValueError, match="portfolio_live_broker"):
        controls(portfolio_live_broker="ZERODHA")


# --- 2. routing ------------------------------------------------------------------------


@pytest.fixture
def routes(monkeypatch):
    """Point the gateway at a given (intraday, portfolio) pair without the database."""
    # "active": the intraday desk's Upstox account; "swing": the swing desk's.
    state = {"routes": ("UPSTOX", "UPSTOX"), "active": "1", "intraday": None, "swing": "1"}
    state["needed"] = {INTRADAY_DESK, SWING_DESK}

    async def selected(_session, desk=INTRADAY_DESK):
        intraday, portfolio = state["routes"]
        return portfolio if desk == SWING_DESK else intraday

    async def client(_settings, *, submitting, account=None):
        return SimpleNamespace(submitting=submitting, account=account)

    async def account_for(_session, desk=INTRADAY_DESK):
        return state["swing"] if desk == SWING_DESK else state["intraday"] or state["active"]

    async def active():
        return state["active"]

    async def needed(_session, desk):
        return desk in state["needed"]

    monkeypatch.setattr(gateway, "desk_needs_broker", needed)
    monkeypatch.setattr(gateway, "upstox_account_for", account_for)
    monkeypatch.setattr("app.services.upstox_accounts.active_account", active)
    monkeypatch.setattr(gateway, "selected_live_broker", selected)
    monkeypatch.setattr(gateway, "_upstox_client", client)
    monkeypatch.setattr(gateway, "_fyers_client", client)
    monkeypatch.setattr(gateway, "_firstock_client", client)
    return state


async def test_each_desk_gets_its_own_broker(routes):
    routes["routes"] = ("UPSTOX", "FYERS")
    assert (await gateway.live_order_adapter(None, None)).name == "UPSTOX"
    assert (await gateway.live_order_adapter(None, None, desk=SWING_DESK)).name == "FYERS"
    # an explicit broker (recovery of a recorded order) still wins over the desk
    assert (await gateway.live_report_adapter(None, None, "UPSTOX", desk=SWING_DESK)).name == "UPSTOX"


async def test_unsplit_desks_use_one_broker(routes):
    routes["routes"] = ("UPSTOX", "UPSTOX")
    assert await gateway.brokers_in_use(None) == ["UPSTOX"]
    assert [a.name for a in await gateway.live_report_adapters(None, None)] == ["UPSTOX"]


async def test_split_desks_reconcile_both_brokers_intraday_first(routes):
    routes["routes"] = ("UPSTOX", "FYERS")
    adapters = await gateway.live_report_adapters(None, None)
    assert [a.name for a in adapters] == ["UPSTOX", "FYERS"]
    assert all(a._client.submitting is False for a in adapters)


async def test_a_desk_on_none_is_not_read_and_no_broker_at_all_refuses(routes):
    routes["routes"] = ("UPSTOX", "NONE")
    assert await gateway.brokers_in_use(None) == ["UPSTOX"]
    routes["routes"] = ("NONE", "NONE")
    with pytest.raises(gateway.BrokerNotSelectedError):
        await gateway.live_report_adapters(None, None)
    with pytest.raises(gateway.BrokerNotSelectedError):
        await gateway.live_order_adapter(None, None, desk=SWING_DESK)


async def test_fills_are_read_from_the_broker_each_order_was_sent_to(monkeypatch):
    rows = [
        SimpleNamespace(broker="UPSTOX", name="a", desk="INTRADAY"),
        SimpleNamespace(broker="FYERS", name="b", desk="SWING"),
        SimpleNamespace(broker="", name="c", desk=None),
    ]

    class Result:
        def all(self):
            return rows

    class Session:
        async def scalars(self, _query):
            return Result()

        async def commit(self):
            pass

    asked: list = []

    async def report_adapter(_settings, _session, broker=None, **_kw):
        asked.append(broker)
        return SimpleNamespace(normalised_orders=_orders(broker))

    def _orders(broker):
        async def read():
            return [broker]

        return read

    seen: dict = {}

    def record(submissions, orders):
        seen[orders[0]] = [s.name for s in submissions]
        return len(submissions)

    monkeypatch.setattr(gateway, "live_report_adapter", report_adapter)
    monkeypatch.setattr(live_fills, "record_fills", record)
    changed = await live_fills.sweep_session_fills(None, Session(), datetime.now(UTC).date())
    assert changed == 3
    assert sorted(asked, key=str) == sorted(["UPSTOX", "FYERS", None], key=str)
    assert seen == {"UPSTOX": ["a"], "FYERS": ["b"], None: ["c"]}


# --- reconcile merge -------------------------------------------------------------------


def report(*findings: Finding, safe: bool = True, external: int = 0) -> LiveReconciliationReport:
    blocking = any(f.severity == BLOCKING for f in findings)
    return LiveReconciliationReport(
        status="CLEAN" if not findings else ("BLOCKED" if blocking else "REQUIRES_REVIEW"),
        safe_to_trade=safe and not blocking,
        internal_orders=2,
        external_orders=external,
        unknown_orders=0,
        checked_at=datetime.now(UTC),
        findings=list(findings),
    )


def patch_reconcile(monkeypatch, by_broker: dict[str, LiveReconciliationReport]) -> list:
    calls: list = []

    async def fake(_session, adapter, *, only_this_broker=False):
        calls.append((adapter.name, only_this_broker))
        return by_broker[adapter.name]

    monkeypatch.setattr(live_reconciliation, "reconcile_live_execution", fake)
    return calls


async def test_one_broker_is_reconciled_exactly_as_before(monkeypatch):
    calls = patch_reconcile(monkeypatch, {"UPSTOX": report()})
    merged = await reconcile_brokers(None, [SimpleNamespace(name="UPSTOX")])
    assert calls == [("UPSTOX", False)] and merged.safe_to_trade


async def test_two_brokers_are_safe_only_if_both_are(monkeypatch):
    unknown = Finding(kind="UNKNOWN_SUBMISSION", severity=BLOCKING, detail="no outcome", oms_order_id="o1")
    untracked = Finding(
        kind="UNTRACKED_BROKER_ORDER", severity=BLOCKING, detail="working order", broker_order_number="9"
    )
    note = Finding(kind="MISSING_AT_BROKER", severity=REVIEW, detail="gone", broker_order_number="7")
    calls = patch_reconcile(
        monkeypatch,
        {"UPSTOX": report(unknown, note, external=3), "FYERS": report(unknown, untracked, external=2)},
    )
    merged = await reconcile_brokers(None, [SimpleNamespace(name="UPSTOX"), SimpleNamespace(name="FYERS")])
    assert calls == [("UPSTOX", True), ("FYERS", True)]
    assert merged.safe_to_trade is False and merged.status == "BLOCKED"
    details = [f.detail for f in merged.findings]
    # our own unresolved order is listed once, not once per broker
    assert details.count("no outcome") == 1 and merged.unknown_orders == 1
    assert "[FYERS] working order" in details and "[UPSTOX] gone" in details
    assert merged.external_orders == 5


async def test_two_clean_brokers_are_clean(monkeypatch):
    patch_reconcile(monkeypatch, {"UPSTOX": report(), "FYERS": report()})
    merged = await reconcile_brokers(None, [SimpleNamespace(name="UPSTOX"), SimpleNamespace(name="FYERS")])
    assert merged.safe_to_trade and merged.status == "CLEAN"


# --- 3. changing the routing -----------------------------------------------------------


@pytest.fixture
def refusal(monkeypatch):
    state = {"reason": "Live trades are still open: SBIN."}

    async def switch_refusal(_session, _settings, _now=None):
        return state["reason"]

    async def active():
        return "1"

    monkeypatch.setattr("app.services.upstox_accounts.switch_refusal", switch_refusal)
    monkeypatch.setattr("app.services.upstox_accounts.active_account", active)
    return state


async def test_no_routing_change_is_never_refused(refusal):
    before = controls(live_broker="UPSTOX")
    # SAME -> UPSTOX names the broker it already used: the route did not move
    after = controls(live_broker="UPSTOX", portfolio_live_broker="UPSTOX", daily_loss_limit=500)
    assert await broker_change_refusal(None, before, after) is None


async def test_moving_a_desk_waits_for_a_safe_moment(refusal):
    before = controls(live_broker="UPSTOX")
    after = controls(live_broker="UPSTOX", portfolio_live_broker="FYERS")
    reason = await broker_change_refusal(None, before, after)
    assert reason is not None and "SBIN" in reason and reason.startswith("Broker routing cannot change now")
    refusal["reason"] = None
    assert await broker_change_refusal(None, before, after) is None


async def test_moving_to_none_is_always_allowed(refusal):
    before = controls(live_broker="UPSTOX", portfolio_live_broker="FYERS")
    assert await broker_change_refusal(None, before, controls(live_broker="NONE", portfolio_live_broker="NONE")) is None
    # but NONE back to a broker is a move like any other
    assert await broker_change_refusal(None, controls(live_broker="NONE"), controls(live_broker="UPSTOX")) is not None


def test_the_setting_is_on_the_settings_screen():
    from app.services.settings_catalog import TRADING_CONTROL_SPECS

    spec = next(item for item in TRADING_CONTROL_SPECS if item.key == "portfolio_live_broker")
    assert spec.choices[0] == "SAME" and "NONE" in spec.choices
    assert settings_routes.PORTFOLIO_BROKERS == settings_routes.LIVE_BROKERS | {"SAME"}


# --- 3. the swing desk on its own Upstox account (7 Dec 2026) ------------------------------


async def test_the_swing_desk_on_the_other_upstox_account_gets_that_accounts_client(routes):
    routes.update(routes=("UPSTOX", "UPSTOX"), active="1", swing="2")
    intraday = await gateway.live_order_adapter(None, None)
    swing = await gateway.live_order_adapter(None, None, desk=SWING_DESK)
    # the intraday client is built exactly as before: no account named, so the active one
    assert intraday._client.account is None
    assert swing._client.account == "2"


async def test_a_swing_desk_sharing_the_active_account_is_built_as_before(routes):
    routes.update(routes=("UPSTOX", "UPSTOX"), active="2", swing="2")
    assert (await gateway.live_order_adapter(None, None, desk=SWING_DESK))._client.account is None


async def test_two_upstox_accounts_are_both_reconciled_read_only(routes):
    routes.update(routes=("UPSTOX", "UPSTOX"), active="1", swing="2")
    adapters = await gateway.live_report_adapters(None, None)
    assert [(a.name, a._client.account) for a in adapters] == [("UPSTOX", None), ("UPSTOX", "2")]
    assert all(a._client.submitting is False for a in adapters)
    assert await gateway.upstox_accounts_in_use(None) == ["1", "2"]


async def test_a_swing_desk_off_upstox_adds_no_account(routes):
    routes.update(routes=("UPSTOX", "FYERS"), active="1", swing="2")
    assert await gateway.upstox_accounts_in_use(None) == ["1"]
    assert [a.name for a in await gateway.live_report_adapters(None, None)] == ["UPSTOX", "FYERS"]


# --- 4. market data, intraday and swing each on their own account (24 Dec 2026) ----------------


async def test_the_intraday_desk_can_trade_on_the_account_the_data_does_not_come_from(routes):
    routes.update(active="1", intraday="2", swing="1")
    assert (await gateway.live_order_adapter(None, None))._client.account == "2"
    adapters = await gateway.live_report_adapters(None, None)
    assert [(a.desk, a._client.account) for a in adapters] == [(INTRADAY_DESK, "2"), (SWING_DESK, None)]


async def test_a_desk_that_needs_no_broker_asks_for_no_login_and_blocks_nothing(routes):
    """24 Dec 2026: swing on Account 2, nothing live, and two failure messages every morning."""
    routes.update(active="1", swing="2", needed={INTRADAY_DESK})
    assert await gateway.upstox_accounts_in_use(None) == ["1"]
    assert [a._client.account for a in await gateway.live_report_adapters(None, None)] == [None]


async def test_with_nothing_live_the_morning_check_reads_the_market_data_account(routes):
    routes.update(active="1", intraday="2", swing="2", needed=set())
    assert await gateway.upstox_accounts_in_use(None) == ["1"]
    assert [a._client.account for a in await gateway.live_report_adapters(None, None)] == [None]


async def test_two_desks_sharing_one_account_are_one_book(routes):
    routes.update(active="1", intraday="2", swing="2")
    assert await gateway.upstox_accounts_in_use(None) == ["1", "2"]
    adapters = await gateway.live_report_adapters(None, None)
    assert [a._client.account for a in adapters] == ["2"]
    assert getattr(adapters[0], "desk", None) is None
