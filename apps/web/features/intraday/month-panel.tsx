"use client";

import { useEffect, useState } from "react";

import { api, type HistoryDay, type HistoryOverview } from "../../components/api";
import { LineChart, runningTotal, StatRow, StatTile, wholeRupees } from "../../components/charts";
import { usePolling } from "../../lib/use-polling";
import { istDate } from "../../lib/strategy-names";
import { percent, ratio, rupees, toNumber } from "../history/money";

type Ledger = "PAPER" | "LIVE";
type Month = { overview: HistoryOverview; days: HistoryDay[] };
/** Fewer closed trades than this and the averages are mostly luck. */
const FEW_TRADES = 30;

const short = (date: string) =>
  new Date(`${date}T00:00:00Z`).toLocaleDateString("en-IN", { day: "numeric", month: "short", timeZone: "UTC" });

async function read(mode: Ledger): Promise<Month> {
  const range = { from_date: istDate(29), to_date: istDate(), mode };
  const [overview, days] = await Promise.all([api.historyOverview(range), api.historyDaily(range)]);
  return { overview, days };
}

/** The last 30 days of one ledger. Paper and live are never added together. */
export function MonthPanel({ revision, onOpenReports }: { revision: number; onOpenReports: () => void }) {
  const [ledger, setLedger] = useState<Ledger>("PAPER");
  const [tick, setTick] = useState(0);
  const [month, setMonth] = useState<{ ledger: Ledger; value: Month | null } | null>(null);
  usePolling(() => setTick((value) => value + 1), 60_000);

  useEffect(() => {
    let current = true;
    void read(ledger).then(
      (value) => current && setMonth({ ledger, value }),
      () => current && setMonth({ ledger, value: null }),
    );
    return () => { current = false; };
  }, [ledger, revision, tick]);

  // Never one ledger's figures under the other's name while the next is read.
  const ready = month?.ledger === ledger ? month : null;
  const overview = ready?.value?.overview;
  const closed = overview ? overview.trades - overview.open_trades : 0;
  const net = toNumber(overview?.net_pnl);

  return (
    <section className="space-y-3" data-testid="month-panel" aria-label="Last 30 days">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h3 className="text-lg font-bold text-white">Last 30 days</h3>
        <div role="group" aria-label="Ledger" className="flex gap-1">
          {(["PAPER", "LIVE"] as const).map((value) => (
            <button key={value} type="button" aria-pressed={ledger === value} className={`${ledger === value ? "primary-button" : "secondary-button"} px-3 py-1.5 text-xs`} onClick={() => setLedger(value)}>
              {value === "PAPER" ? "Paper" : "Live"}
            </button>
          ))}
        </div>
      </div>
      {!ready ? (
        <div className="skeleton h-72" />
      ) : !overview ? (
        <p className="panel p-5 text-sm text-slate-400">Could not be read just now. It will be tried again in a minute.</p>
      ) : (
        <>
          <StatRow label={`Last 30 days, ${ledger === "PAPER" ? "paper" : "live"}`}>
            <StatTile label="Net, after charges" value={rupees(overview.net_pnl, { signed: true })} tone={!net ? undefined : net > 0 ? "good" : "bad"} note={`Charges ${rupees(overview.charges)}`} />
            <StatTile label="Win rate" value={percent(overview.win_rate_percent)} note={`${overview.wins} won, ${overview.losses} lost`} />
            <StatTile label="Average trade" value={rupees(overview.expectancy, { signed: true })} note={`Profit factor ${ratio(overview.profit_factor)}`} />
            <StatTile label="Closed trades" value={closed} note={closed < FEW_TRADES ? "Too few to judge a strategy" : `Over ${overview.trading_days} days`} />
          </StatRow>
          <article className="panel p-5">
            <div className="mb-3 flex flex-wrap items-center justify-between gap-3">
              <h4 className="text-base font-bold text-white">{ledger === "PAPER" ? "Paper" : "Live"} result, day by day</h4>
              <button className="secondary-button px-3 py-1.5 text-xs" onClick={onOpenReports}>Open reports</button>
            </div>
            <ResultLine days={ready.value?.days ?? []} />
          </article>
        </>
      )}
    </section>
  );
}

/** The month's shape, from the same net the tile above it shows. For drawing only. */
function ResultLine({ days }: { days: HistoryDay[] }) {
  const sorted = [...days].sort((a, b) => a.session_date.localeCompare(b.session_date));
  if (!sorted.length) return <p className="text-sm text-slate-400">No trades in the last 30 days.</p>;
  const points = runningTotal(sorted.map((day) => ({ label: short(day.session_date), value: toNumber(day.net_pnl) ?? 0 })));
  return <LineChart zero points={points} name="Total so far" format={wholeRupees} />;
}
