"use client";

import { AlertTriangle, Check, ClipboardCopy, Download, LogIn, Upload, X } from "lucide-react";
import { useCallback, useEffect, useState } from "react";

import { api, type PortfolioLive, type PortfolioLivePlan, type PortfolioLiveSettings } from "../../components/api";

/**
 * The portfolio desk with real money.
 *
 * Manual mode (the monthly SIP desk, from 5 Dec 2026): the app makes the plan at
 * 9:00 AM, you place the orders yourself on Kite, the app reads the fills from
 * Zerodha (or a tradebook CSV you upload) and books them only when you press
 * Confirm. Nothing is ever sent.
 *
 * Approve & send: nothing is sent until an administrator presses Approve on
 * exactly this plan. Orders go from 9:30 AM, sells first; unfilled ones are
 * cancelled at 3:00 PM and the remainder is proposed again the next trading day.
 */
const money = (value: string | number | null | undefined) =>
  value === null || value === undefined || value === "" ? "—" : `₹${Number(value).toLocaleString("en-IN", { maximumFractionDigits: 0 })}`;

const STATUS_TEXT: Record<string, string> = {
  PROPOSED: "Waiting for your approval. Nothing has been sent.",
  APPROVED: "Approved. Orders go from 9:30 AM, sells first.",
  SENDING: "Sending and working at the broker.",
  CLOSING: "3:00 PM: cancelling what did not fill.",
  CLOSED: "Closed.",
  REJECTED: "Not traded.",
  EXPIRED: "Not approved by 2:45 PM; a fresh plan comes on the next trading day.",
  OPEN: "Place these on Kite yourself: sells first, CNC LIMIT. The app sends nothing. Fills are read at 3:35 PM, or press Read fills.",
};

const istTime = (iso: string) => new Date(iso).toLocaleString("en-IN", { timeZone: "Asia/Kolkata", dateStyle: "medium", timeStyle: "short" });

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
  const manual = data.settings.mode === "MANUAL";
  const today = plan?.created_on === data.today;
  const sells = plan?.lines.filter((line) => line.side === "SELL") ?? [];
  const buys = plan?.lines.filter((line) => line.side === "BUY") ?? [];
  const buyValue = buys.reduce((sum, line) => sum + Number(line.limit_price) * line.quantity, 0);
  const planOpen = plan?.status === "OPEN";
  const canPlan = isAdmin && manual && data.settings.enabled && !(plan && ["OPEN", "APPROVED", "SENDING", "CLOSING"].includes(plan.status));

  return (
    <div className="space-y-5" data-testid="portfolio-live">
      <div className="flex items-start gap-3 rounded-md border border-rose-500/40 bg-rose-950/20 p-3 text-sm text-rose-100">
        <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-rose-300" />
        <p>
          <b>Real money.</b> {data.disclaimer}{" "}
          {data.settings.enabled
            ? `Running ${data.settings.variant}${manual ? `, ${money(data.settings.monthly_sip)} a month` : ` on ${money(data.settings.capital)}`}.`
            : "Switched off: no plan is made."}
        </p>
      </div>

      {manual ? (
        <div className="panel flex flex-col gap-3 rounded-md p-4 sm:flex-row sm:items-center" data-testid="zerodha-login">
          <p className="flex-1 text-sm">
            <b>Zerodha</b>{" "}
            {data.zerodha.token_valid_until ? (
              <span className="text-emerald-300">logged in until {istTime(data.zerodha.token_valid_until)}</span>
            ) : (
              <span className="text-amber-300">not logged in today. Log in before 9:00 AM on a plan day.</span>
            )}
          </p>
          {isAdmin ? (
            <button
              className="secondary-button"
              disabled={busy}
              onClick={() =>
                void act(async () => {
                  const { authorization_url } = await api.startZerodhaLogin();
                  window.location.assign(authorization_url);
                }, "Opening the Zerodha login…")
              }
            >
              <LogIn className="h-4 w-4" />
              Log in to Zerodha
            </button>
          ) : null}
        </div>
      ) : null}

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
                    {manual ? <th className="text-right">Booked</th> : <th>State</th>}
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
                      {manual ? (
                        <td className="text-right text-xs text-slate-400">
                          {line.applied ?? 0}
                          {line.fill_source ? ` (${line.fill_source})` : ""}
                        </td>
                      ) : (
                        <td className="text-xs text-slate-400">{line.status}</td>
                      )}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : null}
          {manual && data.order_text ? <OrderList text={data.order_text} onMessage={onMessage} /> : null}
          {!manual && isAdmin && plan.status === "PROPOSED" && today ? (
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

      {canPlan ? (
        <div className="panel flex flex-col gap-2 rounded-md p-4 text-sm sm:flex-row sm:items-center">
          <p className="flex-1 text-slate-300">
            The plan is made at 9:00 AM by itself and retried every 15 minutes after a refusal. Make it now instead, or, if the Zerodha API is not
            working, without checking your holdings on Zerodha.
          </p>
          <button className="secondary-button" disabled={busy} onClick={() => void act(() => api.manualReplan(false), "Plan made.")}>
            Make plan now
          </button>
          <button className="secondary-button" disabled={busy} onClick={() => void act(() => api.manualReplan(true), "Plan made without the Zerodha check.")}>
            Make plan without Zerodha
          </button>
        </div>
      ) : null}

      {manual && plan && planOpen && isAdmin ? <FillsPanel plan={plan} today={data.today} busy={busy} act={act} /> : null}

      {data.book ? <BookPanel data={data} isAdmin={isAdmin} busy={busy} act={act} /> : null}

      <LiveSettings value={data.settings} isAdmin={isAdmin} onSaved={() => void load()} onMessage={onMessage} />
    </div>
  );
}

