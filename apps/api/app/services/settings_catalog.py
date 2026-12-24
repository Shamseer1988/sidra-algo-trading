"""What every trading control means, for a UI that does not hard-code it.

The settings screen used to render ``Object.entries(controls)`` as a grid of raw
inputs labelled by their snake_case key. "maximum open exposure percent" with a
bare number box, no unit, no range, no indication that the number is multiplied
by leverage before it becomes rupees. An operator could not tell ₹10,000 from
₹50,000 without reading the risk engine.

This module is the description the UI renders from. Three rules make it worth
having rather than a second place to be wrong:

**Bounds are read from the schema, never restated.** ``TradingControls`` already
declares ``gt=0, le=5``; repeating that here would eventually disagree with it,
and the disagreement would show an operator a range the server then refuses. The
spec carries only what a type cannot know — what the number means, what it is
measured in, and when a change to it starts to matter.

**Every field must be described.** A test asserts the spec list and the model's
fields are the same set. Adding a control without describing it fails the build
rather than shipping a mystery box, and deleting a control without removing its
spec fails too.

**Effect timing is stated because it is not obvious.** Some of these bite on the
next candle, some on the next signal, some not until tomorrow's session, and one
needs a restart. An operator who raises a daily loss limit at 11:00 should know
whether it applies to the day already in progress — it does, and that is a
surprising enough answer to be worth writing down.
"""

from dataclasses import dataclass
from typing import Any

import annotated_types as at

# Groups, in the order the brief asks for them.
DESKS = "TRADING_DESKS"
ACCOUNT = "ACCOUNT_AND_BROKER"
DAILY_RISK = "DAILY_RISK"
SESSION = "TRADING_SESSION"
SIGNAL_QUALITY = "SIGNAL_QUALITY"
EXECUTION = "EXECUTION"
INDICATORS = "INDICATORS"

GROUP_LABELS = {
    DESKS: "Trading desks",
    ACCOUNT: "Account and broker",
    DAILY_RISK: "Daily risk",
    SESSION: "Trading session",
    SIGNAL_QUALITY: "Signal quality",
    EXECUTION: "Execution",
    INDICATORS: "Indicator periods",
}

# When a saved change starts to matter. Spelled out per control because the
# answers genuinely differ and guessing wrong costs a session.
IMMEDIATE = "IMMEDIATE"
NEXT_SIGNAL = "NEXT_SIGNAL"
NEXT_SESSION = "NEXT_SESSION"

EFFECT_LABELS = {
    IMMEDIATE: "Applies at once, including to the session already running.",
    NEXT_SIGNAL: "Applies to the next signal evaluated; signals already taken keep the old value.",
    NEXT_SESSION: "Applies from the next trading session.",
}

# Units, so a number is never shown bare.
INR = "INR"
PERCENT = "PERCENT"
COUNT = "COUNT"
MULTIPLE = "MULTIPLE"
POINTS = "POINTS"
RATIO = "RATIO"
TIME_IST = "TIME_IST"
CHOICE = "CHOICE"
BOOLEAN = "BOOLEAN"


@dataclass(frozen=True)
class SettingSpec:
    """One control, as an operator needs to understand it."""

    key: str
    group: str
    label: str
    help: str
    unit: str
    effect: str
    # Only for CHOICE controls; a free-text box for a value the server will
    # refuse is a box that wastes somebody's afternoon.
    choices: tuple[str, ...] = ()
    # True when the control is a ceiling rather than a target, which is a
    # distinction the UI is asked to keep visible.
    is_ceiling: bool = False

    def describe(self, model_fields: dict[str, Any], value: Any, changed_at: str | None) -> dict[str, Any]:
        """The spec, the live value and the bounds the schema declares."""
        field = model_fields.get(self.key)
        minimum = maximum = None
        exclusive_minimum = exclusive_maximum = None
        for constraint in getattr(field, "metadata", []) or []:
            if isinstance(constraint, at.Ge):
                minimum = constraint.ge
            elif isinstance(constraint, at.Gt):
                exclusive_minimum = constraint.gt
            elif isinstance(constraint, at.Le):
                maximum = constraint.le
            elif isinstance(constraint, at.Lt):
                exclusive_maximum = constraint.lt
        annotation = getattr(field, "annotation", None)
        return {
            "key": self.key,
            "group": self.group,
            "group_label": GROUP_LABELS[self.group],
            "label": self.label,
            "help": self.help,
            "unit": self.unit,
            "kind": _kind_of(annotation, self.unit),
            "choices": list(self.choices),
            "is_ceiling": self.is_ceiling,
            "effect": self.effect,
            "effect_label": EFFECT_LABELS[self.effect],
            "value": value,
            "minimum": minimum,
            "maximum": maximum,
            "exclusive_minimum": exclusive_minimum,
            "exclusive_maximum": exclusive_maximum,
            "last_changed_at": changed_at,
        }


