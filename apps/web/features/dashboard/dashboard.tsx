import {
  Activity,
  LockKeyhole,
  Radio,
  ShieldAlert,
  ShieldCheck,
  TriangleAlert,
} from "lucide-react";

import type { PaperSignal, PortfolioLive, SafetyStatus, ScannerStatus, TradingControls } from "../../components/api";

import { DayGlance } from "./day-glance";
import { PortfolioHero } from "./portfolio-hero";

type Service = readonly [string, { status: string; detail: string }, typeof Activity];

function statusClass(status: string) {
  const value = status.toLowerCase();
  if (["healthy", "running", "live", "configured"].includes(value)) return "status-good";
  if (["not_configured", "stopped", "disconnected", "degraded"].includes(value)) return "status-watch";
  return "status-bad";
}

export function Dashboard({
  services,
  scanner,
  safety,
  signals,
  canOperate,
  onStart,
  onStop,
  onRefresh,
  onOpenOrders,
  onOpenHistory,
  onOpenReports,
  onOpenPortfolio,
  revision,
  controls,
  intraday = true,
  portfolio,
}: {
  portfolio: PortfolioLive | null | undefined;
  services: readonly Service[];
  scanner: ScannerStatus;
  safety: SafetyStatus;
  signals: PaperSignal[];
  canOperate: boolean;
  onStart: () => void;
  onStop: () => void;
  onRefresh: () => void;
  onOpenOrders: () => void;
  onOpenHistory: () => void;
  onOpenReports: () => void;
  onOpenPortfolio: () => void;
  /** Changes when something traded or Refresh was pressed. */
  revision: number;
  controls: TradingControls;
  /** False while the intraday desk is switched off: its scanner and signals are not shown. */
  intraday?: boolean;
}) {
  // Read from the backend rather than asserted. These were Release-1 constants,
  // which meant the panel kept reporting a locked paper system after the lock
  // was removed — the one thing this panel must never get wrong.
  const armed = safety.live_execution_available;
  const configuredLive = safety.application_mode === "LIVE" && safety.live_trading_enabled;
  const liveValue = armed ? "OPEN" : configuredLive ? "ARMABLE" : "LOCKED";
  const liveNote = armed
    ? "Gates passed and armed; real orders can be sent"
    : configuredLive
      ? "Runtime is live; readiness gates still hold submission"
      : `Runtime is ${safety.application_mode}; no order can reach a broker`;
  const perimeterHeadline = armed ? "Live submission is open" : "Safety boundary intact";
  const submissionHint = armed
    ? "Every readiness gate passed and an administrator has armed submission. Real orders can reach the broker."
    : "The broker order path exists but at least one readiness gate is holding it shut.";

  const alerted = signals.filter((signal) => signal.status === "PAPER_ALERTED").length;
  const longSignals = signals.filter((signal) => signal.side === "LONG").length;
  const shortSignals = signals.length - longSignals;

  return (
    <section>
      {safety.emergency_stop_active && (
        <div className="mb-4 flex gap-3 rounded-lg border border-rose-900 bg-rose-950/40 p-4 text-sm text-rose-200">
          <ShieldAlert className="h-5 w-5 shrink-0" />
          <div><b>Emergency stop is active.</b><br />{safety.emergency_stop_reason}</div>
        </div>
      )}

      <PortfolioHero live={portfolio} onOpenPortfolio={onOpenPortfolio} />

      {intraday && (
        <section data-testid="intraday-strip">
          <DayGlance revision={revision} controls={controls} onRefresh={onRefresh} onOpenOrders={onOpenOrders} onOpenHistory={onOpenHistory} onOpenReports={onOpenReports} />
          <article className="panel mt-4 flex flex-wrap items-center gap-4 px-5 py-4" data-testid="scanner-card">
            <div className="min-w-0 flex-1">
              <p className="eyebrow">Today&apos;s intraday · scanner</p>
              <p className="mt-1 text-sm text-slate-400">{scanner.detail}</p>
              <p className="mt-1 text-xs text-slate-500">{signals.length} recent signals ({longSignals} long · {shortSignals} short) · {alerted} alerts confirmed on Telegram</p>
            </div>
            <span className={`status-pill ${statusClass(scanner.status)}`}><Radio className="h-3 w-3" />{scanner.status}</span>
            {canOperate && (
              <div className="flex flex-wrap gap-2">
                <button className="primary-button" disabled={scanner.status === "RUNNING" || safety.emergency_stop_active} onClick={onStart}>
                  <Activity className="h-4 w-4" />Start scanner
                </button>
                <button className="secondary-button" disabled={scanner.status === "STOPPED"} onClick={onStop}>
                  <TriangleAlert className="h-4 w-4" />Stop scanner
                </button>
              </div>
            )}
          </article>
        </section>
      )}

      <article className="panel mt-4 p-5" data-testid="safety-perimeter">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2">
            {armed ? <ShieldAlert className="h-5 w-5 text-rose-400" /> : <LockKeyhole className="h-5 w-5 text-emerald-400" />}
            <div>
              <p className="eyebrow">Safety &amp; system perimeter</p>
              <h3 className="text-base font-semibold text-white" title={submissionHint}>{perimeterHeadline}</h3>
            </div>
          </div>
          <div className="flex flex-wrap items-center gap-2 text-xs">
            <span className={`status-pill ${armed ? "status-bad" : "status-good"}`} title="Execution mode">{safety.application_mode}</span>
            <span className="status-pill status-muted" title={liveNote}>Live execution {liveValue}</span>
            <span className="status-pill status-muted" title={submissionHint}>Broker submission {armed ? "Open" : "Locked"}</span>
            <span className="status-pill status-muted">Paper tracking {safety.paper_tracking_enabled ? "ACTIVE" : "PAUSED"}</span>
            <span className="flex items-center gap-1 text-slate-400">
              Emergency protection
              {safety.emergency_stop_active
                ? <span className="flex items-center gap-1 font-medium text-rose-300"><ShieldAlert className="h-3.5 w-3.5" />STOPPED</span>
                : <span className="flex items-center gap-1 font-medium text-emerald-300"><ShieldCheck className="h-3.5 w-3.5" />Ready</span>}
            </span>
          </div>
        </div>
        <ul className="mt-4 flex flex-wrap gap-2 border-t border-slate-800 pt-4" aria-label="System status, verified by the backend">
          {services.map(([name, item, Icon]) => (
            <li key={name} className="flex items-center gap-1.5 rounded-md border border-slate-800 px-2.5 py-1.5 text-xs text-slate-300" title={item.detail}>
              <Icon className="h-3.5 w-3.5 text-slate-500" />{name}
              <span className={`status-pill ${statusClass(item.status)}`}>{item.status.replaceAll("_", " ")}</span>
            </li>
          ))}
        </ul>
      </article>
    </section>
  );
}
