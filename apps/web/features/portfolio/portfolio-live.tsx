"use client";

import { AlertTriangle, Check, X } from "lucide-react";
import { useCallback, useEffect, useState } from "react";

import { api, type PortfolioLive, type PortfolioLiveSettings } from "../../components/api";

/**
 * The portfolio desk with real money. One plan a day at most, shown line by
 * line; nothing is sent until an administrator presses Approve on exactly this
 * plan. Orders go from 9:30 AM, sells first; unfilled ones are cancelled at
 * 3:00 PM and the remainder is proposed again the next trading day.
 */
const money = (value: string | number | null | undefined) =>
  value === null || value === undefined || value === "" ? "—" : `₹${Number(value).toLocaleString("en-IN", { maximumFractionDigits: 0 })}`;

const STATUS_TEXT: Record<string, string> = {
  PROPOSED: "Waiting for your approval. Nothing has been sent.",
  APPROVED: "Approved. Orders go from 9:30 AM, sells first.",
  SENDING: "Sending and working at the broker.",
  CLOSING: "3:00 PM: cancelling what did not fill.",
  CLOSED: "Closed for the day.",
  REJECTED: "Not traded.",
  EXPIRED: "Not approved by 2:45 PM; a fresh plan comes on the next trading day.",
};

export function PortfolioLivePanel({ isAdmin, onMessage }: { isAdmin: boolean; onMessage: (m: string) => void }) {
  const [data, setData] = useState<PortfolioLive | null>(null);
  const [busy, setBusy] = useState(false);
  const [rejectReason, setRejectReason] = useState("");

  const load = useCallback(async () => {
    try {
      setData(await api.portfolioLive());
    } catch (error) {
      onMessage(error instanceof Error ? error.message : "Could not load the live desk");
    }
  }, [onMessage]);
  useEffect(() => {
    void load();
  }, [load]);

  async function act(run: () => Promise<unknown>, done: string) {
    setBusy(true);
    try {
      await run();
      onMessage(done);
      await load();
    } catch (error) {
      onMessage(error instanceof Error ? error.message : "That did not work");
    } finally {
      setBusy(false);
    }
  }

  if (!data) return <p className="text-sm text-slate-500">Loading the live desk…</p>;
  const plan = data.plan;
  const today = plan?.created_on === data.today;
  const sells = plan?.lines.filter((line) => line.side === "SELL") ?? [];
  const buys = plan?.lines.filter((line) => line.side === "BUY") ?? [];
  const buyValue = buys.reduce((sum, line) => sum + Number(line.limit_price) * line.quantity, 0);

  return (
    <div className="space-y-5" data-testid="portfolio-live">
      <div className="flex items-start gap-3 rounded-md border border-rose-500/40 bg-rose-950/20 p-3 text-sm text-rose-100">
        <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-rose-300" />
        <p>
          <b>Real money.</b> {data.disclaimer}{" "}
          {data.settings.enabled
            ? `Running ${data.settings.variant} on ${money(data.settings.capital)}.`
            : "Switched off: no plan is made and nothing is sent."}
        </p>
      </div>

      {plan ? (
        <div className="panel space-y-3 rounded-md p-4">
          <div className="flex flex-wrap items-center gap-2">
            <h3 className="text-base font-semibold">
              Plan for {plan.month} ({plan.variant})
            </h3>
            <span className="rounded border border-slate-600 px-2 py-0.5 text-xs">{plan.status}</span>
            <span className="text-xs text-slate-500">made {plan.created_on}{plan.signal_date ? `, ranked on the close of ${plan.signal_date}` : ""}</span>
          </div>
          <p className="text-sm text-slate-300">{plan.refused ?? STATUS_TEXT[plan.status] ?? ""}</p>
          {plan.value ? (
            <p className="text-xs text-slate-400">
              Desk worth {money(plan.value)} (peak {money(plan.peak_value)}, {(Number(plan.drawdown ?? 0) * 100).toFixed(1)}% below),
              cash {money(plan.cash)}. {sells.length} sells, {buys.length} buys for about {money(buyValue)}.
            </p>
          ) : null}
          {plan.warnings.map((warning) => (
            <p key={warning} className="text-xs text-amber-300">
              ⚠ {warning}
            </p>
          ))}
          {plan.lines.length ? (
            <div className="overflow-x-auto">
              <table className="w-full text-sm">
                <thead className="text-left text-xs text-slate-500">
                  <tr>
                    <th className="py-1">#</th>
                    <th>Side</th>
                    <th>Share</th>
                    <th className="text-right">Qty</th>
                    <th className="text-right">Last close</th>
                    <th className="text-right">Limit</th>
                    <th className="text-right">Filled</th>
                    <th>State</th>
                  </tr>
                </thead>
                <tbody>
                  {plan.lines.map((line) => (
                    <tr key={line.n} className="border-t border-white/5" title={line.detail || line.reason}>
                      <td className="py-1">{line.n}</td>
                      <td className={line.side === "BUY" ? "text-emerald-400" : "text-rose-400"}>{line.side}</td>
                      <td>{line.symbol}</td>
                      <td className="text-right">{line.quantity}</td>
                      <td className="text-right">{line.ref_price}</td>
                      <td className="text-right">{line.limit_price}</td>
                      <td className="text-right">
                        {line.filled}
                        {line.average_price ? ` @ ${Number(line.average_price).toFixed(2)}` : ""}
                      </td>
                      <td className="text-xs text-slate-400">{line.status}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : null}
          {isAdmin && plan.status === "PROPOSED" && today ? (
            <div className="flex flex-col gap-2 sm:flex-row sm:items-center">
              <button
                className="primary-button"
                disabled={busy}
                onClick={() => void act(() => api.approvePortfolioPlan(plan.id), "Plan approved: orders go from 9:30 AM.")}
              >
                <Check className="h-4 w-4" />
                Approve this plan
              </button>
              <input
                className="field-input flex-1"
                placeholder="Reason to skip this month (at least 10 characters)"
                value={rejectReason}
                onChange={(event) => setRejectReason(event.target.value)}
                aria-label="Reason to skip"
              />
              <button
                className="secondary-button"
                disabled={busy || rejectReason.trim().length < 10}
                onClick={() => void act(() => api.rejectPortfolioPlan(plan.id, rejectReason.trim()), "Month skipped.")}
              >
                <X className="h-4 w-4" />
                Skip the month
              </button>
            </div>
          ) : null}
        </div>
      ) : (
        <p className="text-sm text-slate-500">No plan yet. The first one is made at 9:00 AM on the first trading day of a month.</p>
      )}

      {data.book?.lots.length ? (
        <div className="panel rounded-md p-4">
          <h3 className="mb-2 text-base font-semibold">Desk holdings</h3>
          <p className="mb-2 text-xs text-slate-400">
            Paid in {money(data.book.contributed)}, cash {money(data.book.cash)}. Only these shares are ever sold by the desk.
          </p>
          <ul className="grid gap-1 text-sm sm:grid-cols-2 xl:grid-cols-4">
            {data.book.lots.map((lot) => (
              <li key={`${lot.token}-${lot.buy_date}`}>
                {lot.symbol} × {lot.quantity} <span className="text-xs text-slate-500">({lot.buy_date} @ {lot.price})</span>
              </li>
            ))}
          </ul>
        </div>
      ) : null}

      <LiveSettings value={data.settings} isAdmin={isAdmin} onSaved={() => void load()} onMessage={onMessage} />
    </div>
  );
}

function LiveSettings({
  value,
  isAdmin,
  onSaved,
  onMessage,
}: {
  value: PortfolioLiveSettings;
  isAdmin: boolean;
  onSaved: () => void;
  onMessage: (m: string) => void;
}) {
  const [draft, setDraft] = useState(value);
  const [reason, setReason] = useState("");
  const [saving, setSaving] = useState(false);
  useEffect(() => setDraft(value), [value]);

  async function save() {
    setSaving(true);
    try {
      await api.savePortfolioLiveSettings({ ...draft, reason });
      setReason("");
      onMessage("Live portfolio settings saved");
      onSaved();
    } catch (error) {
      onMessage(error instanceof Error ? error.message : "Could not save");
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="panel space-y-3 rounded-md p-4" data-testid="portfolio-live-settings">
      <h3 className="text-base font-semibold">Live settings</h3>
      <label className="flex items-center gap-2 text-sm">
        <input
          type="checkbox"
          checked={draft.enabled}
          disabled={!isAdmin}
          onChange={(event) => setDraft({ ...draft, enabled: event.target.checked })}
        />
        Make a plan each month (nothing is sent without Approve)
      </label>
      <div className="grid gap-3 sm:grid-cols-3">
        <label className="text-sm">
          Rule
          <select
            className="field-input mt-1"
            value={draft.variant}
            disabled={!isAdmin}
            onChange={(event) => setDraft({ ...draft, variant: event.target.value })}
          >
            <option value="V1_MOM20">V1 Momentum 20 (validated)</option>
            <option value="V2_MOMLV20">V2 Momentum + Low volatility 20</option>
          </select>
        </label>
        <label className="text-sm">
          Desk capital (₹)
          <input
            className="field-input mt-1"
            type="number"
            value={draft.capital}
            disabled={!isAdmin}
            onChange={(event) => setDraft({ ...draft, capital: Number(event.target.value) })}
          />
        </label>
        <label className="text-sm">
          Limit band (%)
          <input
            className="field-input mt-1"
            type="number"
            step="0.1"
            value={draft.limit_band_percent}
            disabled={!isAdmin}
            onChange={(event) => setDraft({ ...draft, limit_band_percent: Number(event.target.value) })}
          />
        </label>
      </div>
      <label className="block text-sm">
        Reason for the change
        <input className="field-input mt-1" value={reason} disabled={!isAdmin} onChange={(event) => setReason(event.target.value)} />
      </label>
      <button className="primary-button" disabled={!isAdmin || saving || reason.trim().length < 10} onClick={() => void save()}>
        Save
      </button>
    </div>
  );
}