def _kind_of(annotation: Any, unit: str) -> str:
    if unit == CHOICE:
        return "choice"
    if unit == BOOLEAN or annotation is bool:
        return "boolean"
    if unit == TIME_IST:
        return "time"
    if annotation is int:
        return "integer"
    return "number"


TRADING_CONTROL_SPECS: tuple[SettingSpec, ...] = (
    # --- trading desks -----------------------------------------------------
    SettingSpec(
        key="intraday_desk_enabled",
        group=DESKS,
        label="Intraday trading",
        help=(
            "Buy and sell within the day; every position is closed by the square-off time. Turning "
            "this off stops new intraday trades from the next candle. Positions already open are not "
            "abandoned: their stops, targets and square-off keep working until they are closed."
        ),
        unit=BOOLEAN,
        effect=NEXT_SIGNAL,
    ),
    SettingSpec(
        key="swing_desk_enabled",
        group=DESKS,
        label="Swing trading",
        help=(
            "Hold delivery positions for several days. Switched on, the swing desk plans trades every "
            "evening after the close. Switched off, it makes no new plans, on paper or with real money; "
            "positions already open are still managed until they close."
        ),
        unit=BOOLEAN,
        effect=NEXT_SIGNAL,
    ),
    SettingSpec(
        key="intraday_desk_trades",
        group=DESKS,
        label="Intraday desk may trade",
        help=(
            "What the intraday desk may do while it is on. PAPER sends no real order, whatever a strategy is "
            "set to; LIVE runs only the strategies set to Live; BOTH leaves it to each strategy's own mode."
        ),
        unit=CHOICE,
        choices=("PAPER", "LIVE", "BOTH"),
        effect=NEXT_SIGNAL,
    ),
    SettingSpec(
        key="swing_desk_trades",
        group=DESKS,
        label="Swing desk may trade",
        help=(
            "What the swing desk may do while it is on. PAPER buys nothing with real money, even with Swing > "
            "Live on; LIVE plans no new paper trades; BOTH allows both."
        ),
        unit=CHOICE,
        choices=("PAPER", "LIVE", "BOTH"),
        effect=NEXT_SIGNAL,
    ),
    # --- account and broker ------------------------------------------------
    SettingSpec(
        key="account_capital",
        group=ACCOUNT,
        label="Account capital",
        help=(
            "The cash the strategy sizes against. Position size, the daily risk budget and the "
            "exposure ceiling are all derived from it, so changing this changes every rupee figure "
            "on this page. It is not read from the broker; it is what you have decided to allocate."
        ),
        unit=INR,
        effect=NEXT_SIGNAL,
    ),
    SettingSpec(
        key="intraday_leverage_enabled",
        group=ACCOUNT,
        label="Use intraday leverage",
        help=(
            "When off, exposure is capped at the capital above. When on, the exposure ceiling is "
            "multiplied by the leverage multiplier. Leverage is a ceiling the broker permits, not a "
            "target to reach."
        ),
        unit=BOOLEAN,
        effect=NEXT_SIGNAL,
    ),
    SettingSpec(
        key="intraday_leverage_multiplier",
        group=ACCOUNT,
        label="Leverage multiplier",
        help=(
            "Multiplies the exposure ceiling. Your broker's actual margin is the real limit and is "
            "checked per order; this cannot raise it, only stay under it."
        ),
        unit=MULTIPLE,
        effect=NEXT_SIGNAL,
        is_ceiling=True,
    ),
    SettingSpec(
        key="maximum_open_exposure_percent",
        group=ACCOUNT,
        label="Exposure ceiling",
        help=(
            "A percent of capital that is then multiplied by the leverage multiplier. 100% at 5x on "
            "₹10,000 of capital is ₹50,000 of exposure — which is exposure, never cash. The rupee "
            "figure is shown beside this field so the multiplication is not something you have to do."
        ),
        unit=PERCENT,
        effect=NEXT_SIGNAL,
        is_ceiling=True,
    ),
    SettingSpec(
        key="live_broker",
        group=ACCOUNT,
        label="Live broker",
        help=(
            "Where a live order would be sent. NONE sends nothing and is the safe default — it is a "
            "refusal, not a fallback. Changing it does not move an order already placed."
        ),
        unit=CHOICE,
        choices=("NONE", "UPSTOX", "FIRSTOCK", "FYERS"),
        effect=IMMEDIATE,
    ),
    SettingSpec(
        key="portfolio_live_broker",
        group=ACCOUNT,
        label="Swing desk broker",
        help=(
            "Where the swing desk's real orders go. SAME follows the intraday Live broker. The monthly "
            "portfolio uses it only when its own settings send orders through a broker. Changing it is "
            "refused from 8:15 AM to 3:40 PM on a trading day, while live is armed, or while a live trade "
            "or order is open; moving to NONE is always allowed."
        ),
        unit=CHOICE,
        choices=("SAME", "NONE", "UPSTOX", "FIRSTOCK", "FYERS"),
        effect=IMMEDIATE,
    ),
    SettingSpec(
        key="intraday_upstox_account",
        group=ACCOUNT,
        label="Intraday Upstox account",
        help=(
            "Which Upstox account the intraday desk's real orders go to, when its broker is Upstox. SAME "
            "uses the account the market data comes from. Changing it follows the same rules as changing "
            "a broker."
        ),
        unit=CHOICE,
        choices=("SAME", "1", "2"),
        effect=IMMEDIATE,
    ),
    SettingSpec(
        key="swing_upstox_account",
        group=ACCOUNT,
        label="Swing Upstox account",
        help=(
            "Which Upstox account the swing desk's real orders go to, when its broker is Upstox. SAME "
            "uses the intraday desk's account. Changing it follows the same rules as changing a broker."
        ),
        unit=CHOICE,
        choices=("SAME", "1", "2"),
        effect=IMMEDIATE,
    ),
    SettingSpec(
        key="live_entry_order_type",
        group=ACCOUNT,
        label="Live entry order type",
        help=(
            "How a live entry is priced once it is authorised. LIMIT caps what the entry may pay, at the "
            "slippage cap below, and sizes the order from that price so the planned risk is a real "
            "ceiling — at the cost of orders that never fill when the price runs away. MARKET always "
            "fills and has no cap: it pays the spread plus whatever moved while the approval was "
            "pending, and a worse fill raises the risk on the trade by exactly that much. A live entry "
            "on 5 October filled ₹9.55 above its signal and put ₹209 behind a ₹100 budget. This does "
            "not decide whether live trading happens — the approval mode and the readiness gates do."
        ),
        unit=CHOICE,
        choices=("MARKET", "LIMIT"),
        effect=IMMEDIATE,
    ),
    SettingSpec(
        key="entry_slippage_cap_percent",
        group=ACCOUNT,
        label="Entry slippage cap",
        help=(
            "How far past the signal's entry price a LIMIT entry may fill, as a percent. The order is "
            "priced at that worst price and sized from it, so a fill anywhere inside the cap risks no "
            "more than the trade was budgeted. A smaller cap means fewer fills and a smaller position "
            "when it does fill; zero puts the limit exactly at the signal's entry. Ignored entirely "
            "when the entry order type is MARKET, which has no cap at all."
        ),
        unit=PERCENT,
        effect=NEXT_SIGNAL,
    ),
    SettingSpec(
        key="entry_slippage_cap_r",
        group=ACCOUNT,
        label="Entry slippage cap (share of risk)",
        help=(
            "How much of a trade's own risk the entry may give away, as a fraction of the distance from "
            "the entry to the stop. 0.10 means a tenth of it. This is normally the cap that binds, "
            "because a percent of price means different things on different stops: 0.25% of ₹450 is a "
            "third of a ₹3.61 stop and a thirtieth of a ₹36 one. Whichever of the two caps is tighter "
            "is the one applied. Zero puts the limit exactly at the signal's entry price — the strictest "
            "setting, and the one that buys the full planned quantity when it fills at all."
        ),
        unit=RATIO,
        effect=NEXT_SIGNAL,
    ),
    SettingSpec(
        key="execution_approval_mode",
        group=ACCOUNT,
        label="Approval mode",
        help=(
            "Who authorises a live order. DISABLED sends none. TELEGRAM_APPROVAL asks you per order "
            "and expires unanswered. AUTOMATIC does not ask. This decides who signs off, not whether "
            "live trading is permitted — the readiness gates decide that."
        ),
        unit=CHOICE,
        choices=("DISABLED", "TELEGRAM_APPROVAL", "AUTOMATIC"),
        effect=IMMEDIATE,
    ),
    # --- daily risk --------------------------------------------------------
    SettingSpec(
        key="risk_per_trade_percent",
        group=DAILY_RISK,
        label="Planned risk per trade",
        help=(
            "A percent of capital, shown in rupees beside the field. This is what the trade is "
            "designed to lose if its stop is hit — an intention, not a guarantee. A gap, slippage, "
            "or a stop that cannot be placed will all exceed it."
        ),
        unit=PERCENT,
        effect=NEXT_SIGNAL,
    ),
    SettingSpec(
        key="maximum_daily_risk_percent",
        group=DAILY_RISK,
        label="Daily planned-risk budget",
        help=(
            "How much planned risk may be allocated across the whole day. Set below "
            "(risk per trade x maximum trades) it silently caps the number of trades, so the "
            "effective ceiling is shown above and a warning appears if the two disagree."
        ),
        unit=PERCENT,
        effect=IMMEDIATE,
        is_ceiling=True,
    ),
    SettingSpec(
        key="maximum_daily_trades",
        group=DAILY_RISK,
        label="Maximum trades per day",
        help=(
            "Account-wide filled entries, across every strategy and both brokers. Counted when an "
            "entry receives its first fill: partial fills count once, and a signal or a rejected "
            "order counts nothing."
        ),
        unit=COUNT,
        effect=IMMEDIATE,
        is_ceiling=True,
    ),
    SettingSpec(
        key="maximum_daily_trades_per_instrument",
        group=DAILY_RISK,
        label="Maximum trades per share per day",
        help=(
            "How many filled entries one share may take in a day, across every strategy. The "
            "per-strategy caps cannot see each other: on 6 November two strategies entered the "
            "same share short in the same minute, each inside its own cap, and the day carried "
            "two trades' worth of risk on one company's news. One also refuses a same-day "
            "reversal on that share; set 2 to allow one."
        ),
        unit=COUNT,
        effect=IMMEDIATE,
        is_ceiling=True,
    ),
    SettingSpec(
        key="maximum_daily_trades_per_sector",
        group=DAILY_RISK,
        label="Maximum trades per sector per day",
        help=(
            "How many filled entries one group of instruments that move together may take in a "
            "day. On 9 November three PSU banks were entered in the same second: that is one "
            "trade at three times the size, because those stops do not fail independently. The "
            "groups are listed in services/sectors.py; an instrument the map does not know is "
            "counted on its own and limits nothing."
        ),
        unit=COUNT,
        effect=IMMEDIATE,
        is_ceiling=True,
    ),
    SettingSpec(
        key="maximum_open_positions",
        group=DAILY_RISK,
        label="Maximum concurrent positions",
        help=(
            "How many positions may be open at the same time. Above one, a single market move can "
            "hit several stops together, so the planned risk per trade stops being the worst case."
        ),
        unit=COUNT,
        effect=IMMEDIATE,
        is_ceiling=True,
    ),
    SettingSpec(
        key="daily_loss_limit",
        group=DAILY_RISK,
        label="Daily loss stop",
        help=(
            "In rupees, not a percent — a daily stop is an amount you are willing to lose today, and "
            "should not quietly rescale when capital is edited. The implied percentage is shown "
            "beside it. Measured on realised plus unrealised P&L after charges. Reaching it closes "
            "the day and exits open positions; it latches, so a later recovery does not reopen "
            "trading. It cannot guarantee the loss stops there."
        ),
        unit=INR,
        effect=IMMEDIATE,
        is_ceiling=True,
    ),
    SettingSpec(
        key="daily_profit_target",
        group=DAILY_RISK,
        label="Daily profit stop",
        help=(
            "In rupees. Reaching it ends the day the same way the loss stop does, and latches for "
            "the same reason: a winner that gives back gains must not reopen a day already declared "
            "finished. Zero disables it."
        ),
        unit=INR,
        effect=IMMEDIATE,
        is_ceiling=True,
    ),
    # --- trading session ---------------------------------------------------
    SettingSpec(
        key="trade_start_time",
        group=SESSION,
        label="Trade start time",
        help=(
            "IST. No entry is taken before this. Set after the opening range completes, or the "
            "strategy has nothing to break out of."
        ),
        unit=TIME_IST,
        effect=NEXT_SESSION,
    ),
    SettingSpec(
        key="trade_cutoff_time",
        group=SESSION,
        label="Entry cutoff time",
        help=(
            "IST. No new entry after this. It does not square off what is already open — exits follow their own rules."
        ),
        unit=TIME_IST,
        effect=NEXT_SESSION,
    ),
    SettingSpec(
        key="session_square_off_time",
        group=SESSION,
        label="Be flat by",
        help=(
            "IST. The account's deadline for holding nothing. It is a ceiling over every strategy's "
            "own square-off, not a default for it: a strategy may close earlier, none may sit past "
            "this. Set it before the broker's own forced square-off, and before the broker stops "
            'accepting intraday orders — Upstox refused a protective stop at 15:10 with "the '
            'Intraday Order window for the segment is currently closed for the day". Unlike the '
            "other exit rules this one reaches positions that are already open, because it is the "
            "broker's deadline rather than part of a trade's plan."
        ),
        unit=TIME_IST,
        is_ceiling=True,
        effect=IMMEDIATE,
    ),
    # --- signal quality ----------------------------------------------------
    SettingSpec(
        key="universe_enabled",
        group=SIGNAL_QUALITY,
        label="Rank the watchlist daily",
        help=(
            "Off, every streamed instrument is scanned every candle. On, a pre-open ranking scores "
            "them by traded value, daily ATR and the bands below, and only the top few are scanned. "
            "It fails open: a morning where the ranking has not been built yet scans everything, so "
            "turning this on cannot leave the scanner watching nothing. The ranking reads the "
            "previous session's daily candles, so an instrument subscribed today is ranked tomorrow."
        ),
        unit=BOOLEAN,
        effect=NEXT_SESSION,
    ),
    SettingSpec(
        key="universe_refresh_time",
        group=SIGNAL_QUALITY,
        label="Build the ranking at",
        help=(
            "IST. When the day's ranking is scored and written, once per session. It must be after "
            "09:15, because the gap part of the score compares the open with the previous close and "
            "that needs the first candle to have closed, and it must be before the trade start time, "
            "because a ranking built after entries begin cannot filter them. On 12 October it was "
            "set to 09:25 against a 09:15 first candle: the scanner's first look found nothing "
            "ranked, which correctly scans everything rather than nothing, and six instruments the "
            "ATR band had rejected were scanned all day. Only applies when the ranking is on."
        ),
        unit=TIME_IST,
        effect=NEXT_SESSION,
    ),
    SettingSpec(
        key="universe_min_atr_percent",
        group=SIGNAL_QUALITY,
        label="Quietest share to watch (daily ATR)",
        help=(
            "A share whose average daily range is smaller than this is not worth scanning, because "
            "the target has to be reachable inside one session. With a 0.8% stop and a 2R target, a "
            "winner needs a 1.6% move; on 9 October an AXISBANK trade was entered needing exactly "
            "that from a share that travelled 1.13% all day, and squared off flat at 15:00. Around "
            "2.5x the stop percent is where a target starts being reachable by lunchtime. Zero means "
            "no floor. Only applies when the ranking above is on."
        ),
        unit=PERCENT,
        effect=NEXT_SESSION,
    ),
    SettingSpec(
        key="universe_max_atr_percent",
        group=SIGNAL_QUALITY,
        label="Wildest share to watch (daily ATR)",
        help=(
            "The other end of the same band: above this a share moves far enough that a stop placed "
            "on structure is hit by ordinary noise. Zero means no ceiling. Only applies when the "
            "ranking is on."
        ),
        unit=PERCENT,
        is_ceiling=True,
        effect=NEXT_SESSION,
    ),
    SettingSpec(
        key="universe_min_avg_turnover",
        group=SIGNAL_QUALITY,
        label="Least traded value to watch",
        help=(
            "Average daily rupees traded, over the last twenty sessions. Below this an order of any "
            "size moves the price against itself, which shows up as slippage rather than as a "
            "refusal. Zero means no floor. Only applies when the ranking is on."
        ),
        unit=INR,
        effect=NEXT_SESSION,
    ),
    SettingSpec(
        key="universe_size",
        group=SIGNAL_QUALITY,
        label="How many shares to watch",
        help=(
            "How many of the ranked shares are scanned. Set above the number subscribed and the "
            "bands above are doing all the filtering; set it low and the ranking chooses. Only "
            "applies when the ranking is on."
        ),
        unit=COUNT,
        effect=NEXT_SESSION,
    ),
    SettingSpec(
        key="universe_max_share_price",
        group=SIGNAL_QUALITY,
        label="Most expensive share to watch",
        help=(
            "The scanner ignores anything dearer. Zero means no limit. This is a position-sizing "
            "control, not a view about expensive companies: a risk budget is spent in whole shares, "
            "so on a ₹10,000 account risking ₹100 a trade, a ₹4,777 share buys one — which spends "
            "half the budget and earns half the target, while a ₹500 share buys nineteen and spends "
            "all of it. Takes effect at the next universe refresh, not on the shares already being "
            "watched today."
        ),
        unit=INR,
        is_ceiling=True,
        effect=NEXT_SESSION,
    ),
    SettingSpec(
        key="universe_min_share_price",
        group=SIGNAL_QUALITY,
        label="Cheapest share to watch",
        help=(
            "The scanner ignores anything cheaper. Zero means no limit. A very low-priced share "
            "moves in ticks that are large fractions of its price, so a stop placed where the "
            "structure says often sits one or two ticks away."
        ),
        unit=INR,
        effect=NEXT_SESSION,
    ),
    SettingSpec(
        key="minimum_score",
        group=SIGNAL_QUALITY,
        label="Minimum signal score",
        help=(
            "Out of 100, across five components. A missing input now scores zero for its component "
            "rather than full marks, so scores are lower than they were before September 2026 and "
            "are not comparable with older sessions."
        ),
        unit=POINTS,
        effect=NEXT_SIGNAL,
    ),
    SettingSpec(
        key="regime_filter_enabled",
        group=SIGNAL_QUALITY,
        label="Only trade with the NIFTY direction",
        help=(
            "On, a long is taken only while NIFTY is BULLISH and a short only while it is BEARISH; "
            "a NEUTRAL index takes nothing. Off, the index direction is only a part of the score. "
            "On 13 November three longs were entered in the same minute on a falling day and all "
            "three were stopped. NIFTY needs 21 one-minute candles before it has a direction, so "
            "nothing is taken before about 09:36 with this on."
        ),
        unit=BOOLEAN,
        effect=NEXT_SIGNAL,
    ),
    SettingSpec(
        key="minimum_rr",
        group=SIGNAL_QUALITY,
        label="Minimum reward-to-risk",
        help=(
            "A setup whose target is closer than this multiple of its stop distance is not taken. "
            "Raising it takes fewer trades and needs a lower win rate to break even; the breakeven "
            "is roughly (1 + costs) / (1 + this)."
        ),
        unit=RATIO,
        effect=NEXT_SIGNAL,
    ),
    SettingSpec(
        key="volume_multiplier",
        group=SIGNAL_QUALITY,
        label="Relative volume threshold",
        help=(
            "Volume must be at least this multiple of the instrument's baseline. Below it the volume "
            "component scores zero. The baseline needs several sessions of history; without it the "
            "input is missing, and for strategies that require volume the signal is refused outright."
        ),
        unit=MULTIPLE,
        effect=NEXT_SIGNAL,
    ),
    SettingSpec(
        key="minimum_ema_spread_percent",
        group=SIGNAL_QUALITY,
        label="Minimum EMA separation",
        help=("Below this the market is treated as choppy and no entry is taken. A hard refusal, not a score penalty."),
        unit=PERCENT,
        effect=NEXT_SIGNAL,
    ),
    SettingSpec(
        key="retest_tolerance_percent",
        group=SIGNAL_QUALITY,
        label="Retest tolerance",
        help=(
            "How close price must come back to the broken level to count as a retest, and — since "
            "October 2026 — how far back through that level counts as the breakout failing. One band, "
            "read in both directions: inside it a marginal dip gets to reclaim, outside it the setup "
            "is over. A breakout used to survive until price reached the far side of the opening "
            "range, so it could be retested hours after it failed; signals from before that change "
            "are not comparable. Wider takes more setups, lets weaker ones through, and keeps a "
            "failing breakout alive longer."
        ),
        unit=PERCENT,
        effect=NEXT_SIGNAL,
    ),
    # --- execution ---------------------------------------------------------
    SettingSpec(
        key="stop_atr_multiple",
        group=EXECUTION,
        label="Stop distance in ATR",
        help=(
            "One of three stop floors. The widest of the structural stop, this ATR multiple and the "
            "minimum percent below is used, so raising it widens stops, reduces position size, and "
            "moves the target further away — the reward-to-risk is held, not the rupee target."
        ),
        unit=MULTIPLE,
        effect=NEXT_SIGNAL,
    ),
    SettingSpec(
        key="min_stop_distance_percent",
        group=EXECUTION,
        label="Minimum stop distance",
        help=(
            "The percent floor under the stop, protecting against a stop so tight that noise takes "
            "it out. Same trade-off as the ATR multiple: wider stop, smaller size, further target."
        ),
        unit=PERCENT,
        effect=NEXT_SIGNAL,
    ),
    SettingSpec(
        key="max_cost_to_risk_percent",
        group=EXECUTION,
        label="Maximum cost-to-risk drag",
        help=(
            "Rejects paper setups whose estimated round-trip statutory charges plus modeled slippage "
            "exceed this percentage of planned 1R risk. Tight stops inflate notional and push cost "
            "drag past 15-30% of R; 12% blocks cost traps automatically. Set to 0 to disable."
        ),
        unit=PERCENT,
        effect=NEXT_SIGNAL,
        is_ceiling=True,
    ),
    SettingSpec(
        key="max_entry_spread_bps",
        group=EXECUTION,
        label="Maximum bid-ask spread (bps)",
        help=(
            "Rejects paper entries when the live top-of-book bid-ask spread from the Upstox full "
            "feed exceeds this many basis points. Protects against illiquid wide-spread fills where "
            "crossing the spread destroys expectancy. Set to 0 to disable."
        ),
        unit=POINTS,
        effect=NEXT_SIGNAL,
        is_ceiling=True,
    ),
    SettingSpec(
        key="min_orderbook_depth_multiple",
        group=EXECUTION,
        label="Minimum top-5 depth multiple",
        help=(
            "Requires top-5 aggressive-side order-book depth (asks for longs, bids for shorts) to be "
            "at least this multiple of the trade notional before taking a paper entry. Prevents "
            "slippage in thin order books. Set to 0 to disable."
        ),
        unit=MULTIPLE,
        effect=NEXT_SIGNAL,
        is_ceiling=True,
    ),
)

