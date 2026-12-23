"use client";

import { ArrowUpRight, CircleCheck, TriangleAlert } from "lucide-react";
import { useCallback, useEffect, useState } from "react";

import { api, planDayText, type HistoryOverview, type PaperDay, type PortfolioAnalytics, type PortfolioLive, type SwingLiveView, type SwingSummary } from "../../components/api";
import type { DeskState } from "../../lib/desks";
import { usePolling } from "../../lib/use-polling";
import { istDate } from "../../lib/strategy-names";
import { rupees as money, toNumber } from "../history/money";
import { planStep, rupees, STEPS } from "../portfolio/portfolio-pro";

type Read = {
  paper: PaperDay | null;
  live: HistoryOverview | null;
  swing: SwingSummary | null;
  swingLive: SwingLiveView | null;
  portfolio: PortfolioAnalytics | null;
};

const settled = <T,>(result: PromiseSettledResult<T>): T | null => (result.status === "fulfilled" ? result.value : null);
const ink = (value: number | null | undefined) => (!value ? "var(--foreground)" : value > 0 ? "var(--positive)" : "var(--negative)");
const day = (iso: string) => new Date(`${iso}T00:00:00Z`).toLocaleDateString("en-IN", { day: "numeric", month: "short", timeZone: "UTC" });

type Todo = { title: string; detail: string; open: () => void };

/**
 * The three desks side by side, and what is waiting for a person.
 *
 * Paper and real money are named on every figure and never added, and neither
 * are the desks: a sum of simulated and real rupees would describe nothing.
 *
 * `portfolio` is the shell's copy of the live desk, which it reads for the
 * banner anyway: undefined while loading, null when it could not be read.
 */
