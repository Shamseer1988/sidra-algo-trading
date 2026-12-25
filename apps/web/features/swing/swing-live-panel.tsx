"use client";

import { CheckCircle2, RefreshCw, ShieldAlert, XCircle } from "lucide-react";
import { useCallback, useEffect, useState } from "react";

import { api, type SwingLiveSettings, type SwingLiveView } from "../../components/api";
import { ConfirmDialog } from "../../components/confirm-dialog";

/**
 * The swing desk with real money (plan of 7 Dec 2026).
 *
 * Off by default. The evening makes a plan from the live book and the limits
 * below; nothing is sent until the plan is approved here, before 9:25 AM on the
 * day it is for. Stops and exits are placed by the desk itself, every morning.
 */

const rupees = (value: string | number | null | undefined) => {
  if (value === null || value === undefined || value === "") return "—";
  const number = Number(value);
  return `${number < 0 ? "−" : ""}₹${Math.abs(number).toLocaleString("en-IN", { maximumFractionDigits: 0 })}`;
};

const FIELDS: { key: keyof SwingLiveSettings; label: string; unit: string; step: number }[] = [
  { key: "capital", label: "Live capital", unit: "₹", step: 1000 },
  { key: "risk_per_trade_percent", label: "Risk per trade", unit: "%", step: 0.05 },
  { key: "max_open_positions", label: "Maximum open positions", unit: "", step: 1 },
  { key: "max_per_sector", label: "Per sector", unit: "", step: 1 },
  { key: "heat_cap_percent", label: "Open-risk cap (heat)", unit: "%", step: 0.25 },
  { key: "max_position_percent", label: "Per-position cap", unit: "% of capital", step: 1 },
  { key: "alert_drawdown_percent", label: "Drawdown alert", unit: "% below peak", step: 1 },
  { key: "halt_drawdown_percent", label: "Drawdown stop (no buys)", unit: "% below peak", step: 1 },
  { key: "entry_band_percent", label: "Entry limit band", unit: "% above trigger", step: 0.1 },
  { key: "stop_band_percent", label: "Stop limit band", unit: "% below stop", step: 0.5 },
  { key: "exit_band_percent", label: "Exit limit band", unit: "% below price", step: 0.1 },
];

