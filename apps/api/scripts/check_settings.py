"""Every setting that governs a live trade, read back and checked against itself.

``audit_deployment.py`` answers "is this deployment capable of trading". This
answers a narrower question an operator asks far more often: **are the numbers
I set actually the numbers that will be used, and do they agree with each
other?**

The difference matters because the settings interact. A daily budget below
(risk per trade x trade ceiling) silently caps the number of trades. A loss
stop smaller than the worst case of several positions open at once can be
overshot by a single market move before it can latch. A per-strategy value
overrides an account one without saying so. None of those is an error anywhere;
each is a number quietly meaning something other than what was typed.

Section 6 answers the question that replaced those once the live path got its
own caps: one number, two accounts. maximum_open_positions is three positions
in the paper ledger *and* three at the broker, counted from different sources
that need not agree -- so a day can end on one and not the other, and an
operator reading one figure was reading the wrong account's.

Read-only. It changes nothing and is safe to run during a session.
"""

import asyncio
import sys
from datetime import time
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.db.models import ApplicationSetting  # noqa: E402
from app.db.session import SessionLocal  # noqa: E402
from app.services.exit_rules import BREAKEVEN_AT_R, NO_TRAIL  # noqa: E402
from app.services.live_usage import cap_lines, live_usage  # noqa: E402
from app.services.settings_history import changed_on, revision_history  # noqa: E402
from app.services.trade_counter import first_live_order_at  # noqa: E402
from app.services.trading_calendar import MARKET_TIMEZONE  # noqa: E402

OK, WARN, BAD = (
    "[OK]  ",
    "[WARN]",
    "[BAD] ",
)

# The saved controls section 6's two halves are built from. A save that moves
# one of these mid-session leaves the "used" side describing orders sized under
# the old figure and the "allowed" side describing the new one.
PORTFOLIO_LIMITS = (
    "account_capital",
    "risk_per_trade_percent",
    "maximum_daily_risk_percent",
    "maximum_open_positions",
    "maximum_open_exposure_percent",
    "intraday_leverage_enabled",
    "intraday_leverage_multiplier",
    "universe_min_share_price",
    "universe_max_share_price",
    "daily_loss_limit",
    "daily_profit_target",
)


def sizing_room(controls) -> Decimal:  # noqa: ANN001 - the settings model, imported inside main
    """The risk per share the sizer divides the budget by, as a fraction of the
    entry price. Wider than the stop, which is why this exists.

    A LIMIT entry is sized from the price the order may fill at, not the price
    the signal named: ``entry_pricing.plan_entry`` computes
    ``room = |entry - stop| + drift`` and then ``floor(budget / room)``. This
    script printed ``budget / stop``, so every exposure figure it reported was
    overstated by the drift -- it read 12,500 where two real trades came in at
    about 11,364.

    The same ``min()`` the engine takes, with both ceilings written as a
    fraction of the entry price so that no share price is needed: the percent
    cap is one already, and the R cap is the stop distance times its multiple.
    Zero means that ceiling is off, exactly as there.
    """
    floor = Decimal(str(controls.min_stop_distance_percent)) / 100
    # A MARKET entry is not capped or re-sized: it is sent for the quantity the
    # signal carried, at the stop the signal named.
    if str(getattr(controls, "live_entry_order_type", "")).upper() != "LIMIT":
        return floor
    cap_percent = Decimal(str(getattr(controls, "entry_slippage_cap_percent", 0) or 0)) / 100
    cap_r = Decimal(str(getattr(controls, "entry_slippage_cap_r", 0) or 0))
    drifts = [value for value in (cap_percent, floor * cap_r) if value > 0]
    return floor + (min(drifts) if drifts else Decimal("0"))


def best_reward_multiple(stored: list, account_rr: float) -> tuple[Decimal, str]:
    """The highest reward:risk any enabled strategy will actually take.

    Not the account's ``minimum_rr``. Every strategy writes its own into the
    effective controls unconditionally -- section 5 says so in as many words --
    so the account figure governs nothing. A profit target judged against it
    would warn about a target the strategies can reach, or stay silent about
    one they cannot, and either way the warning would be about a number no
    trade is sized from.

    The highest rather than the average, because the test below is whether the
    target is reachable *at all*: a day of the best strategy's trades is the
    best day available, and a target above that can never fire.
    """
    from app.services.strategy_registry import StrategyConfiguration

    found: list[tuple[float, str]] = []
    for item in stored:
        try:
            configuration = StrategyConfiguration.model_validate(item)
        except Exception:  # an unreadable row is reported by section 5, not here
            continue
        if configuration.enabled:
            found.append((configuration.minimum_rr, configuration.name[:30]))
    if not found:
        return Decimal(str(account_rr)), "the account's minimum_rr, as no enabled strategy could be read"
    reward, name = max(found)
    return Decimal(str(reward)), f"{name}, whose {reward} reward:risk is the highest of any enabled strategy"


