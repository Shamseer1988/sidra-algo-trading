"use client";

import { AlertTriangle, Check, ClipboardCopy, Download, LogIn, Upload, X } from "lucide-react";
import { useCallback, useEffect, useState } from "react";

import { ConfirmDialog } from "../../components/confirm-dialog";
import { ExecutionStepper } from "./portfolio-pro";
import { SaveHint } from "./save-hint";
import { api, planDayText, type NseCalendar, type PortfolioLive, type PortfolioLivePlan, type PortfolioLiveSettings, type PortfolioVariantInfo } from "../../components/api";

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

/** The real-money desk. `part` is the month's work, or the settings behind it. */
export function PortfolioLivePanel({ isAdmin, onMessage, part = "plan", onOpenSettings }: { isAdmin: boolean; onMessage: (m: string) => void; part?: "plan" | "settings"; onOpenSettings?: () => void }) {
  const [data, setData] = useState<PortfolioLive | null>(null);
  const [busy, setBusy] = useState(false);
  const [rejectReason, setRejectReason] = useState("");
  const [approving, setApproving] = useState<string | null>(null);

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
  const rehearsing = Boolean(data.book?.rehearsal);
  const canPlan = isAdmin && manual && !rehearsing && data.settings.enabled && !(plan && ["OPEN", "APPROVED", "SENDING", "CLOSING"].includes(plan.status));

  if (part === "settings") {
    return (
      <>
        <LiveSettings value={data.settings} variants={data.variants ?? []} isAdmin={isAdmin} onSaved={() => void load()} onMessage={onMessage} />
        <NseCalendarPanel isAdmin={isAdmin} onMessage={onMessage} />
      </>
    );
  }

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
        {onOpenSettings && <button className="secondary-button ml-auto shrink-0 px-3 py-1.5 text-xs" onClick={onOpenSettings}>Settings</button>}
      </div>

      <p className="panel rounded-md p-4 text-sm" data-testid="next-plan-day">
        <b>Next plan:</b>{" "}
        {data.next_plan_day ? (
          <span>
            {planDate(data.next_plan_day)}, 9:00 AM{data.settings.enabled ? "" : ", if the desk is switched on today"}
            {planOpen ? " (only if today's plan is closed with something unfilled, otherwise next month)" : ""}
          </span>
        ) : (
          <span className="text-amber-300">none can be made yet.</span>
        )}
        {data.calendar_missing_year ? (
          <span className="mt-1 block text-amber-300">
            The NSE calendar for {data.calendar_missing_year} is not confirmed. No plan is made in {data.calendar_missing_year} until it is entered in Settings.
          </span>
        ) : null}
      </p>

      {data.settings.enabled ? <ExecutionStepper plan={plan} manual={manual} /> : null}

      {manual ? (
        <div className="panel flex flex-col gap-3 rounded-md p-4 sm:flex-row sm:items-center" data-testid="zerodha-login">
          <p className="flex-1 text-sm">
            <b>Zerodha</b>{" "}
            {data.zerodha.token_valid_until ? (
              <span className="text-emerald-300">logged in until {istTime(data.zerodha.token_valid_until)}</span>
            ) : (
              <span className="text-amber-300">not logged in. On a plan day log in between 6:00 and 9:00 AM; a login ends at 6:00 AM.</span>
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
              {plan.rehearsal ? "Rehearsal, " : ""}Plan for {plan.month} ({plan.variant})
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
                onClick={() => setApproving(plan.id)}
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
        <p className="text-sm text-slate-500">No plan yet. The next one is made at 9:00 AM on {planDayText(data.settings.plan_from_day)}.</p>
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

      {approving ? (
        <ConfirmDialog
          title="Approve this month's plan?"
          action="Approve this plan"
          busy={busy}
          onClose={() => setApproving(null)}
          onConfirm={() => void act(() => api.approvePortfolioPlan(approving), "Plan approved: orders go from 9:30 AM.")}
        >
          The orders in this plan are sent to your broker with real money from 9:30 AM.
        </ConfirmDialog>
      ) : null}

      {manual && isAdmin && (data.can_rehearse ?? (!data.book || rehearsing)) ? <RehearsalPanel data={data} busy={busy} act={act} /> : null}

      {data.book ? <BookPanel data={data} isAdmin={isAdmin} busy={busy} act={act} /> : null}

    </div>
  );
}

const planDate = (iso: string) =>
  new Date(`${iso}T00:00:00Z`).toLocaleDateString("en-IN", { timeZone: "UTC", weekday: "short", day: "numeric", month: "short", year: "numeric" });

/** One real share through the whole manual day, on a book that is cleared before the real desk starts. */
function RehearsalPanel({ data, busy, act }: { data: PortfolioLive; busy: boolean; act: Act }) {
  const [reason, setReason] = useState("");
  const [discard, setDiscard] = useState(false);
  const started = Boolean(data.book?.rehearsal);
  const holds = data.book?.lots ?? [];
  const open = data.plan?.status === "OPEN";
  return (
    <div className="panel space-y-3 rounded-md p-4 text-sm" data-testid="rehearsal">
      <h3 className="text-base font-semibold">Rehearsal: one share</h3>
      <p className="text-slate-300">
        Try the whole day with one real share before the first month. Log in to Zerodha, make the rehearsal plan, buy the share on Kite, read the
        fills, confirm and close. On a later trading day make it again: that plan sells the share. Then clear the rehearsal. The app sends no order.
      </p>
      <button className="secondary-button" disabled={busy || open} onClick={() => void act(() => api.manualRehearse(), "Rehearsal plan made.")}>
        {holds.length ? "Make the plan to sell the share" : "Make a one-share plan"}
      </button>
      {started && !open ? (
        <div className="flex flex-col gap-2 border-t border-slate-800 pt-3 sm:flex-row sm:items-center">
          <input
            className="field-input flex-1"
            placeholder="Reason (at least 10 characters)"
            value={reason}
            onChange={(event) => setReason(event.target.value)}
            aria-label="Reason to clear the rehearsal"
          />
          {holds.length ? (
            <label className="flex items-center gap-2 text-xs">
              <input type="checkbox" checked={discard} onChange={(event) => setDiscard(event.target.checked)} />
              I will handle {holds.map((lot) => `${lot.symbol} × ${lot.quantity}`).join(", ")} on Kite myself
            </label>
          ) : null}
          <button
            className="secondary-button"
            disabled={busy || reason.trim().length < 10 || (holds.length > 0 && !discard)}
            onClick={() => void act(() => api.manualClearRehearsal(reason.trim(), discard), "Rehearsal cleared.")}
          >
            Clear the rehearsal
          </button>
        </div>
      ) : null}
    </div>
  );
}

/** The year in India, which on New Year's Eve is not always the browser's. */
const istYear = () => Number(new Intl.DateTimeFormat("en-US", { timeZone: "Asia/Kolkata", year: "numeric" }).format(new Date()));

export function NseCalendarPanel({ isAdmin, onMessage }: { isAdmin: boolean; onMessage: (m: string) => void }) {
  const [cal, setCal] = useState<NseCalendar | null>(null);
  const next = String(istYear() + 1);
  const [year, setYear] = useState(next);
  const [text, setText] = useState("");
  const [reason, setReason] = useState("");
  const [saving, setSaving] = useState(false);
  const load = useCallback(async () => {
    try {
      const value = await api.nseCalendar();
      setCal(value);
      setText(value.overrides.holidays.map((h) => `${h.date}, ${h.label}`).join("\n"));
    } catch (error) {
      onMessage(error instanceof Error ? error.message : "Could not load the NSE calendar");
    }
  }, [onMessage]);
  useEffect(() => {
    void load();
  }, [load]);
  if (!cal) return null;
  const parsed = text
    .split("\n")
    .map((row) => row.trim())
    .filter(Boolean)
    .map((row) => {
      const [day, ...rest] = row.split(",");
      return { day: day.trim(), label: rest.join(",").trim() || "NSE trading holiday" };
    });
  const valid = parsed.every((h) => /^\d{4}-\d{2}-\d{2}$/.test(h.day));

  const hasYearHoliday = !(Number(year) > 2026) || parsed.some((h) => h.day.startsWith(`${year}-`));

  async function save() {
    if (!cal) return;
    setSaving(true);
    try {
      const years = Array.from(new Set([...cal.overrides.confirmed_years, Number(year)]));
      await api.saveNseCalendar({ confirmed_years: years, holidays: parsed, reason });
      setReason("");
      onMessage(`NSE calendar ${year} confirmed.`);
      await load();
    } catch (error) {
      onMessage(error instanceof Error ? error.message : "Could not save the calendar");
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="panel space-y-3 rounded-md p-4" data-testid="nse-calendar">
      <h3 className="text-base font-semibold">NSE trading calendar</h3>
      <p className="text-sm">
        {next}:{" "}
        {cal.usable[next] ? (
          <span className="text-emerald-400">confirmed, plans will be made.</span>
        ) : (
          <span className="text-amber-300">
            not confirmed. No plan is made in {next} until NSE&apos;s official holiday circular is entered here.
          </span>
        )}
      </p>
      {isAdmin ? (
        <>
          <label className="block text-sm">
            Holidays from the official NSE circular, one per line: <code>YYYY-MM-DD, Name</code>
            <textarea className="field-input mt-1 h-32 font-mono text-xs" value={text} onChange={(event) => setText(event.target.value)} />
          </label>
          <div className="flex flex-col gap-2 sm:flex-row sm:items-center">
            <input className="field-input sm:w-28" type="number" value={year} onChange={(event) => setYear(event.target.value)} aria-label="Year to confirm" />
            <input
              className="field-input flex-1"
              placeholder="Reason (at least 10 characters, e.g. NSE circular ref.)"
              value={reason}
              onChange={(event) => setReason(event.target.value)}
              aria-label="Reason"
            />
            <button className="primary-button" disabled={saving || !valid || !hasYearHoliday || reason.trim().length < 10} onClick={() => void save()}>
              Confirm year
            </button>
          </div>
          {!valid ? <p className="text-xs text-rose-300">Every line must start with a date as YYYY-MM-DD.</p> : null}
          {valid && !hasYearHoliday ? (
            <p className="text-xs text-amber-300">Add at least one official NSE holiday date for {year} before confirming.</p>
          ) : null}
        </>
      ) : null}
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
      <h3 className="text-base font-semibold">{book.rehearsal ? "Rehearsal book" : "Desk book"}</h3>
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
      {isAdmin ? <CashAdjust today={data.today} busy={busy} act={act} /> : null}
    </div>
  );
}

function CashAdjust({ today, busy, act }: { today: string; busy: boolean; act: Act }) {
  const [day, setDay] = useState(today);
  const [amount, setAmount] = useState("");
  const [note, setNote] = useState("");
  const [kind, setKind] = useState<"TRANSFER" | "CORRECTION">("TRANSFER");
  return (
    <details className="border-t border-slate-800 pt-3 text-xs text-slate-300">
      <summary className="cursor-pointer">Cash adjustment (money moved in or out, or a correction to match broker cash)</summary>
      <div className="mt-2 flex flex-col gap-2 sm:flex-row sm:items-center">
        <select className="field-input sm:w-64" value={kind} onChange={(event) => setKind(event.target.value as typeof kind)} aria-label="Cash kind">
          <option value="TRANSFER">Deposit (+) / withdrawal (−)</option>
          <option value="CORRECTION">Correction: charges, dividend (+/−)</option>
        </select>
        <input className="field-input sm:w-40" type="date" value={day} onChange={(event) => setDay(event.target.value)} aria-label="Cash date" />
        <input className="field-input sm:w-32" inputMode="decimal" placeholder="₹ (+/−)" value={amount} onChange={(event) => setAmount(event.target.value)} aria-label="Cash amount" />
        <input className="field-input flex-1" placeholder="Note (at least 10 characters)" value={note} onChange={(event) => setNote(event.target.value)} aria-label="Cash note" />
        <button
          className="secondary-button"
          disabled={busy || !Number(amount) || note.trim().length < 10}
          onClick={() => void act(() => api.portfolioLiveCash(day, Number(amount), note.trim(), kind), "Cash adjustment recorded.")}
        >
          Record cash
        </button>
      </div>
    </details>
  );
}

function LiveSettings({
  value,
  variants,
  isAdmin,
  onSaved,
  onMessage,
}: {
  value: PortfolioLiveSettings;
  variants: PortfolioVariantInfo[];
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
      // The banner above every page says whether this desk is on.
      window.dispatchEvent(new Event("sidra:controls-saved"));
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
            {(variants.length
              ? variants
              : [
                  { id: "V3_SHARPE_MOM20", name: "Risk-Adjusted Momentum 20 (Sector Cap 4)" },
                  { id: "V2_MOMLV20", name: "Momentum + Low volatility 20" },
                  { id: "V4_COMPACT_MOMLV12", name: "Compact Risk-Adjusted Mom + Low-Vol 12" },
                  { id: "V1_MOM20", name: "Momentum 20" },
                ]
            ).map((v) => (
              <option key={v.id} value={v.id}>
                {v.id === "V3_SHARPE_MOM20" ? "★ " : ""}
                {v.name} ({v.id.split("_")[0]})
              </option>
            ))}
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
          Plan from day of the month
          <input
            className="field-input mt-1"
            type="number"
            min={1}
            max={20}
            value={draft.plan_from_day ?? 1}
            disabled={!isAdmin}
            onChange={(event) => setDraft({ ...draft, plan_from_day: Number(event.target.value) })}
          />
          <span className="mt-1 block text-xs text-slate-500">The plan is made on the first trading day on or after this day (1 = start of the month).</span>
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
        <input
          className="field-input mt-1"
          placeholder="Why this change (at least 10 characters)"
          value={reason}
          disabled={!isAdmin}
          onChange={(event) => setReason(event.target.value)}
        />
      </label>
      <div className="flex flex-wrap items-center gap-3">
        <button className="primary-button" disabled={!isAdmin || saving || reason.trim().length < 10} onClick={() => void save()}>
          Save
        </button>
        <SaveHint isAdmin={isAdmin} reason={reason} />
      </div>
    </div>
  );
}
