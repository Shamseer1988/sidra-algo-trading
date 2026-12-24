/**
 * The two trading desks, as the screen sees them.
 *
 * The server owns the switches (Settings → Trading desks) and enforces them:
 * a desk that is off opens nothing new, and its open positions keep their
 * stops and exits until they are closed. The screens of a desk that is off stay
 * in the menu, marked Off, because its history and its switch live there.
 *
 * Nothing saved means intraday on and swing off -- what every deployment did
 * before the desks existed -- so a server that predates the switches renders
 * exactly as it always has.
 */

import type { DeskMode, DeskSettings, TradingControls } from "../components/api";

export type Desk = "intraday" | "swing";
/**
 * ``portfolio`` is the Monthly portfolio desk (real money, Settings > Monthly
 * portfolio > Live). It changes what "both desks off" means: the monthly plan
 * still runs.
 */
export type DeskState = {
  intraday: boolean;
  swing: boolean;
  portfolio: boolean;
  /** Whether a desk that is on may send real orders. */
  intradayLive: boolean;
  swingLive: boolean;
};

export const DESK_MODES: { mode: DeskMode; label: string }[] = [
  { mode: "OFF", label: "Off" },
  { mode: "PAPER", label: "Paper only" },
  { mode: "LIVE", label: "Live only" },
  { mode: "BOTH", label: "Paper + live" },
];

export const allowsLive = (mode: DeskMode) => mode === "LIVE" || mode === "BOTH";

/** "UPSTOX:2" as a person reads it. */
export function routeName(route: string): string {
  const [broker, account] = route.split(":");
  if (broker === "NONE") return "Nowhere";
  if (broker === "UPSTOX") return `Upstox Account ${account ?? "1"}`;
  return broker === "FIRSTOCK" ? "Firstock" : "Fyers";
}

/** What a desk does with these settings, in one or two plain sentences. */
export function deskOutcome(desk: Desk, settings: DeskSettings, swingLiveOn: boolean): string {
  const { mode, live_strategies: live, paper_strategies: paper } = settings;
  if (mode === "OFF") return "Opens nothing new. Positions already open keep their stops and exits.";
  if (mode === "PAPER") {
    const all = [...live, ...paper];
    const moved = live.length ? ` ${live.join(", ")} ${live.length === 1 ? "is" : "are"} set to Live and will run on paper.` : "";
    return `${all.length ? `On paper: ${all.join(", ")}.` : "No strategy is on."} No real order is sent.${desk === "intraday" ? moved : ""}`;
  }
  const onPaper = mode === "BOTH" ? (paper.length ? ` On paper: ${paper.join(", ")}.` : "") : " Paper strategies pause.";
  if (!live.length) return `No strategy is set to Live, so no real order is sent.${onPaper}`;
  if (settings.broker === "NONE") return `Real orders go nowhere, so none is sent.${onPaper}`;
  if (desk === "swing" && !swingLiveOn) return `The live switch on Swing › Live is off, so no real order is sent.${onPaper}`;
  const where = routeName(`${settings.broker}:${settings.account}`);
  return `Real orders on ${where}: ${live.join(", ")}.${onPaper}`;
}

export function deskState(
  controls:
    | Pick<TradingControls, "intraday_desk_enabled" | "swing_desk_enabled" | "intraday_desk_trades" | "swing_desk_trades">
    | null
    | undefined,
  portfolioEnabled = false,
): DeskState {
  return {
    intraday: controls?.intraday_desk_enabled ?? true,
    swing: controls?.swing_desk_enabled ?? false,
    portfolio: portfolioEnabled,
    intradayLive: (controls?.intraday_desk_trades ?? "BOTH") !== "PAPER",
    // A server that predates the setting had a paper-only swing desk.
    swingLive: (controls?.swing_desk_trades ?? "PAPER") !== "PAPER",
  };
}

export type DeskNotice = { tone: "info" | "warn" | "bad"; title: string; body: string };

const PORTFOLIO_ON = " The Monthly portfolio desk (real money) is on and makes its monthly plan as usual.";

/**
 * What to say above every page, or nothing.
 *
 * Nothing in the normal state (intraday on, swing off, with or without the
 * Monthly portfolio desk). Every other state is one somebody chose and should
 * not forget, so it is stated on every screen in plain words: what stops, and
 * -- the part people worry about -- what does not.
 */
export function deskNotice(state: DeskState): DeskNotice | null {
  if (!state.intraday && !state.swing) {
    if (state.portfolio) {
      return {
        tone: "warn",
        title: "Only the Monthly portfolio desk is on",
        body:
          "Intraday and swing trading are off: no new intraday or swing trades. Any position still open keeps its stop " +
          "and is closed on its own rules." +
          PORTFOLIO_ON,
      };
    }
    return {
      tone: "bad",
      title: "Both trading desks are off",
      body: "No new trades will be opened. Any position still open keeps its stop and is closed on its own rules.",
    };
  }
  if (!state.intraday) {
    return {
      tone: "warn",
      title: "Intraday trading is off",
      body:
        "No new intraday trades. Intraday positions already open keep their stops and are still closed by the " +
        `square-off time. Swing trading is on${state.swingLive ? "" : ", on paper only"}.` +
        (state.portfolio ? PORTFOLIO_ON : ""),
    };
  }
  if (!state.intradayLive && !(state.swing && state.swingLive)) {
    return {
      tone: "info",
      title: "Paper trading only",
      body: `The intraday ${state.swing ? "and swing desks send" : "desk sends"} no real order.` + (state.portfolio ? PORTFOLIO_ON : ""),
    };
  }
  if (state.swing && state.swingLive) {
    return {
      tone: "info",
      title: "Swing trading is on",
      body:
        "Real swing buys wait for your approval on Swing › Live." +
        (state.intradayLive ? "" : " Intraday trading is on paper only.") +
        (state.portfolio ? PORTFOLIO_ON : ""),
    };
  }
  if (state.swing) {
    return {
      tone: "info",
      title: "Swing trading is on — paper only",
      body:
        "Each evening the swing desk plans and simulates trades with ₹1,00,000 of paper money. No swing order is sent to the " +
        "broker. Intraday trading is working as normal." +
        (state.portfolio ? PORTFOLIO_ON : ""),
    };
  }
  return null;
}