def best_day_available(
    *, per_trade: Decimal, ceiling: int, funded: int, stored: list, account_rr: float
) -> tuple[Decimal, str]:
    """The most a day can make if every trade the settings permit hits target.

    Optimistic in three ways, all deliberate: charges are ignored, whole-share
    rounding is ignored, and the best enabled strategy's reward:risk is used
    rather than a blend. So a target below this figure may still be out of
    reach in practice -- and a target above it cannot be reached at all, which
    is the only claim made from it.

    ``funded`` matters because the daily risk budget can pay for fewer trades
    than the trade ceiling allows, and then the budget is what the day really
    ends on. The smaller of the two is the number of trades available.
    """
    takeable = min(ceiling, funded) if funded > 0 else ceiling
    reward, source = best_reward_multiple(stored, account_rr)
    best = per_trade * takeable * reward
    return best, (
        f"{takeable} trade(s) x {per_trade:,.2f} risked x {reward} reward:risk = {best:,.2f}, every one "
        f"hitting its target, taken from {source}"
    )


def entry_window(strategy_type: str, controls) -> tuple[str, str, str]:  # noqa: ANN001 - as above
    """First and last candle close a strategy may enter on, and whose window that is.

    The account's window (trade_start_time to trade_cutoff_time) gates the older
    strategies only. The others were tested at fixed times of day and keep them.
    """
    from app.services import extra_strategies as extra

    own = {
        extra.CPR_BREAKOUT_VERSION: (extra.CPR_START, extra.CPR_CUTOFF),
        extra.SIP_MOMENTUM_VERSION: (extra.SIP_DECISION_TIME, extra.SIP_SELECTION_CUTOFF),
        extra.RESULTS_ORB_VERSION: (extra.RORB_FIRST_CLOSE, extra.RORB_LAST_CLOSE),
        # The 09:30 candle only arms it, so the first entry is a minute later.
        extra.GAP_FADE_VWAP_VERSION: ("09:31", extra.GFV_LAST_CLOSE),
        # The 09:20 candle only arms it.
        extra.GAP_FADE_5M_VERSION: ("09:21", extra.GF5_LAST_CLOSE),
    }
    if strategy_type in own:
        return (*own[strategy_type], "the strategy's own; the account window does not apply")
    return str(controls.trade_start_time), str(controls.trade_cutoff_time), "the account window"


def _clock(value: str | None):
    """An HH:MM setting as a time, or None when it cannot be read."""
    try:
        hour, minute = (int(part) for part in str(value).split(":"))
        return time(hour, minute)
    except (TypeError, ValueError):
        return None


def line(flag: str, text: str) -> None:
    print(f"  {flag} {text}")


def heading(text: str) -> None:
    print("\n" + "=" * 72 + f"\n{text}\n" + "=" * 72)


