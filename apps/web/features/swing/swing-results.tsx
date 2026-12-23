"use client";

import type { SwingPosition } from "../../components/api";
import { BarList, LineChart, runningTotal, StatRow, StatTile, wholeRupees } from "../../components/charts";
import { REASON_LABELS, STRATEGY_LABELS } from "./labels";

/** Fewer closed trades than this and the averages are mostly luck. */
const FEW_TRADES = 30;

type Closed = SwingPosition & { exit_date: string; net_pnl: number };

/** Trades that count: sold, and not voided because a split was misread as a fall. The server leaves the same ones out. */
const closedTrades = (rows: SwingPosition[]): Closed[] =>
  rows
    .filter((row): row is Closed => row.status === "CLOSED" && row.exit_reason !== "corporate action" && row.exit_date !== null && row.net_pnl !== null)
    .sort((a, b) => a.exit_date.localeCompare(b.exit_date));

const signed = (value: number) => (value > 0 ? `+${wholeRupees(value)}` : wholeRupees(value));
const total = (rows: Closed[]) => rows.reduce((sum, row) => sum + row.net_pnl, 0);
const day = (date: string) => new Date(`${date}T00:00:00Z`).toLocaleDateString("en-IN", { day: "numeric", month: "short", timeZone: "UTC" });
const month = (key: string) => new Date(`${key}-01T00:00:00Z`).toLocaleDateString("en-IN", { month: "long", year: "numeric", timeZone: "UTC" });

function grouped(rows: Closed[], key: (row: Closed) => string): [string, Closed[]][] {
  const groups = new Map<string, Closed[]>();
  for (const row of rows) groups.set(key(row), [...(groups.get(key(row)) ?? []), row]);
  return [...groups];
}

const count = (rows: Closed[]) => `${rows.length} trade${rows.length === 1 ? "" : "s"}`;

/** Closed trades added up one after another. */
export function ClosedLine({ rows, onOpen }: { rows: SwingPosition[]; onOpen?: () => void }) {
  const closed = closedTrades(rows);
  return (
    <article className="panel p-5" aria-label="Closed result over time">
      <div className="mb-3 flex flex-wrap items-center justify-between gap-3">
        <h3 className="text-base font-bold text-white">Closed result over time</h3>
        {onOpen && <button className="secondary-button px-3 py-1.5 text-xs" onClick={onOpen}>Open reports</button>}
      </div>
      {closed.length ? (
        <LineChart zero points={runningTotal(closed.map((row) => ({ label: `${row.symbol}, ${day(row.exit_date)}`, value: row.net_pnl })))} name="Total so far" format={wholeRupees} />
      ) : (
        <p className="text-sm text-slate-400">The line starts with the first closed trade.</p>
      )}
    </article>
  );
}

/** What the closed paper trades add up to: by month, by strategy, and why each one ended. */
export function SwingResults({ rows, truncated }: { rows: SwingPosition[]; truncated: boolean }) {
  const closed = closedTrades(rows);
  if (!closed.length) return null;
  const net = total(closed);
  const wins = closed.filter((row) => row.net_pnl > 0).length;
  const days = closed.reduce((sum, row) => sum + row.holding_days, 0) / closed.length;
  const bars = (groups: [string, Closed[]][], label: (key: string) => string) =>
    groups.map(([key, items]) => ({ label: label(key), note: count(items), value: total(items), text: signed(total(items)), signed: true }));
  const reasons = grouped(closed, (row) => row.exit_reason ?? "").sort((a, b) => b[1].length - a[1].length);
  return (
    <div className="space-y-4" data-testid="swing-results">
      <StatRow label="Closed paper trades">
        <StatTile label="Closed result" value={signed(net)} tone={net > 0 ? "good" : net < 0 ? "bad" : undefined} note="After charges" />
        <StatTile label="Win rate" value={`${((wins / closed.length) * 100).toFixed(0)}%`} note={`${wins} of ${count(closed)}`} />
        <StatTile label="Average trade" value={signed(net / closed.length)} note={closed.length < FEW_TRADES ? "Too few to judge a strategy" : "After charges"} />
        <StatTile label="Average hold" value={`${days.toFixed(1)} days`} note="Trading days" />
      </StatRow>
      {truncated && <p className="text-xs text-slate-400">Only the newest 500 plans and trades are counted here.</p>}
      <div className="grid gap-4 lg:grid-cols-3">
        <article className="panel p-5"><h3 className="mb-4 text-base font-bold text-white">By month closed</h3><BarList items={bars(grouped(closed, (row) => row.exit_date.slice(0, 7)).reverse(), month)} /></article>
        <article className="panel p-5"><h3 className="mb-4 text-base font-bold text-white">By strategy</h3><BarList items={bars(grouped(closed, (row) => row.strategy), (key) => STRATEGY_LABELS[key] ?? key)} /></article>
        <article className="panel p-5"><h3 className="mb-4 text-base font-bold text-white">Why trades closed</h3><BarList items={reasons.map(([key, items]) => ({ label: REASON_LABELS[key] ?? (key || "Not recorded"), value: items.length, text: String(items.length) }))} /></article>
      </div>
    </div>
  );
}