export function SwingLivePanel({ isAdmin, onMessage }: { isAdmin: boolean; onMessage: (message: string) => void }) {
  const [view, setView] = useState<SwingLiveView | null>(null);
  const [draft, setDraft] = useState<SwingLiveSettings | null>(null);
  const [busy, setBusy] = useState(false);
  const [approving, setApproving] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      const next = await api.swingLive();
      setView(next);
      setDraft(next.settings);
    } catch (error) {
      onMessage(error instanceof Error ? error.message : "Could not load the live swing desk");
    }
  }, [onMessage]);

  useEffect(() => {
    void load();
  }, [load]);

  async function act(run: () => Promise<SwingLiveView>, done: string) {
    setBusy(true);
    try {
      const next = await run();
      setView(next);
      setDraft(next.settings);
      onMessage(done);
    } catch (error) {
      onMessage(error instanceof Error ? error.message : "That did not work");
    } finally {
      setBusy(false);
    }
  }

  if (!view || !draft) return <p className="mt-6 text-sm text-slate-500">Loading the live swing desk…</p>;
  const { settings, book, plan } = view;
  const open = (book?.positions ?? []).filter((p) => p.remaining > 0);

  return (
    <section className="mt-6 space-y-5" data-testid="swing-live-panel">
      <div
        className={`flex flex-wrap items-center gap-3 rounded-md border p-3 text-sm ${
          settings.enabled ? "border-rose-500/40 bg-rose-950/20 text-rose-100" : "border-slate-700 bg-slate-900/40 text-slate-300"
        }`}
      >
        <ShieldAlert className="h-4 w-4 shrink-0" />
        <p className="flex-1" data-testid="swing-live-status">
          {settings.enabled ? (
            <>
              <b>Live: real money on Upstox.</b> Nothing is bought until you approve the plan below, before 9:25 AM. Stops
              are placed by the desk every morning.
            </>
          ) : (
            <>
              <b>Live desk is off.</b> No plan is made and no buy is sent. Anything still held is managed to its exit.
            </>
          )}
          <span className="mt-1 block text-xs opacity-90">
            Live strategies: {view.live_strategies.length ? view.live_strategies.join(", ") : "none (Strategies › Swing › Live)"}.
            {book?.halted ? ` Stopped: ${book.halted}` : ""}
            {view.desk_block ? ` ${view.desk_block}` : ""}
          </span>
        </p>
        <button onClick={() => void load()} className="secondary-button px-3 py-1.5 text-xs">
          <RefreshCw className="h-3.5 w-3.5" />
          Refresh
        </button>
      </div>

      <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
        <Box label="Capital" value={rupees(book?.capital ?? settings.capital)} />
        <Box label="Closed P&L" value={rupees(book?.realised ?? 0)} note="after charges" />
        <Box label="Holdings" value={`${open.length} / ${settings.max_open_positions}`} />
        <Box label="Peak equity" value={rupees(book?.peak_equity ?? settings.capital)} note={`stop buys at ${settings.halt_drawdown_percent}% below`} />
      </div>

      <div className="rounded-md border border-slate-800 p-4" data-testid="swing-live-plan">
        <h3 className="text-sm font-semibold text-slate-200">
          Plan {plan ? `for ${plan.for_session}` : ""} {plan ? <span className="ml-2 text-xs text-slate-400">{plan.status}</span> : null}
        </h3>
        {!plan ? (
          <p className="mt-2 text-sm text-slate-500">No plan yet. One is made each evening while the live desk is on.</p>
        ) : (
          <>
            {plan.warnings.map((w) => (
              <p key={w} className="mt-2 text-xs text-amber-300">⚠ {w}</p>
            ))}
            {(plan.exits_at_open ?? []).map((e) => (
              <p key={e.symbol} className="mt-1 text-xs text-slate-300">
                Sell at the open: {e.symbol} {e.quantity} ({e.reason})
              </p>
            ))}
            {plan.lines.length > 0 && (
              <table className="mt-3 w-full text-left text-xs">
                <thead className="text-slate-500">
                  <tr><th>Share</th><th>Buy-stop</th><th>Stop</th><th>2R</th><th>Qty</th><th>Risk</th><th>State</th></tr>
                </thead>
                <tbody>
                  {plan.lines.map((line) => (
                    <tr key={line.n} className="border-t border-slate-800" data-testid={`swing-live-line-${line.n}`}>
                      <td className="py-1">{line.symbol}</td><td>{line.trigger}</td><td>{line.initial_stop}</td><td>{line.target}</td>
                      <td>{line.quantity}</td><td>{rupees(line.risk)}</td>
                      <td title={line.detail}>{line.status}{line.filled ? ` · ${line.filled} filled` : ""}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
            {isAdmin && plan.status === "PROPOSED" && plan.lines.length > 0 && (
              <div className="mt-3 flex gap-2">
                <button
                  disabled={busy || !settings.enabled}
                  className="danger-button px-3 py-1.5 text-xs"
                  data-testid="swing-live-approve"
                  onClick={() => setApproving(plan.id)}
                >
                  <CheckCircle2 className="h-3.5 w-3.5" />
                  Approve (real money)
                </button>
                <button
                  disabled={busy}
                  className="secondary-button px-3 py-1.5 text-xs"
                  data-testid="swing-live-reject"
                  onClick={() => void act(() => api.rejectSwingPlan(plan.id, null), "Plan rejected; nothing will be sent.")}
                >
                  <XCircle className="h-3.5 w-3.5" />
                  Reject
                </button>
              </div>
            )}
          </>
        )}
      </div>

      <div className="rounded-md border border-slate-800 p-4">
        <h3 className="text-sm font-semibold text-slate-200">Holdings</h3>
        {open.length === 0 ? (
          <p className="mt-2 text-sm text-slate-500">Nothing held.</p>
        ) : (
          <table className="mt-3 w-full text-left text-xs" data-testid="swing-live-holdings">
            <thead className="text-slate-500">
              <tr><th>Share</th><th>Qty</th><th>Entry</th><th>Stop</th><th>2R</th><th>Days</th><th>Stop at broker today</th><th>Next</th></tr>
            </thead>
            <tbody>
              {open.map((p) => (
                <tr key={p.id} className="border-t border-slate-800">
                  <td className="py-1">{p.symbol}</td><td>{p.remaining}</td><td>{p.entry_price}</td><td>{p.stop}</td>
                  <td>{p.partial_done ? "half taken" : p.target}</td><td>{p.holding_days} / {p.max_holding_days}</td>
                  <td>{p.protected_on === view.today ? "yes" : "no"}</td><td>{p.exit_next_open ? `sell (${p.exit_next_open})` : "hold"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
        {(book?.closed ?? []).length > 0 && (
          <p className="mt-3 text-xs text-slate-400">
            Last closed: {(book?.closed ?? []).slice(-5).reverse().map((p) => `${p.symbol} ${p.exit_reason} ${rupees(p.net_pnl)}`).join(" · ")}
          </p>
        )}
      </div>

      <div className="rounded-md border border-slate-800 p-4" data-testid="swing-live-settings">
        <h3 className="text-sm font-semibold text-slate-200">Live desk settings</h3>
        <label className="mt-3 flex items-center gap-2 text-sm">
          <input
            type="checkbox"
            disabled={!isAdmin}
            checked={draft.enabled}
            onChange={(e) => setDraft({ ...draft, enabled: e.target.checked })}
            data-testid="swing-live-enabled"
          />
          Live swing desk on (approval is always manual)
        </label>
        <div className="mt-3 grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
          {FIELDS.map((field) => (
            <label key={field.key} className="text-xs text-slate-400">
              {field.label} {field.unit && <span className="text-slate-500">({field.unit})</span>}
              <input
                type="number"
                step={field.step}
                disabled={!isAdmin}
                value={Number(draft[field.key])}
                onChange={(e) => setDraft({ ...draft, [field.key]: Number(e.target.value) })}
                className="mt-1 w-full rounded border border-slate-700 bg-slate-950 px-2 py-1 text-sm text-slate-100"
              />
            </label>
          ))}
        </div>
        {isAdmin && (
          <button
            disabled={busy}
            className="primary-button mt-3 px-3 py-1.5 text-xs"
            data-testid="swing-live-save"
            onClick={() => void act(() => api.saveSwingLiveSettings(draft), "Live swing settings saved.")}
          >
            Save
          </button>
        )}
      </div>
      {approving && (
        <ConfirmDialog
          title="Approve the swing plan?"
          action="Approve (real money)"
          busy={busy}
          onClose={() => setApproving(null)}
          onConfirm={() => void act(() => api.approveSwingPlan(approving), "Plan approved: the lines will be sent from 9:15 AM.")}
        >
          The lines in this plan are sent to your broker as real orders from 9:15 AM.
        </ConfirmDialog>
      )}
    </section>
  );
}

function Box({ label, value, note }: { label: string; value: string; note?: string }) {
  return (
    <div className="rounded-md border border-slate-800 p-3">
      <p className="text-xs text-slate-500">{label}</p>
      <p className="mt-1 text-lg font-semibold text-slate-100">{value}</p>
      {note && <p className="text-xs text-slate-500">{note}</p>}
    </div>
  );
}
