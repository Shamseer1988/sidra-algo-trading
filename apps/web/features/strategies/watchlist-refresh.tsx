"use client";

import { RefreshCw } from "lucide-react";
import { useState } from "react";

import { api, type WatchlistRefresh, type WatchlistView, type WatchShare } from "../../components/api";
import { Modal } from "../../components/modal";

/**
 * Keeps the paper watchlist on NSE's current 500 most traded shares: by itself
 * each trading evening, or now, after showing what would come in and go out.
 */

const message = (error: unknown, fallback: string) => (error instanceof Error ? error.message : fallback);

function Names({ title, shares, tone }: { title: string; shares: WatchShare[]; tone: string }) {
  return (
    <div>
      <p className="text-sm font-semibold text-slate-200">
        {title} · {shares.length}
      </p>
      <p className={`mt-1 max-h-40 overflow-y-auto text-xs leading-5 ${tone}`}>{shares.length ? shares.map((share) => share.symbol).join(", ") : "None"}</p>
    </div>
  );
}

export function WatchlistRefreshPanel({
  status,
  liveAll,
  isAdmin,
  unsaved,
  onSaved,
  onMessage,
}: {
  liveAll: boolean;
  status: NonNullable<WatchlistView["refresh"]>;
  isAdmin: boolean;
  unsaved: boolean;
  onSaved: (view: WatchlistView) => void;
  onMessage: (message: string) => void;
}) {
  const [preview, setPreview] = useState<WatchlistRefresh | null>(null);
  const [reason, setReason] = useState("Follow NSE's most traded shares");
  const [busy, setBusy] = useState(false);

  async function run(action: () => Promise<void>, fallback: string) {
    setBusy(true);
    try {
      await action();
    } catch (error) {
      onMessage(message(error, fallback));
    } finally {
      setBusy(false);
    }
  }

  const look = () => run(async () => setPreview(await api.previewWatchlistRefresh()), "Could not read NSE's files");
  const automatic = (enabled: boolean) =>
    run(async () => {
      onSaved(await api.setWatchlistAutoRefresh(enabled));
      onMessage(enabled ? "The watchlist will refresh itself each trading evening." : "Automatic refresh is off.");
    }, "Could not change the automatic refresh");
  const apply = () =>
    run(async () => {
      if (!preview) return;
      onSaved(await api.applyWatchlistRefresh({ as_of: preview.as_of, reason, confirm: true }));
      setPreview(null);
      onMessage("Watchlist refreshed. Past candles for the new shares are being loaded.");
    }, "Could not refresh the watchlist");

  const nothing = preview !== null && !preview.added.length && !preview.removed.length;

  return (
    <div className="mt-4 rounded-md border border-slate-800 p-4" data-testid="watchlist-refresh">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="min-w-0">
          <p className="text-sm font-semibold text-white">NSE top 500 by traded value</p>
          <p className="mt-1 text-xs text-slate-400">
            Ranked to {status.as_of}. {liveAll ? "Every share is live, so new shares go to live strategies too. Shares you added yourself stay." : "New shares are for paper strategies only. Live shares and shares you added yourself stay."}
          </p>
          {status.short_history.length > 0 && (
            <p className="mt-1 text-xs text-amber-400">
              Not enough past volume yet, so a volume rule cannot judge them: {status.short_history.join(", ")}
            </p>
          )}
        </div>
        {isAdmin && (
          <button className="secondary-button" disabled={busy || unsaved} onClick={() => void look()}>
            <RefreshCw className={`h-4 w-4 ${busy ? "animate-spin" : ""}`} />
            {busy ? "Working…" : "Refresh the top 500 from NSE"}
          </button>
        )}
      </div>
      <label className="mt-3 flex items-center gap-2 text-xs text-slate-300">
        <input type="checkbox" checked={status.automatic} disabled={!isAdmin || busy || unsaved} onChange={(event) => void automatic(event.target.checked)} />
        Refresh by itself on trading days at 6:45 PM
      </label>
      {isAdmin && unsaved && <p className="mt-2 text-xs text-slate-500">Save or discard your changes first.</p>}

      {preview && (
        <Modal
          title={nothing ? "The list is already up to date" : "Refresh the watchlist?"}
          eyebrow={`NSE top 500, ranked to ${preview.as_of}`}
          busy={busy}
          testId="refresh-confirm"
          onClose={() => setPreview(null)}
          footer={
            <>
              <button className="secondary-button" disabled={busy} onClick={() => setPreview(null)}>
                {nothing ? "Close" : "Cancel"}
              </button>
              {!nothing && (
                <button className="primary-button" disabled={busy || !reason.trim()} onClick={() => void apply()}>
                  {busy ? "Saving…" : "Yes, refresh the watchlist"}
                </button>
              )}
            </>
          }
        >
          {!nothing && (
            <div className="space-y-4">
              <Names title={liveAll ? "Coming in, paper and live" : "Coming in, paper only"} shares={preview.added} tone="text-emerald-400" />
              <Names title="Going out" shares={preview.removed} tone="text-rose-400" />
              <p className="text-xs text-slate-400">{preview.count} shares after this. It applies from the next session the scanner starts.</p>
              <label className="field-label block">
                Why (kept in the audit log)
                <input className="field-input mt-1" maxLength={300} value={reason} onChange={(event) => setReason(event.target.value)} />
              </label>
            </div>
          )}
        </Modal>
      )}
    </div>
  );
}
