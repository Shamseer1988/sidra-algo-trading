import { type Activity, LockKeyhole, ShieldAlert, ShieldCheck } from "lucide-react";

import type { PaperSignal, PortfolioLive, SafetyStatus, ScannerStatus } from "../../components/api";

import type { DeskState } from "../../lib/desks";
import { statusTone } from "../../lib/formatting";
import { DeskCards } from "./desk-cards";
import { ScannerCard } from "./scanner-card";

type Service = readonly [string, { status: string; detail: string }, typeof Activity];

/** Home: the three desks, what needs a person, the scanner, and whether the system is well. */
export function Dashboard({
  services,
  scanner,
  safety,
  signals,
  canOperate,
  onStart,
  onStop,
  onOpenDesk,
  revision,
  desks,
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
  onOpenDesk: (workspace: "intraday" | "swing" | "portfolio", tab: string | null) => void;
  /** Changes when something traded. */
  revision: number;
  desks: DeskState;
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

  return (
    <section>
      {safety.emergency_stop_active && (
        <div className="mb-4 flex gap-3 rounded-lg border border-rose-900 bg-rose-950/40 p-4 text-sm text-rose-200">
          <ShieldAlert className="h-5 w-5 shrink-0" />
          <div><b>Emergency stop is active.</b><br />{safety.emergency_stop_reason}</div>
        </div>
      )}

      <DeskCards desks={desks} portfolio={portfolio} revision={revision} onOpen={onOpenDesk} />

      {desks.intraday && (
        <div className="mt-4">
          <ScannerCard scanner={scanner} safety={safety} signals={signals} canOperate={canOperate} onStart={onStart} onStop={onStop} />
        </div>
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
              <span className={`status-pill ${statusTone(item.status)}`}>{item.status.replaceAll("_", " ")}</span>
            </li>
          ))}
        </ul>
      </article>
    </section>
  );
}
