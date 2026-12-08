/**
 * The two trading desks, as the screen sees them.
 *
 * The server owns the switches (Settings → Trading desks) and enforces them:
 * a desk that is off opens nothing new, and its open positions keep their
 * stops and exits until they are closed. This file only decides what to show,
 * which is why hiding a page here never switches anything off.
 *
 * Nothing saved means intraday on and swing off -- what every deployment did
 * before the desks existed -- so a server that predates the switches renders
 * exactly as it always has.
 */

import type { TradingControls } from "../components/api";

export type Desk = "intraday" | "swing";
/**
 * ``portfolio`` is the Monthly portfolio desk (real money, Settings > Monthly
 * portfolio > Live). It has no menu tag -- the Monthly portfolio screens always
 * show -- but it changes what "both desks off" means: the monthly plan still runs.
 */
export type DeskState = { intraday: boolean; swing: boolean; portfolio: boolean };

export function deskState(
  controls: Pick<TradingControls, "intraday_desk_enabled" | "swing_desk_enabled"> | null | undefined,
  portfolioEnabled = false,
): DeskState {
  return {
    intraday: controls?.intraday_desk_enabled ?? true,
    swing: controls?.swing_desk_enabled ?? false,
    portfolio: portfolioEnabled,
  };
}

/** A screen tagged with a desk shows only while that desk is on; an untagged one always shows. */
export function deskVisible(desk: Desk | undefined, state: DeskState): boolean {
  return desk === undefined ? true : state[desk];
}

export function visibleSections<Item extends { desk?: Desk }, Section extends { items: Item[] }>(
  sections: Section[],
  state: DeskState,
): Section[] {
  return sections
    .map((section) => ({ ...section, items: section.items.filter((item) => deskVisible(item.desk, state)) }))
    .filter((section) => section.items.length > 0);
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
        "square-off time. Swing trading is on, on paper only." +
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

/** Plain words for the confirmation step, so a switch never changes on one tap. */
export function switchConsequence(desk: Desk, turningOn: boolean): string {
  if (desk === "intraday") {
    return turningOn
      ? "From the next candle the scanner looks for intraday trades again, within your trading window and limits."
      : "From the next candle no new intraday trade is opened. Positions already open are not abandoned: their stops, targets and the square-off keep working until they close.";
  }
  return turningOn
    ? "Each evening after the close the swing desk plans trades for the next session and simulates them with the paper capital set in Settings › Swing trading. No swing order is sent to the broker."
    : "No new swing plans. Paper positions already open are still managed until they close; plans not yet bought are cancelled.";
}
