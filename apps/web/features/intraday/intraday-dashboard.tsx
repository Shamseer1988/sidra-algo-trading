"use client";

import { ShieldAlert } from "lucide-react";

import type { PaperDay, PaperSignal, SafetyStatus, ScannerStatus, TradingControls } from "../../components/api";
import { formatPrice } from "../../lib/formatting";
import { istDate, strategyLabel } from "../../lib/strategy-names";
import { DayGlance } from "../dashboard/day-glance";
import { ScannerCard } from "../dashboard/scanner-card";
import { rupees } from "../history/money";
import { MonthPanel } from "./month-panel";

const time = (value: string) =>
  new Intl.DateTimeFormat("en-IN", { timeZone: "Asia/Kolkata", hour: "numeric", minute: "2-digit", hour12: true }).format(new Date(value)).toUpperCase();

/** The intraday desk on one page: today, what is open, what was signalled, and the month. */
export function IntradayDashboard({
  scanner, safety, signals, controls, canOperate, revision, onStart, onStop, onRefresh, onOpenPositions, onOpenHistory, onOpenStrategies, onOpenReports, onOpenSignals,
}: {
  scanner: ScannerStatus;
  safety: SafetyStatus;
  signals: PaperSignal[];
  controls: TradingControls;
  canOperate: boolean;
  revision: number;
  onStart: () => void;
  onStop: () => void;
  onRefresh: () => void;
  onOpenPositions: () => void;
  onOpenHistory: () => void;
  onOpenStrategies: () => void;
  onOpenReports: () => void;
  onOpenSignals: () => void;
}) {
  return (
    <section className="space-y-4" data-testid="intraday-dashboard">
      {safety.emergency_stop_active && (
        <div className="flex gap-3 rounded-lg border border-rose-900 bg-rose-950/40 p-4 text-sm text-rose-200">
          <ShieldAlert className="h-5 w-5 shrink-0" />
          <div><b>Emergency stop is active.</b><br />{safety.emergency_stop_reason}</div>
        </div>
      )}
      <DayGlance
        revision={revision}
        controls={controls}
        onRefresh={onRefresh}
        onOpenOrders={onOpenPositions}
        onOpenHistory={onOpenHistory}
        onOpenReports={onOpenStrategies}
        bars={false}
        middle={(paper) => (
          <>
            <ScannerCard scanner={scanner} safety={safety} signals={signals} canOperate={canOperate} onStart={onStart} onStop={onStop} />
            <div className="grid gap-4 lg:grid-cols-2">
              <OpenNow paper={paper} onOpen={onOpenPositions} />
              <LatestSignals signals={signals} onOpen={onOpenSignals} />
            </div>
          </>
        )}
      />
      <MonthPanel revision={revision} onOpenReports={onOpenReports} />
    </section>
  );
}

function OpenNow({ paper, onOpen }: { paper: PaperDay | null; onOpen: () => void }) {
  const open = paper?.positions.filter((position) => position.open_quantity > 0) ?? [];
  return (
    <article className="panel p-5" aria-label="Open on paper">
      <ListHead title="Open on paper" action="Positions" onOpen={onOpen} />
      {!paper ? (
        <Empty>Could not be read just now.</Empty>
      ) : !open.length ? (
        <Empty>Nothing is open on paper.</Empty>
      ) : (
        <ul>
          {open.map((position) => (
            <Row
              key={position.id}
              name={position.script_name}
              note={`${position.side === "SHORT" ? "Short" : "Long"} ${position.open_quantity}${position.average_entry_price === null ? "" : ` at ${formatPrice(position.average_entry_price)}`}, stop ${formatPrice(position.stop_price)}`}
              value={rupees(String(position.total_pnl), { signed: true })}
              tone={position.total_pnl > 0 ? "var(--positive)" : position.total_pnl < 0 ? "var(--negative)" : undefined}
            />
          ))}
        </ul>
      )}
    </article>
  );
}

function LatestSignals({ signals, onOpen }: { signals: PaperSignal[]; onOpen: () => void }) {
  const today = signals.filter((signal) => signal.session_date === istDate()).sort((a, b) => b.created_at.localeCompare(a.created_at));
  return (
    <article className="panel p-5" aria-label="Signals today">
      <ListHead title="Signals today" action={today.length > 5 ? `All ${today.length}` : "Signals"} onOpen={onOpen} />
      {!today.length ? (
        <Empty>No signal yet today.</Empty>
      ) : (
        <ul>
          {today.slice(0, 5).map((signal) => (
            <Row
              key={signal.id}
              name={signal.script_name ?? signal.instrument_token}
              note={`${time(signal.created_at)}${signal.strategy_version ? `, ${strategyLabel(signal.strategy_version)}` : ""}`}
              value={`${signal.side === "SHORT" ? "Short" : "Long"} at ${formatPrice(signal.entry_price)}`}
            />
          ))}
        </ul>
      )}
    </article>
  );
}

function ListHead({ title, action, onOpen }: { title: string; action: string; onOpen: () => void }) {
  return (
    <div className="mb-1 flex items-center justify-between gap-3">
      <h3 className="text-base font-bold text-white">{title}</h3>
      <button className="secondary-button px-3 py-1.5 text-xs" onClick={onOpen}>{action}</button>
    </div>
  );
}

function Row({ name, note, value, tone }: { name: string; note: string; value: string; tone?: string }) {
  return (
    <li className="flex items-center justify-between gap-3 border-b border-slate-800 py-3 last:border-0 last:pb-0">
      <span className="min-w-0">
        <b className="block truncate text-sm text-white">{name}</b>
        <span className="block text-xs text-slate-400">{note}</span>
      </span>
      <span className="numeric shrink-0 text-sm font-bold" style={{ color: tone ?? "var(--foreground)" }}>{value}</span>
    </li>
  );
}

function Empty({ children }: { children: string }) {
  return <p className="py-3 text-sm text-slate-400">{children}</p>;
}
