"use client";

import { AlertTriangle, CheckCircle2, RefreshCw, SearchCheck, ShieldX } from "lucide-react";
import { useCallback, useEffect, useState } from "react";

import { api, type UnresolvedSubmission } from "../../components/api";
import { Modal } from "../../components/modal";
import { formatIstTimestamp } from "../../lib/formatting";

export function UnresolvedSubmissionsPanel({
  isAdmin,
  onMessage,
  onResolved,
}: {
  isAdmin: boolean;
  onMessage: (message: string) => void;
  onResolved?: () => void;
}) {
  const [rows, setRows] = useState<UnresolvedSubmission[]>([]);
  const [loading, setLoading] = useState(true);
  const [failed, setFailed] = useState(false);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [clearing, setClearing] = useState<UnresolvedSubmission | null>(null);
  const [confirmation, setConfirmation] = useState("");
  const [reason, setReason] = useState("");

  const load = useCallback(async () => {
    setLoading(true);
    try {
      setRows(await api.unresolvedSubmissions());
      setFailed(false);
    } catch {
      setRows([]);
      setFailed(true);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  async function resolve(item: UnresolvedSubmission) {
    setBusyId(item.client_order_id);
    try {
      const updated = await api.resolveSubmission(item.client_order_id);
      onMessage(`Checked ${item.trading_symbol}: status is now ${updated.status}.`);
      await load();
      onResolved?.();
    } catch (error) {
      onMessage(error instanceof Error ? error.message : "Could not check broker order book.");
    } finally {
      setBusyId(null);
    }
  }

  async function submitClear() {
    if (!clearing) return;
    setBusyId(clearing.client_order_id);
    try {
      const updated = await api.clearSubmission(clearing.client_order_id, {
        confirmation: confirmation.trim().toUpperCase(),
        reason: reason.trim(),
      });
      onMessage(`Cleared ${clearing.trading_symbol} (${updated.status}).`);
      setClearing(null);
      setConfirmation("");
      setReason("");
      await load();
      onResolved?.();
    } catch (error) {
      onMessage(error instanceof Error ? error.message : "Manual clear refused.");
    } finally {
      setBusyId(null);
    }
  }

  const clearValid = confirmation.trim().toUpperCase() === "NOT_AT_BROKER" && reason.trim().length >= 10;

  return (
    <article className="panel mt-6 overflow-hidden" data-testid="unresolved-submissions-panel">
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-800 px-5 py-4">
        <div>
          <p className="eyebrow">Order recovery</p>
          <h3 className="font-semibold text-white">Unresolved broker submissions</h3>
        </div>
        <div className="flex items-center gap-2">
          <span className={`status-pill ${rows.length || failed ? "status-bad" : "status-good"}`}>
            {failed ? "Could not be read" : rows.length ? `${rows.length} blocking live orders` : "None blocking"}
          </span>
          <button className="secondary-button px-3 py-1.5 text-xs" onClick={() => void load()} disabled={loading}>
            <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
            Refresh
          </button>
        </div>
      </div>

      {failed ? (
        <div role="alert" className="flex items-center gap-3 px-5 py-4 text-sm text-rose-300">
          <AlertTriangle className="h-4 w-4 shrink-0" />
          <span>The list could not be loaded, so it is not known whether anything is blocking. Press Refresh.</span>
        </div>
      ) : rows.length === 0 ? (
        <div className="flex items-center gap-3 px-5 py-4 text-sm text-slate-400">
          <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-400" />
          <span>All live order submissions have settled or known broker outcomes.</span>
        </div>
      ) : (
        <div className="divide-y divide-slate-800">
          {rows.map((item) => (
            <div key={item.id} className="flex flex-wrap items-start justify-between gap-4 px-5 py-4">
              <div className="space-y-1 text-sm">
                <div className="flex flex-wrap items-center gap-2">
                  <AlertTriangle className="h-4 w-4 text-rose-400" />
                  <strong className="text-white">
                    {item.trading_symbol} · {item.transaction_type} {item.quantity}
                  </strong>
                  <span className="status-pill status-bad">{item.status}</span>
                  <span className="text-xs text-slate-400">Attempts: {item.resolution_attempts}</span>
                </div>
                <p className="font-mono text-xs text-slate-400">
                  Client ID: {item.client_order_id} · {formatIstTimestamp(item.created_at)}
                </p>
                {item.resolution_detail && <p className="text-xs text-rose-300">{item.resolution_detail}</p>}
              </div>
              {isAdmin && (
                <div className="flex flex-wrap gap-2">
                  <button
                    className="secondary-button px-3 py-1.5 text-xs"
                    disabled={busyId === item.client_order_id}
                    onClick={() => void resolve(item)}
                  >
                    <SearchCheck className="h-3.5 w-3.5" />
                    Check broker book
                  </button>
                  <button
                    className="danger-button px-3 py-1.5 text-xs"
                    disabled={busyId === item.client_order_id}
                    onClick={() => {
                      setClearing(item);
                      setConfirmation("");
                      setReason("");
                    }}
                  >
                    <ShieldX className="h-3.5 w-3.5" />
                    Manual clear…
                  </button>
                </div>
              )}
            </div>
          ))}
        </div>
      )}

      {clearing && (
        <Modal
          tone="danger"
          eyebrow="Irreversible live safety action"
          title={`Clear ${clearing.trading_symbol} as not at broker`}
          busy={busyId === clearing.client_order_id}
          onClose={() => setClearing(null)}
          footer={
            <>
              <button
                type="button"
                className="secondary-button"
                disabled={busyId === clearing.client_order_id}
                onClick={() => setClearing(null)}
              >
                Cancel
              </button>
              <button
                type="button"
                className="danger-button"
                disabled={!clearValid || busyId === clearing.client_order_id}
                onClick={() => void submitClear()}
              >
                {busyId === clearing.client_order_id ? "Clearing…" : "Confirm clear"}
              </button>
            </>
          }
        >
          <div className="space-y-4 text-sm text-slate-300">
            <p>
              Before clearing <strong className="font-mono text-white">{clearing.client_order_id}</strong>, verify in
              the broker app that no order or position exists for this attempt. Clearing automatically re-checks the
              broker order book first and will mark the order placed if found there.
            </p>
            <label className="field-label">
              Type <span className="font-mono text-rose-300">NOT_AT_BROKER</span> to confirm
              <input
                className="field-input mt-1 font-mono"
                placeholder="NOT_AT_BROKER"
                value={confirmation}
                onChange={(event) => setConfirmation(event.target.value)}
              />
            </label>
            <label className="field-label">
              Audit reason (at least 10 characters)
              <input
                className="field-input mt-1"
                placeholder="Verified in Upstox order book — no order present"
                value={reason}
                onChange={(event) => setReason(event.target.value)}
              />
            </label>
          </div>
        </Modal>
      )}
    </article>
  );
}