# --- indicator periods ----------------------------------------------------
#
# These lived in .env, which made adjusting them a file edit and a restart and
# made the current value invisible to anyone not on the NAS. They are described
# here on the same terms as everything else, with one difference worth stating
# in each help string: they change what an indicator *means*, so a session
# measured before a change is not comparable with one measured after it.
#
# All of them are NEXT_SESSION, and that is not a limitation to apologise for.
# An EMA period changed at 11:00 would have one meaning before the change and
# another after it inside one day's data, with the strategy state machine
# holding a breakout established under the old reading.

INDICATOR_SPECS: tuple[SettingSpec, ...] = (
    SettingSpec(
        key="candle_timeframe_seconds",
        group=INDICATORS,
        label="Candle timeframe",
        help=(
            "Seconds per candle. Every indicator, the opening range and the strategy state machine all "
            "work on these, so this is the most consequential number here. Changing it does not "
            "reinterpret the day's data — it is what ticks are bucketed into, so a change mid-session "
            "would corrupt the session rather than re-measure it."
        ),
        unit=COUNT,
        effect=NEXT_SESSION,
    ),
    SettingSpec(
        key="opening_range_minutes",
        group=INDICATORS,
        label="Opening range length",
        help=(
            "Minutes from the open that form the range the breakout strategy trades around. Longer "
            "ranges are wider and break out less often; shorter ones break out on noise."
        ),
        unit=COUNT,
        effect=NEXT_SESSION,
    ),
    SettingSpec(
        key="ema_fast_period",
        group=INDICATORS,
        label="Fast EMA period",
        help=(
            "Candles in the fast moving average. Must stay below the slow period — a fast average that "
            "is slower than the slow one inverts every trend signal rather than producing an error."
        ),
        unit=COUNT,
        effect=NEXT_SESSION,
    ),
    SettingSpec(
        key="ema_slow_period",
        group=INDICATORS,
        label="Slow EMA period",
        help=(
            "Candles in the slow moving average. The gap between the two is what the EMA separation "
            "threshold measures, so widening this makes the choppy-market refusal fire less often."
        ),
        unit=COUNT,
        effect=NEXT_SESSION,
    ),
    SettingSpec(
        key="atr_period",
        group=INDICATORS,
        label="ATR period",
        help=(
            "Candles in the average true range. ATR sets the stop distance and scales the breakout "
            "score, so this indirectly changes position size on every trade."
        ),
        unit=COUNT,
        effect=NEXT_SESSION,
    ),
    SettingSpec(
        key="volume_lookback_candles",
        group=INDICATORS,
        label="Volume lookback",
        help=(
            "Candles averaged for the intraday volume comparison. Short lookbacks make relative volume "
            "jumpy; long ones blunt the confirmation the strategy is asking for."
        ),
        unit=COUNT,
        effect=NEXT_SESSION,
    ),
    SettingSpec(
        key="rvol_baseline_sessions",
        group=INDICATORS,
        label="Relative-volume baseline sessions",
        help=(
            "Past sessions needed before relative volume can be computed at all. Until that many exist "
            "the input is missing, and a strategy that requires volume refuses its signals outright "
            "rather than scoring them. Lowering it produces a number sooner and a worse one."
        ),
        unit=COUNT,
        effect=NEXT_SESSION,
    ),
    SettingSpec(
        key="daily_history_sessions",
        group=INDICATORS,
        label="Daily history sessions",
        help=(
            "Past daily candles kept for the daily ATR, the universe filters and relative strength. "
            "More history is steadier and slower to backfill."
        ),
        unit=COUNT,
        effect=NEXT_SESSION,
    ),
)

SPECS_BY_KEY: dict[str, SettingSpec] = {spec.key: spec for spec in TRADING_CONTROL_SPECS}
INDICATOR_SPECS_BY_KEY: dict[str, SettingSpec] = {spec.key: spec for spec in INDICATOR_SPECS}
# The indicator group is deliberately absent from the trading-controls order:
# those settings live under a different key and are served by their own
# endpoint, so listing the group here would promise a section the trading
# catalogue cannot fill.
GROUP_ORDER: tuple[str, ...] = (DESKS, ACCOUNT, DAILY_RISK, SESSION, SIGNAL_QUALITY, EXECUTION)