function OrderList({ text, onMessage }: { text: string; onMessage: (m: string) => void }) {
  return (
    <details className="rounded-md border border-slate-800 p-3 text-sm">
      <summary className="cursor-pointer font-semibold">Order list for Kite</summary>
      <pre className="mt-2 overflow-x-auto whitespace-pre text-xs text-slate-300">{text}</pre>
      <button
        className="secondary-button mt-2"
        onClick={() =>
          void navigator.clipboard.writeText(text).then(
            () => onMessage("Order list copied."),
            () => onMessage("Could not copy; select the text instead."),
          )
        }
      >
        <ClipboardCopy className="h-4 w-4" />
        Copy order list
      </button>
    </details>
  );
}

type Act = (run: () => Promise<unknown>, done: string) => Promise<void>;
type Edit = { filled: string; price: string };

function FillsPanel({ plan, today, busy, act }: { plan: PortfolioLivePlan; today: string; busy: boolean; act: Act }) {
  const reading = plan.reading ?? null;
  const initial = useCallback(() => {
    const read = new Map((reading?.lines ?? []).map((row) => [row.n, row]));
    return Object.fromEntries(
      plan.lines.map((line) => {
        const row = read.get(line.n);
        const filled = row ? row.filled : line.filled;
        const price = row ? row.average_price : line.average_price;
        return [line.n, { filled: String(filled ?? 0), price: price ?? "" }];
      }),
    ) as Record<number, Edit>;
  }, [plan, reading]);
  const [edits, setEdits] = useState<Record<number, Edit>>(initial);
  const [reason, setReason] = useState("");
  const [finish, setFinish] = useState(false);
  useEffect(() => setEdits(initial()), [initial]);

  async function upload(file: File | undefined) {
    if (!file) return;
    const text = await file.text();
    await act(() => api.manualUploadFills(plan.id, file.name, text), "Tradebook read. Check the figures and press Confirm.");
  }

  const confirmLines = plan.lines.map((line) => ({
    n: line.n,
    filled: Number(edits[line.n]?.filled || 0),
    average_price: edits[line.n]?.price ? edits[line.n].price : null,
  }));

  return (
    <div className="panel space-y-3 rounded-md p-4" data-testid="manual-fills">
      <h3 className="text-base font-semibold">Fills: read, check, confirm</h3>
      <p className="text-xs text-slate-400">
        Nothing is booked until you press Confirm. Zerodha&apos;s API gives only today&apos;s trades; for an earlier day, upload that day&apos;s
        tradebook CSV (Console › Reports › Tradebook, or Kite › Orders › Download).
      </p>
      <div className="flex flex-col gap-2 sm:flex-row sm:items-center">
        <button
          className="secondary-button"
          disabled={busy || plan.created_on !== today}
          onClick={() => void act(() => api.manualReadFills(plan.id), "Fills read from Zerodha. Check and press Confirm.")}
        >
          <Download className="h-4 w-4" />
          Read fills from Zerodha
        </button>
        <label className="secondary-button cursor-pointer">
          <Upload className="h-4 w-4" />
          Upload tradebook CSV
          <input
            type="file"
            accept=".csv,text/csv"
            className="sr-only"
            disabled={busy}
            onChange={(event) => {
              void upload(event.target.files?.[0]);
              event.target.value = "";
            }}
          />
        </label>
      </div>
      {reading ? (
        <div className="space-y-1 text-xs text-slate-400">
          <p>
            Last reading: {reading.source}
            {reading.filename ? ` (${reading.filename})` : ""} at {istTime(reading.read_at)}.
          </p>
          {reading.warnings.map((w) => (
            <p key={w} className="text-amber-300">
              ⚠ {w}
            </p>
          ))}
          {reading.outside.length ? (
            <p className="text-amber-300">
              Outside the desk, not booked:{" "}
              {reading.outside.map((row) => `${row.side} ${row.symbol} ${row.quantity}${row.average_price ? ` @ ${row.average_price}` : ""} (${row.note})`).join("; ")}
            </p>
          ) : null}
        </div>
      ) : null}
      <div className="overflow-x-auto">
        <table className="w-full text-sm">
          <thead className="text-left text-xs text-slate-500">
            <tr>
              <th className="py-1">#</th>
              <th>Share</th>
              <th className="text-right">Plan</th>
              <th className="text-right">Filled</th>
              <th className="text-right">Avg price ₹</th>
              <th className="text-right">Booked</th>
            </tr>
          </thead>
          <tbody>
            {plan.lines.map((line) => {
              const edit = edits[line.n] ?? { filled: "0", price: "" };
              const short = Number(edit.filled) < line.quantity;
              return (
                <tr key={line.n} className="border-t border-white/5">
                  <td className="py-1">{line.n}</td>
                  <td className={line.side === "BUY" ? "text-emerald-400" : "text-rose-400"}>
                    {line.side} {line.symbol}
                  </td>
                  <td className="text-right">{line.quantity}</td>
                  <td className="text-right">
                    <input
                      aria-label={`Filled, line ${line.n}`}
                      className={`field-input w-20 text-right ${short ? "border-amber-500/60" : ""}`}
                      type="number"
                      min={line.applied ?? 0}
                      value={edit.filled}
                      onChange={(event) => setEdits({ ...edits, [line.n]: { ...edit, filled: event.target.value } })}
                    />
                  </td>
                  <td className="text-right">
                    <input
                      aria-label={`Average price, line ${line.n}`}
                      className="field-input w-28 text-right"
                      inputMode="decimal"
                      value={edit.price}
                      onChange={(event) => setEdits({ ...edits, [line.n]: { ...edit, price: event.target.value } })}
                    />
                  </td>
                  <td className="text-right text-xs text-slate-400">{line.applied ?? 0}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      <button className="primary-button" disabled={busy} onClick={() => void act(() => api.manualConfirmFills(plan.id, confirmLines), "Fills booked.")}>
        <Check className="h-4 w-4" />
        Confirm fills
      </button>
      <div className="flex flex-col gap-2 border-t border-slate-800 pt-3 sm:flex-row sm:items-center">
        <input
          className="field-input flex-1"
          placeholder="Why the day is closed (e.g. all filled, GHI did not fill)"
          value={reason}
          onChange={(event) => setReason(event.target.value)}
          aria-label="Reason to close"
        />
        <label className="flex items-center gap-2 text-xs text-slate-300">
          <input type="checkbox" checked={finish} onChange={(event) => setFinish(event.target.checked)} />
          Finish the month (do not plan the unfilled rest)
        </label>
        <button
          className="secondary-button"
          disabled={busy || reason.trim().length < 3}
          onClick={() => void act(() => api.manualClosePlan(plan.id, finish, reason.trim()), "Plan closed.")}
        >
          Close the day
        </button>
      </div>
    </div>
  );
}

function BookPanel({ data, isAdmin, busy, act }: { data: PortfolioLive; isAdmin: boolean; busy: boolean; act: Act }) {
  const book = data.book!;
  const [day, setDay] = useState(data.today);
  const [amount, setAmount] = useState("");
  const [note, setNote] = useState("");
  const paidIn = Number(book.contributed) + Number(book.sip_total ?? 0);
  return (
    <div className="panel space-y-3 rounded-md p-4" data-testid="portfolio-book">
      <h3 className="text-base font-semibold">Desk book</h3>
      <p className="text-xs text-slate-400">
        Paid in {money(paidIn)} (start {money(book.contributed)} + SIPs {money(book.sip_total ?? 0)}), cash {money(book.cash)}. Only these shares are ever
        sold by the desk.
      </p>
      {book.lots.length ? (
        <ul className="grid gap-1 text-sm sm:grid-cols-2 xl:grid-cols-4">
          {book.lots.map((lot) => (
            <li key={`${lot.token}-${lot.buy_date}-${lot.price}`}>
              {lot.symbol} × {lot.quantity} <span className="text-xs text-slate-500">({lot.buy_date} @ {lot.price})</span>
            </li>
          ))}
        </ul>
      ) : (
        <p className="text-xs text-slate-500">No shares yet.</p>
      )}
      {data.settings.tax_regime === "NRI_TDS" ? (
        <div className="space-y-2 border-t border-slate-800 pt-3 text-xs text-slate-300">
          <p>
            TDS: {money(data.tax.tds_actual)} from Zerodha&apos;s statements, {money(data.tax.tds_estimated)} still estimated
            (STCG 23.92%, LTCG 14.95%, no exemption). Refunds received {money(data.tax.refunds)}.
          </p>
          {isAdmin ? (
            <div className="flex flex-col gap-2 sm:flex-row sm:items-center">
              <input className="field-input sm:w-40" type="date" value={day} onChange={(event) => setDay(event.target.value)} aria-label="Date" />
              <input className="field-input sm:w-32" inputMode="decimal" placeholder="₹" value={amount} onChange={(event) => setAmount(event.target.value)} aria-label="Amount" />
              <input className="field-input flex-1" placeholder="Note (refunds)" value={note} onChange={(event) => setNote(event.target.value)} aria-label="Note" />
              <button
                className="secondary-button"
                disabled={busy || amount === ""}
                onClick={() => void act(() => api.manualActualTds(day, Number(amount)), "Actual TDS recorded.")}
              >
                Record actual TDS
              </button>
              <button
                className="secondary-button"
                disabled={busy || !(Number(amount) > 0)}
                onClick={() => void act(() => api.manualRefund(day, Number(amount), note), "Refund recorded.")}
              >
                Record refund
              </button>
            </div>
          ) : null}
        </div>
      ) : null}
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

  const manual = draft.mode === "MANUAL";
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
        Make a plan each month {manual ? "(you place the orders; nothing is sent)" : "(nothing is sent without Approve)"}
      </label>
      <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
        <label className="text-sm">
          Mode
          <select
            className="field-input mt-1"
            value={draft.mode}
            disabled={!isAdmin}
            onChange={(event) => {
              const mode = event.target.value as PortfolioLiveSettings["mode"];
              setDraft({ ...draft, mode, broker: mode === "MANUAL" ? draft.broker : "ROUTED" });
            }}
          >
            <option value="MANUAL">Manual: I place the orders</option>
            <option value="APPROVE_AND_SEND">Approve &amp; send</option>
          </select>
        </label>
        <label className="text-sm">
          Broker
          <select
            className="field-input mt-1"
            value={draft.broker}
            disabled={!isAdmin}
            onChange={(event) => setDraft({ ...draft, broker: event.target.value as PortfolioLiveSettings["broker"] })}
          >
            <option value="ZERODHA" disabled={!manual}>
              Zerodha (read-only)
            </option>
            <option value="ROUTED">Portfolio desk broker setting</option>
          </select>
        </label>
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
          Tax
          <select
            className="field-input mt-1"
            value={draft.tax_regime}
            disabled={!isAdmin}
            onChange={(event) => setDraft({ ...draft, tax_regime: event.target.value as PortfolioLiveSettings["tax_regime"] })}
          >
            <option value="NRI_TDS">NRI: TDS at source</option>
            <option value="RESIDENT">Resident</option>
          </select>
        </label>
        <label className="text-sm">
          Starting capital (₹)
          <input
            className="field-input mt-1"
            type="number"
            value={draft.capital}
            disabled={!isAdmin}
            onChange={(event) => setDraft({ ...draft, capital: Number(event.target.value) })}
          />
        </label>
        <label className="text-sm">
          Monthly SIP (₹), from the second month
          <input
            className="field-input mt-1"
            type="number"
            value={draft.monthly_sip}
            disabled={!isAdmin}
            onChange={(event) => setDraft({ ...draft, monthly_sip: Number(event.target.value) })}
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