async def main() -> int:
    problems = 0
    warnings = 0

    async with SessionLocal() as session:
        from app.api.routes.settings import DEFAULT_TRADING_CONTROLS, TRADING_KEY, TradingControls
        from app.core.config import get_settings

        settings = get_settings()
        from app.services.strategy_registry import DEFAULT_STRATEGIES, STRATEGIES_KEY, StrategyConfiguration

        row = await session.get(ApplicationSetting, TRADING_KEY)
        controls = TradingControls(**(row.value if row else DEFAULT_TRADING_CONTROLS))
        capital = Decimal(str(controls.account_capital))
        # Loaded here rather than in section 5, because section 2 now judges the
        # profit target against the reward:risk the strategies will really use.
        strategies_row = await session.get(ApplicationSetting, STRATEGIES_KEY)
        stored = strategies_row.value if strategies_row else DEFAULT_STRATEGIES

        # The desk switches and each strategy's mode, first: they decide whether
        # anything below is in play at all. Changed in Settings > Trading desks
        # and in Strategies > Strategy control center.
        heading("0. Trading desks and strategy modes")
        from app.services.desks import INTRADAY_DESK, SWING_DESK, desk_mode

        print(f"  intraday desk              : {desk_mode(controls, INTRADAY_DESK)}")
        print(f"  swing desk                 : {desk_mode(controls, SWING_DESK)}")
        # Which Upstox account logs in and trades (Settings > Connections).
        from app.services import upstox_accounts

        try:
            account_state = await upstox_accounts.load_state()
        except upstox_accounts.UpstoxAccountError as exc:
            print(f"  upstox account (market data): UNREADABLE -- {exc}")
        else:
            since = account_state.switched_at
            when = (
                f"  since {since.astimezone(MARKET_TIMEZONE):%d %b %Y %I:%M %p} IST" if since else "  (never switched)"
            )
            print(f"  market data from           : Upstox {upstox_accounts.LABELS[account_state.active]}{when}")
            routes = upstox_accounts.pinned_routes(controls.model_dump(), account_state.active)
            for desk, broker, account in (
                ("intraday", routes["live_broker"], routes["intraday_upstox_account"]),
                ("swing", routes["portfolio_live_broker"], routes["swing_upstox_account"]),
            ):
                where = f"{broker} {upstox_accounts.LABELS[account]}" if broker == "UPSTOX" else broker
                print(f"  {desk + ' real orders go to':27}: {where}")
        for item in stored:
            configuration = StrategyConfiguration.model_validate(item)
            mode = "OFF" if not configuration.enabled else ("LIVE" if configuration.live_orders else "PAPER")
            print(f"  intraday  {configuration.name[:30]:30} : {mode}")
        from app.services.swing_paper import SWING_NAMES, swing_modes

        for swing_id, swing_mode in (await swing_modes(session)).items():
            print(f"  swing     {SWING_NAMES.get(swing_id, swing_id)[:30]:30} : {swing_mode}")

        heading("1. What one trade risks")
        per_trade = capital * Decimal(str(controls.risk_per_trade_percent)) / 100
        print(f"  account_capital            : {capital:,.2f}")
        print(f"  risk_per_trade_percent     : {controls.risk_per_trade_percent}  = {per_trade:,.2f} a trade")
        print(f"  minimum_rr (account)       : {controls.minimum_rr}")
        print(f"  stop_atr_multiple          : {controls.stop_atr_multiple}")
        print(f"  min_stop_distance_percent  : {controls.min_stop_distance_percent}")
        floor = Decimal(str(controls.min_stop_distance_percent)) / 100
        room = sizing_room(controls)
        drift = room - floor

        if floor > 0:
            if drift > 0:
                print(f"  -> a stop this wide sizes every trade to about {per_trade / room:,.0f} of exposure")
                line(
                    "      ",
                    f"Between {per_trade / room:,.0f} and {per_trade / floor:,.0f}: the quantity is sized from "
                    f"the capped entry price, not the signal's "
                    f"({float(floor * 100):g}% stop + {float(drift * 100):g}% drift), and the drift is then "
                    "rounded down to the instrument's tick. The dearer the share the nearer the lower "
                    "figure; on one cheap enough that the drift rounds to nothing, the upper. Whole-share "
                    "rounding takes a little more off either.",
                )
            else:
                print(f"  -> a stop this wide sizes every trade to {per_trade / room:,.0f} of exposure")

        heading("2. What the day allows, read together")
        budget = capital * Decimal(str(controls.maximum_daily_risk_percent)) / 100
        ceiling = controls.maximum_daily_trades
        funded = int(budget / per_trade) if per_trade > 0 else 0
        print(f"  maximum_daily_risk_percent : {controls.maximum_daily_risk_percent}  = {budget:,.2f}")
        print(f"  maximum_daily_trades       : {ceiling}")
        print(f"  trades per share per day   : {controls.maximum_daily_trades_per_instrument}")
        print(f"  maximum_open_positions     : {controls.maximum_open_positions}")
        print(f"  daily_loss_limit           : {controls.daily_loss_limit:,.2f}")
        print(f"  daily_profit_target        : {controls.daily_profit_target:,.2f}")
        print(f"  trade window               : {controls.trade_start_time} - {controls.trade_cutoff_time}")

        # The budget silently capping the ceiling is the oldest trap here: the
        # operator sets 3 trades, gets 2, and nothing says why.
        if funded < ceiling:
            warnings += 1
            line(WARN, f"The budget funds {funded} trades but the ceiling says {ceiling}.")
            line(
                "      ",
                f"Set maximum_daily_risk_percent to {controls.risk_per_trade_percent * ceiling} for {ceiling}.",
            )
        else:
            line(OK, f"Budget funds {funded} trades; the ceiling of {ceiling} is what binds.")

        # The per-strategy caps are each blind to the others, so without this
        # one two strategies that agree about a share both pass their own cap:
        # JSWSTEEL, 6 November, twice short in the same minute.
        per_share = controls.maximum_daily_trades_per_instrument
        if per_share > 1:
            warnings += 1
            line(WARN, f"One share may take {per_share} trades in a day, so one company can hold")
            line("      ", f"{per_share} trades' worth of risk. Two stops on one share do not fail independently.")
        else:
            line(OK, "One share takes at most one trade a day, across every strategy.")

        # Several positions open at once share one market. Planned risk per
        # trade stops being the worst case the moment this is above one.
        concurrent = controls.maximum_open_positions
        worst_case = per_trade * concurrent
        if concurrent > 1:
            line(WARN, f"{concurrent} positions may be open at once, so one adverse move can cost {worst_case:,.2f}.")
            if Decimal(str(controls.daily_loss_limit)) < worst_case:
                problems += 1
                line(BAD, f"daily_loss_limit {controls.daily_loss_limit:,.2f} is BELOW that worst case.")
                line("      ", "The day's stop can be overshot before it latches. Raise it, or lower")
                line("      ", "maximum_open_positions back to 1.")
            else:
                line(OK, f"daily_loss_limit {controls.daily_loss_limit:,.2f} covers it.")
        else:
            line(OK, "One position at a time; planned risk per trade is the worst case.")

        full_loss = per_trade * ceiling
        if Decimal(str(controls.daily_loss_limit)) > full_loss:
            warnings += 1
            line(
                WARN,
                f"The loss stop ({controls.daily_loss_limit:,.2f}) is above {ceiling} full stops ({full_loss:,.2f}).",
            )
            line("      ", "The trade ceiling will end the day first; the loss stop will never fire.")

        # The mirror of the loss stop, and the one that was missing. A target
        # above the best day the settings permit is not a target, it is a switch
        # that is permanently off -- and a day that ends on the trade ceiling
        # with the target untouched reads as a day the target allowed to run.
        best_day, basis = best_day_available(
            per_trade=per_trade,
            ceiling=ceiling,
            funded=funded,
            stored=stored,
            account_rr=controls.minimum_rr,
        )
        target = Decimal(str(controls.daily_profit_target))
        if target > 0 and target > best_day:
            warnings += 1
            line(WARN, f"The profit target ({target:,.2f}) is above the best day these settings allow.")
            line("      ", basis + ".")
            line("      ", "So it can never fire; the day will end on the trade ceiling instead. Charges and")
            line("      ", "whole-share rounding make the real best day smaller again.")
        elif target > 0:
            line(OK, f"The profit target ({target:,.2f}) is inside the best day these settings allow ({basis}).")

        heading("3. Exposure")
        leverage = (
            Decimal(str(controls.intraday_leverage_multiplier)) if controls.intraday_leverage_enabled else Decimal(1)
        )
        exposure = capital * Decimal(str(controls.maximum_open_exposure_percent)) * leverage / 100
        print(f"  intraday_leverage          : {controls.intraday_leverage_enabled} x{leverage}")
        print(f"  maximum_open_exposure_pct  : {controls.maximum_open_exposure_percent}")
        print(f"  exposure ceiling           : {exposure:,.2f}")
        if floor > 0:
            sized = (per_trade / room) * concurrent
            if sized <= exposure:
                line(OK, f"Risk sizing caps you at {sized:,.2f}; the exposure ceiling never binds.")
            else:
                line(WARN, f"Risk sizing wants {sized:,.2f}; the exposure ceiling will cut position size.")

        heading("3b. What the budget can buy")
        cap = Decimal(str(getattr(controls, "universe_max_share_price", 0) or 0))
        low = Decimal(str(getattr(controls, "universe_min_share_price", 0) or 0))
        print(f"  universe_max_share_price   : {cap if cap > 0 else 'no limit'}")
        print(f"  universe_min_share_price   : {low if low > 0 else 'no limit'}")
        if cap > 0 or low > 0:
            line(OK, "Enforced on every signal's entry price, whatever the dynamic universe decided.")
        # The band used to live only in the watchlist ranking, which is off by
        # default -- so a cap typed on the Settings screen refused nothing. It is
        # enforced in the risk engine now, and this line exists so an operator
        # can see which of the two is doing what.
        # Read from the saved controls, not the environment. The switch moved
        # onto the settings screen, and a script that still read .env told an
        # operator who had turned the ranking on that it was off.
        ranking_on = bool(getattr(controls, "universe_enabled", settings.universe_enabled))
        if not ranking_on:
            line(
                WARN,
                "The daily watchlist ranking is off, so the turnover, ATR and liquidity filters are "
                "not running and every streamed instrument is scanned. The share-price band above "
                "still applies; the other universe filters do not.",
            )
        else:
            built_at = str(getattr(controls, "universe_refresh_time", settings.universe_refresh_time))
            starts_at = str(controls.trade_start_time)
            print(f"  ranking built at           : {built_at}")
            print(f"  account window opens at    : {starts_at}")
            if built_at >= starts_at:
                problems += 1
                line(
                    BAD,
                    f"The ranking is built at {built_at} but entries may start at {starts_at}. A ranking "
                    "built after the first entry cannot filter it: the scanner fails open and watches "
                    "every subscribed instrument, which is what happened on 12 October.",
                )
            elif built_at < "09:16":
                line(
                    WARN,
                    f"The ranking is built at {built_at}, before the first candle of the day has closed. "
                    "It will still rank on the previous sessions' daily candles, but the gap component "
                    "scores the open against the previous close and will be zero for everything.",
                )
            else:
                line(OK, f"The ranking is built at {built_at}, before the account window opens at {starts_at}.")
        # The account window gates only some strategies; the rest carry their own.
        print("  entry window of each enabled strategy:")
        for item in stored:
            if not item.get("enabled"):
                continue
            first, last, source = entry_window(str(item.get("strategy_type") or ""), controls)
            print(f"    {str(item.get('name'))[:30]:30} {first}-{last}  {source}")
            if ranking_on and first <= built_at < str(controls.trade_start_time):
                line(
                    WARN,
                    f"{str(item.get('name'))[:30]} can enter from {first}, before the ranking is built at "
                    f"{built_at}. Until then the scanner watches every subscribed instrument for it.",
                )
        if floor > 0:
            # ``room`` is the tightest risk per share the system will ever take
            # -- the minimum stop plus the entry cap it is sized from -- and
            # therefore the most shares a budget can buy at a given price.
            def shares_at(price: Decimal) -> int:
                per_share = price * room
                return int(per_trade / per_share) if per_share > 0 else 0

            reference = cap if cap > 0 else Decimal("5000")
            at_cap = shares_at(reference)
            spent = reference * room * at_cap
            if at_cap <= 0:
                problems += 1
                line(BAD, f"At {reference:,.0f} a share the budget does not cover one share; such a signal is skipped.")
            elif at_cap < 5:
                line(
                    WARN,
                    f"At {reference:,.0f} a share the budget buys {at_cap} share(s) and spends "
                    f"{spent:,.2f} of {per_trade:,.2f}. Whole-share rounding wastes the rest, "
                    "and the reward is cut by the same fraction as the risk.",
                )
            else:
                line(
                    OK,
                    f"At {reference:,.0f} a share the budget buys {at_cap} shares and spends "
                    f"{spent:,.2f} of {per_trade:,.2f}.",
                )
            if cap <= 0:
                line(WARN, "No share-price cap, so a very expensive share can still take a trade one share wide.")

        print(f"  session_square_off_time    : {controls.session_square_off_time}")
        deadline = controls.session_square_off_time
        if deadline >= "15:15":
            problems += 1
            line(
                BAD,
                f"Be flat by {deadline} leaves no margin: the broker squares off at its own time and "
                "stops accepting intraday orders before the close. On 6 October Upstox refused a "
                "protective stop at 15:10.",
            )
        elif deadline >= "15:05":
            line(WARN, f"Be flat by {deadline} is tight; the sweep runs every minute, so leave it room to retry.")
        else:
            line(OK, f"Be flat by {deadline}, which caps every strategy's own square-off.")

        heading("4. Execution")
        print(f"  live_broker                : {controls.live_broker}")
        print(f"  execution_approval_mode    : {controls.execution_approval_mode}")
        print(f"  live_entry_order_type      : {controls.live_entry_order_type}")
        print(f"  entry_slippage_cap_percent : {controls.entry_slippage_cap_percent}")
        print(f"  entry_slippage_cap_r       : {controls.entry_slippage_cap_r}")
        if controls.live_broker == "NONE":
            problems += 1
            line(BAD, "No broker selected; live orders have nowhere to go.")
        if controls.execution_approval_mode == "AUTOMATIC":
            line(WARN, "AUTOMATIC: orders are placed without being shown to you first.")
        if controls.live_entry_order_type == "MARKET":
            problems += 1
            line(
                BAD,
                "MARKET entries have no price cap, so the risk on a trade is decided by whatever "
                "the market does between the signal and the fill. On 5 October that put 209 behind "
                "a 100 budget. Set LIMIT to make the planned risk a ceiling.",
            )
        else:
            # Two ceilings, and the tighter of the two decides. Zero means a
            # bound is not applied -- the same convention as every other bound
            # here -- so reading only the percent made a cap of 0 look like a
            # cap of nothing, and this said "expect very few fills" about a
            # deployment whose R cap was doing the work. The 8 October RVNL
            # entry settles it: a 0% percent cap would have sent the limit at
            # the signal's 193.09, the 0.10R cap sends 192.94, and 192.94 is
            # what went to the broker.
            cap = Decimal(str(controls.entry_slippage_cap_percent))
            cap_r = Decimal(str(controls.entry_slippage_cap_r))
            if cap <= 0 and cap_r <= 0:
                problems += 1
                line(
                    BAD,
                    "Both slippage caps are off, so a LIMIT entry is priced at the signal exactly and "
                    "fills only if the market comes back to it. Set entry_slippage_cap_r to allow drift.",
                )
            else:
                active = []
                if cap > 0:
                    active.append(f"{cap}% of price")
                if cap_r > 0:
                    active.append(f"{cap_r}R of the stop distance")
                # "whichever is tighter" is true of two ceilings and nonsense
                # about one, and with the percent cap off there is only one.
                allowance = " or ".join(active)
                if len(active) > 1:
                    allowance += ", whichever is tighter"
                line(
                    OK,
                    f"LIMIT entries drift at most {allowance} past the signal, and are sized from that "
                    f"price, so a filled trade risks no more than {per_trade:,.2f}.",
                )
                if cap <= 0:
                    line(OK, f"The percent cap is off; the {cap_r}R cap is what acts.")
                if cap_r <= 0:
                    line(
                        WARN,
                        f"The R cap is off, so only the {cap}% cap acts. A percent of price is a different "
                        "fraction of the stop on every instrument: 0.25% of a 450 share is a third of a "
                        "3.60 stop and a thirtieth of a 36 one.",
                    )
                if cap >= 1:
                    line(WARN, f"A {cap}% cap is wide; positions will shrink a lot to stay inside the budget.")
                if cap_r >= Decimal("0.5"):
                    line(WARN, f"A {cap_r}R cap gives away half the planned stop distance before entry.")

        heading("5. What each strategy will actually use")
        base = controls.model_dump()
        for item in stored:
            try:
                configuration = StrategyConfiguration.model_validate(item)
            except Exception as exc:  # a row that will not parse is the finding
                problems += 1
                line(BAD, f"unreadable strategy row: {exc}")
                continue
            effective = configuration.effective_controls(base)
            name = configuration.name[:30]
            own = configuration.exit_rules.square_off_time
            square_off = own or "NONE"
            flag = OK if own else BAD
            if not own:
                problems += 1
            elif deadline and own > deadline:
                # Not a problem any more -- the account deadline caps it at run
                # time -- but worth saying, because the screen shows a number
                # that is not the one that will act.
                square_off = f"{own} -> capped at {deadline}"
                flag = WARN
            line(flag, f"{name:30} enabled={configuration.enabled}  square-off={square_off}")

            # The score threshold and the holding limit were missing from this
            # section, which is the section an operator reads to confirm a
            # change landed -- and those two are the ones most often changed.
            # The account's minimum_score cannot be seen anywhere else at all,
            # because every strategy overrides it unconditionally.
            held = configuration.exit_rules.time_exit_minutes
            print(
                f"         {'score':7}: {configuration.minimum_score}"
                f"   max trades/day: {configuration.max_trades_per_day}"
                f"   sides: {','.join(configuration.allowed_sides)}"
            )
            print(f"         {'hold':7}: {f'{held} minutes' if held else 'no time limit'}")
            # The id is what run_sweep.py --strategy takes, and the type is what
            # strategy_stats.py groups by. Neither was printed anywhere, so
            # sweeping one strategy of four meant going to the database for a
            # string this screen already had in hand.
            print(f"         {'id':7}: {configuration.id}   type: {configuration.strategy_type}")

            # How the stop is managed after entry. Missing from this section
            # until now, which left the one setting an operator most wants to
            # confirm -- trailing, newly switched on -- visible nowhere it
            # could be read back. ATR_TRAIL is called out because the live exit
            # manager does not apply it: it would mean cancelling and replacing
            # the resting stop most minutes of the day, leaving the position
            # unprotected for a round trip each time. Chosen in paper, it
            # trades as NONE.
            rule = configuration.exit_rules.trailing_rule
            if rule == NO_TRAIL:
                print(f"         {'trail':7}: the stop never moves")
            elif rule == BREAKEVEN_AT_R:
                trigger = configuration.exit_rules.trailing_trigger_r
                print(f"         {'trail':7}: stop to entry once {trigger}R ahead, live and on paper")
            else:
                problems += 1
                line(BAD, f"{name} uses {rule}, which the live path never applies; live trades do not trail.")

            for label, key, always_own in (
                # minimum_rr, like minimum_score, is written into the effective
                # controls unconditionally: the strategy's value is what acts
                # whether or not it differs from the account's. Reporting the
                # coincidence as "account" said a number was in charge that was
                # not, which is the same fault the universe switch had.
                ("rr", "minimum_rr", True),
                ("atr", "stop_atr_multiple", False),
                ("floor%", "min_stop_distance_percent", False),
            ):
                value = effective.get(key)
                account = base.get(key)
                if always_own:
                    source = "the strategy's own" + ("" if value == account else f" (account says {account})")
                else:
                    source = "account" if value == account else f"OVERRIDE (account {account})"
                print(f"         {label:7}: {value}  {source}")

        # One score threshold per strategy, and nothing shows them side by side
        # anywhere else. Two strategies at different thresholds is a legitimate
        # choice and an easy accident, so the comparison is made here.
        enabled_scores = {
            StrategyConfiguration.model_validate(item).name[:30]: StrategyConfiguration.model_validate(
                item
            ).minimum_score
            for item in stored
            if StrategyConfiguration.model_validate(item).enabled
        }
        if len(set(enabled_scores.values())) > 1:
            warnings += 1
            line(
                WARN,
                "Enabled strategies are using different score thresholds: "
                + ", ".join(f"{name} {score}" for name, score in sorted(enabled_scores.items()))
                + ". Deliberate is fine; identical was probably intended.",
            )
        account_score = base.get("minimum_score")
        if account_score not in set(enabled_scores.values()) and enabled_scores:
            line(
                "      ",
                f"The account's minimum_score ({account_score}) governs nothing: every strategy "
                "carries its own and overrides it unconditionally.",
            )

        heading("6. Which account each portfolio limit bounds")
        print("  One number, two accounts, two sources. Each limit below is enforced twice:")
        print("  once against the paper ledger and once against the live account.")
        print()
        print(f"  {'limit':<30}{'paper reads':<26}live reads")
        for label, paper_source, live_source in (
            ("maximum_daily_risk_percent", "risk reservations", "live submissions' planned risk"),
            ("maximum_open_positions", "open paper positions", "the broker's position book"),
            ("maximum_open_exposure_pct", "open paper positions", "the broker's position book"),
            ("daily_loss_limit / target", "the paper ledger's P&L", "the broker's P&L"),
            ("universe share-price band", "the signal's entry price", "the order's own price"),
        ):
            print(f"  {label:<30}{paper_source:<26}{live_source}")
        print()
        line(OK, "Live is not bounded by the paper ledger. Until 15 October it was: all three")
        line("      ", "portfolio limits lived only in the paper risk engine, and a paper refusal")
        line("      ", "returned before the live path was offered the signal at all.")
        print()
        print("  So these two accounts can stop on different days and for different reasons,")
        print("  which is the point: a simulation having a good morning is not a reason to")
        print("  refuse a real order, and a simulation's full book is not a real one.")
        usage = await live_usage(session)
        print()
        print(f"  Today's live account, {usage.session_date}:")
        # The two halves of every row below come from different places. The
        # limit is read from the controls as they stand now; the usage is
        # totalled from orders already sent, each sized under whatever was saved
        # when it went out. Identical until somebody saves a limit mid-session,
        # and nothing on the screen said which case the reader was in.
        print("    The limits are the settings as saved now. The usage is totalled from orders already")
        print("    sent, each sized by the settings in force when it went out.")
        # Bounded by the first live order of the day, because a limit saved
        # before any order went out cannot have left the two halves of these
        # rows describing different configurations. Without the bound this
        # fired on every overnight edit -- 02:24 on a day whose window opens at
        # 09:30 -- and a warning that fires every night is not read.
        first_order = await first_live_order_at(session, usage.session_date)
        bound = (
            first_order.astimezone(MARKET_TIMEZONE).time()
            if first_order is not None
            else _clock(controls.trade_start_time)
        )
        moved = changed_on(
            await revision_history(session, TRADING_KEY, limit=200),
            usage.session_date,
            keys=PORTFOLIO_LIMITS,
            not_before=bound,
        )
        if moved:
            warnings += 1
            line(WARN, "A limit these rows compare was saved while the day was live: " + ", ".join(moved) + ".")
            line("      ", "Any order sent before that was sized under the old figure, so the used and the")
            line("      ", "allowed sides of the rows below are two different configurations. The figures")
            line("      ", "agree again tomorrow.")
        print()
        for text in cap_lines(usage):
            print(f"    {text}" if text else "")

    # The live swing desk (Settings > Swing trading > Live, from 7 Dec 2026).
    # Read-only: its settings, holdings and plan, and whether its capital and
    # the intraday desk's together ask for more than the intraday capital alone.
    async with SessionLocal() as session:
        from app.services import swing_live
        from app.services.swing_paper import swing_modes

        heading("7. Live swing desk")
        cfg = await swing_live.live_settings(session)
        live_book = await swing_live.book(session)
        live_plan = await swing_live.current_plan(session)
        live_names = [name for name, mode in (await swing_modes(session)).items() if mode == "LIVE"]
        print(f"  live swing desk            : {'ON' if cfg.enabled else 'OFF'} (approval: manual, always)")
        print(f"  live strategies            : {', '.join(live_names) or 'none'}")
        print(
            f"  capital / risk a trade     : Rs {cfg.capital:,.0f} / {cfg.risk_per_trade_percent}%"
            f" (Rs {cfg.capital * cfg.risk_per_trade_percent / 100:,.0f})"
        )
        print(
            f"  positions / sector / heat  : {cfg.max_open_positions} / {cfg.max_per_sector} / {cfg.heat_cap_percent}%"
        )
        print(f"  drawdown alert / stop      : {cfg.alert_drawdown_percent}% / {cfg.halt_drawdown_percent}% below peak")
        print(
            f"  bands entry / stop / exit  : {cfg.entry_band_percent}% / {cfg.stop_band_percent}%"
            f" / {cfg.exit_band_percent}%"
        )
        if cfg.enabled and not live_names:
            warnings += 1
            line(WARN, "The live desk is on but no swing strategy is set to Live, so it plans nothing.")
        if cfg.enabled:
            line(
                "      ",
                f"Intraday capital Rs {capital:,.0f} + swing live Rs {cfg.capital:,.0f}"
                f" = Rs {capital + Decimal(str(cfg.capital)):,.0f}: check the Upstox funds cover both.",
            )
        if live_book:
            held = swing_live.open_positions(live_book)
            print(f"  holdings                   : {len(held)}; closed P&L Rs {Decimal(live_book['realised']):,.0f}")
            for p in held:
                print(f"    {p['symbol']:<12} {p['remaining']:>5} @ {p['entry_price']} stop {p['stop']}")
            if live_book.get("halted"):
                problems += 1
                line(BAD, f"Desk stopped: {live_book['halted']}")
        if live_plan:
            print(
                f"  plan                       : {live_plan['status']} for {live_plan['for_session']},"
                f" {len(live_plan['lines'])} line(s)"
            )

    heading("SUMMARY")
    if problems:
        print(f"  {problems} setting(s) contradict each other or are missing.")
    if warnings:
        print(f"  {warnings} worth reading before the next session.")
    if not problems and not warnings:
        print("  Every setting agrees with every other one this can compare.")
    print("\n  Not covered: whether the capital figure matches your funded balance,")
    print("  and whether the broker will accept an order. Only a real order settles those.")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
