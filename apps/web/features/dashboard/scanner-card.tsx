import { Activity, Radio, TriangleAlert } from "lucide-react";

import type { PaperSignal, SafetyStatus, ScannerStatus } from "../../components/api";
import { statusTone } from "../../lib/formatting";

/** Whether the scanner is running, and the two buttons that start and stop it. */
export function ScannerCard({ scanner, safety, signals, canOperate, onStart, onStop }: {
  scanner: ScannerStatus;
  safety: SafetyStatus;
  signals: PaperSignal[];
  canOperate: boolean;
  onStart: () => void;
  onStop: () => void;
}) {
  const alerted = signals.filter((signal) => signal.status === "PAPER_ALERTED").length;
  const longSignals = signals.filter((signal) => signal.side === "LONG").length;
  return (
    <article className="panel flex flex-wrap items-center gap-4 px-5 py-4" data-testid="scanner-card">
      <div className="min-w-0 flex-1 basis-64">
        <p className="eyebrow">Today&apos;s intraday · scanner</p>
        <p className="mt-1 text-sm text-slate-400">{scanner.detail}</p>
        <p className="mt-1 text-xs text-slate-500">{signals.length} recent signals ({longSignals} long · {signals.length - longSignals} short) · {alerted} alerts confirmed on Telegram</p>
      </div>
      <span className={`status-pill ${statusTone(scanner.status)}`}><Radio className="h-3 w-3" />{scanner.status}</span>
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
  );
}