export function DeskCards({ desks, portfolio, revision, onOpen }: {
  desks: DeskState;
  portfolio: PortfolioLive | null | undefined;
  revision: number;
  onOpen: (workspace: "intraday" | "swing" | "portfolio", tab: string | null) => void;
}) {
  const [read, setRead] = useState<Read | null>(null);
  const load = useCallback(async () => {
    const today = istDate();
    // Settled one by one: a desk that cannot be read must not blank the others.
    const [paper, live, swing, swingLive, book] = await Promise.allSettled([
      api.paperDay({}),
      api.historyOverview({ from_date: today, to_date: today, mode: "LIVE" }),
      api.swingSummary(),
      api.swingLive(),
      api.portfolioAnalytics(),
    ]);
    setRead({ paper: settled(paper), live: settled(live), swing: settled(swing), swingLive: settled(swingLive), portfolio: settled(book) });
  }, []);
  // eslint-disable-next-line react-hooks/set-state-in-effect -- the state is set after the reads answer
  useEffect(() => { void load(); }, [load, revision]);
  usePolling(load, 60_000);

  if (!read) return <div className="grid gap-4 lg:grid-cols-3">{[0, 1, 2].map((item) => <div key={item} className="skeleton h-56" />)}</div>;

  const { paper, live, swing, swingLive } = read;
  const book = read.portfolio?.book;
  const manual = portfolio?.settings.mode === "MANUAL";
  const step = portfolio ? planStep(portfolio.plan, manual) : null;

  const todos: Todo[] = [];
  if (portfolio?.settings.enabled && portfolio.plan && step !== null && step > 0 && step < STEPS.length) {
    todos.push({ title: `Portfolio: ${STEPS[step]}${manual && step === 2 ? " on Kite" : ""}`, detail: "This month's plan is waiting for you.", open: () => onOpen("portfolio", "live") });
  }
  if (portfolio?.calendar_missing_year) {
    todos.push({ title: `Confirm the ${portfolio.calendar_missing_year} NSE holidays`, detail: "No portfolio plan can be made in that year until then.", open: () => onOpen("portfolio", "settings") });
  }
  if (swingLive?.plan?.status === "PROPOSED" && swingLive.plan.for_session >= swingLive.today) {
    todos.push({ title: "Swing: approve or refuse the live plan", detail: `Real orders for ${day(swingLive.plan.for_session)}. Nothing is sent without your approval.`, open: () => onOpen("swing", "live") });
  }
  const unread = portfolio === null || !swingLive;

  return (
    <div className="space-y-4" data-testid="desk-cards">
      <article className="panel p-5" data-testid="needs-you">
        <h2 className="text-base font-bold text-white">Needs you</h2>
        {todos.length ? (
          <ul>
            {todos.map((todo) => (
              <li key={todo.title} className="flex items-center gap-3 border-b border-slate-800 py-3 last:border-0 last:pb-0">
                <TriangleAlert className="h-5 w-5 shrink-0 text-amber-400" />
                <span className="min-w-0 flex-1">
                  <b className="block text-sm text-white">{todo.title}</b>
                  <span className="block text-xs text-slate-400">{todo.detail}</span>
                </span>
                <button className="secondary-button shrink-0 px-3 py-1.5 text-xs" aria-label={`Open: ${todo.title}`} onClick={todo.open}>Open</button>
              </li>
            ))}
          </ul>
        ) : unread ? null : (
          <p className="mt-2 flex items-center gap-2 text-sm text-slate-400"><CircleCheck className="h-4 w-4 text-emerald-400" />Nothing is waiting for you.</p>
        )}
        {unread && <p className="mt-2 text-xs text-slate-400">{portfolio === null ? "The portfolio desk" : "The swing live desk"} could not be read, so this list may be short.</p>}
      </article>

      <div className="grid gap-4 lg:grid-cols-3">
        <DeskCard area="intraday" name="Intraday" on={desks.intraday} onOpen={() => onOpen("intraday", null)}
          label="Paper today, after charges"
          value={paper ? money(String(paper.totals.net_pnl), { signed: true }) : null}
          color={ink(paper?.totals.net_pnl)}
          facts={[
            ["Paper trades", paper ? `${paper.totals.trades} (${paper.totals.open_positions} open)` : "—"],
            ["Real money today", live ? (live.trades ? money(live.net_pnl, { signed: true }) : "No trade") : "—", live?.trades ? ink(toNumber(live.net_pnl)) : undefined],
          ]}
        />
        <DeskCard area="swing" name="Swing" on={desks.swing} onOpen={() => onOpen("swing", "portfolio")}
          label="Open paper result"
          value={swing ? rupees(swing.unrealised) : null}
          color={ink(swing?.unrealised)}
          facts={[
            ["Open positions", swing ? `${swing.open_positions.length} of ${swing.max_open_positions}` : "—"],
            ["Planned next session", swing ? String(swing.planned.length) : "—"],
          ]}
        />
        <DeskCard area="portfolio" name="Portfolio" on={desks.portfolio} onOpen={() => onOpen("portfolio", "overview")}
          label={portfolio?.book?.rehearsal ? "Rehearsal book, real money" : "Value, real money"}
          value={read.portfolio ? (book ? rupees(book.value) : "Not started") : null}
          color="var(--foreground)"
          facts={[
            ["Gain", book ? rupees(book.gain) : "—", ink(book?.gain)],
            ["Next plan", !portfolio ? "—" : portfolio.next_plan_day ? `${day(portfolio.next_plan_day)}${portfolio.settings.enabled ? "" : ", if switched on"}` : portfolio.settings.enabled ? planDayText(portfolio.settings.plan_from_day) : "Desk is off"],
          ]}
        />
      </div>
    </div>
  );
}

function DeskCard({ area, name, on, label, value, color, facts, onOpen }: {
  area: string;
  name: string;
  on: boolean;
  label: string;
  value: string | null;
  color: string;
  facts: [string, string, string?][];
  onOpen: () => void;
}) {
  return (
    <article className="panel desk-card p-5" data-desk={area} aria-label={`${name} desk`}>
      <div className="flex items-center justify-between gap-3">
        <h2 className="desk-card-name">{name}</h2>
        <span className="status-pill status-muted">{on ? "On" : "Off"}</span>
      </div>
      <p className="mt-4 text-xs font-semibold text-slate-400">{label}</p>
      {value === null ? <p className="mt-1 text-sm text-slate-400">Could not be read just now.</p> : <p className="numeric mt-1 text-3xl font-extrabold" style={{ color }}>{value}</p>}
      <dl className="mt-4 space-y-2 border-t border-slate-800 pt-3 text-sm">
        {facts.map(([term, text, tone]) => (
          <div key={term} className="flex justify-between gap-3">
            <dt className="text-slate-400">{term}</dt>
            <dd className="numeric text-right font-bold" style={{ color: tone ?? "var(--foreground)" }}>{text}</dd>
          </div>
        ))}
      </dl>
      <button className="secondary-button mt-4 w-full justify-center" onClick={onOpen}>Open {name.toLowerCase()}<ArrowUpRight className="h-4 w-4" /></button>
    </article>
  );
}
