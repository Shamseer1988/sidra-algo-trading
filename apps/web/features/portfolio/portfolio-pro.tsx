"use client";

import { Check, FileDown, Layers, RefreshCw, Save } from "lucide-react";
import { useCallback, useEffect, useMemo, useState } from "react";

import { LineChart, StatRow, StatTile } from "../../components/charts";
import { SaveHint } from "./save-hint";
import {
  api,
  type PortfolioAnalytics,
  type PortfolioCurvePoint,
  type PortfolioHoldingRow,
  type PortfolioLive,
  type PortfolioLivePlan,
  type PortfolioSectorSlice,
  type PortfolioSleevePlan,
} from "../../components/api";

/**
 * The monthly portfolio at a glance: the live book, the rule's growth against
 * the same SIP in NIFTY, where the money sits, and where this month's
 * rebalance is. Everything here reads; the only write is the sleeve planner,
 * which saves a plan and does not change what the live desk trades.
 */

export const rupees = (value: number | null | undefined) =>
  value === null || value === undefined || Number.isNaN(value)
    ? "—"
    : `${value < 0 ? "−" : ""}₹${Math.abs(value).toLocaleString("en-IN", { maximumFractionDigits: 0 })}`;

export const pctOf = (fraction: number | null | undefined, digits = 1) =>
  fraction === null || fraction === undefined ? "—" : `${(fraction * 100).toFixed(digits)}%`;

const signed = (value: number | null | undefined, suffix = "%") =>
  value === null || value === undefined ? "—" : `${value > 0 ? "+" : ""}${value.toFixed(2)}${suffix}`;

const tone = (value: number | null | undefined) =>
  value === null || value === undefined || value === 0 ? "text-slate-300" : value > 0 ? "text-emerald-400" : "text-rose-400";

const monthLabel = (iso: string) => new Date(`${iso}T00:00:00`).toLocaleDateString("en-IN", { month: "short", year: "2-digit" });

// ------------------------------------------------------------------ charts

const STRATEGY = "var(--chart-rule)"; // the rule
const BENCH = "var(--chart-benchmark)"; // dashed: NIFTY SIP

export function GrowthChart({ points }: { points: PortfolioCurvePoint[] }) {
  if (points.length < 2) return <p className="text-sm text-slate-500">The curve appears after the rule&apos;s second month.</p>;
  return (
    <div data-testid="growth-chart">
      <LineChart points={points.map((p) => ({ label: monthLabel(p.month), value: p.nav_index, other: p.benchmark_index }))} name="Rule" otherName="Same SIP in NIFTY" format={(value) => value.toFixed(1)} />
    </div>
  );
}

export function DrawdownChart({ points }: { points: PortfolioCurvePoint[] }) {
  if (points.length < 2) return null;
  return (
    <div data-testid="drawdown-chart">
      <LineChart zero points={points.map((p) => ({ label: monthLabel(p.month), value: p.drawdown_pct, other: p.benchmark_drawdown_pct }))} name="Rule" otherName="NIFTY SIP" format={(value) => `${value.toFixed(1)}%`} />
    </div>
  );
}

export function SectorBars({ sectors }: { sectors: PortfolioSectorSlice[] }) {
  if (!sectors.length) return <p className="text-sm text-slate-500">No holdings yet.</p>;
  const top = Math.max(...sectors.map((s) => s.weight_pct), 1);
  return (
    <ul className="space-y-2" data-testid="sector-allocation">
      {sectors.map((slice) => (
        <li key={slice.sector} className="grid grid-cols-[9rem_1fr_3.5rem] items-center gap-3 text-xs" title={slice.symbols.join(", ") || slice.sector}>
          <span className="truncate text-slate-300">{slice.sector}</span>
          <span className="h-3 rounded-sm bg-slate-800/60">
            <span
              className="block h-3 rounded-r"
              style={{ width: `${(slice.weight_pct / top) * 100}%`, background: slice.sector === "Cash" ? BENCH : STRATEGY }}
            />
          </span>
          <span className="text-right font-mono tabular-nums text-slate-300">{slice.weight_pct.toFixed(1)}%</span>
        </li>
      ))}
    </ul>
  );
}

// ------------------------------------------------------------------ holdings, ledger

/** Which prices the live gain uses: the last daily close, or the buying price until a new share has one. */
function gainNote(asOf: string | null, rows: PortfolioHoldingRow[]): string | undefined {
  const atCost = new Set(rows.filter((row) => row.at_cost).map((row) => row.token)).size;
  const fresh = atCost ? `${atCost} new ${atCost === 1 ? "share" : "shares"} at buying price until the day's close is in` : "";
  return [asOf ? `at the close of ${asOf}` : "", fresh].filter(Boolean).join("; ") || undefined;
}

export function HoldingsTable({ rows, tdsNote }: { rows: PortfolioHoldingRow[]; tdsNote: string }) {
  if (!rows.length) return <p className="text-sm text-slate-500">The live book holds no shares yet.</p>;
  return (
    <div className="overflow-x-auto" data-testid="live-holdings">
      <table className="w-full text-sm">
        <thead className="text-left text-xs text-slate-500">
          <tr>
            <th className="py-1">Share</th>
            <th>Bought</th>
            <th className="text-right">Qty</th>
            <th className="text-right">Cost</th>
            <th className="text-right">Value</th>
            <th className="text-right">P&amp;L</th>
            <th className="text-right">Weight</th>
            <th>Tax term</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => (
            <tr key={`${row.token}-${row.buy_date}-${row.buy_price}`} className="border-t border-white/5">
              <td className="py-1">
                {row.symbol}
                <span className="block text-[10px] text-slate-500">{row.sector}</span>
              </td>
              <td className="text-xs text-slate-400">{row.buy_date} · {row.days_held}d</td>
              <td className="text-right font-mono tabular-nums">{row.quantity}</td>
              <td className="text-right font-mono tabular-nums">{rupees(row.cost)}</td>
              <td className="text-right font-mono tabular-nums">
                {rupees(row.value)}
                {row.at_cost ? <span className="block text-[10px] text-slate-500">at buying price</span> : null}
              </td>
              <td className={`text-right font-mono tabular-nums ${tone(row.pnl)}`}>
                {rupees(row.pnl)}
                <span className="block text-[10px]">{signed(row.pnl_pct)}</span>
              </td>
              <td className="text-right font-mono tabular-nums">{row.weight_pct === null ? "—" : `${row.weight_pct.toFixed(1)}%`}</td>
              <td>
                <span
                  className={`status-pill ${row.term === "LTCG" ? "status-good" : "status-watch"}`}
                  title={row.term === "LTCG" ? "Held over 365 days: long-term" : `Long-term in ${row.days_to_ltcg} days`}
                >
                  {row.term}
                </span>
                {row.term === "STCG" ? <span className="ml-1 text-[10px] text-slate-500">LTCG in {row.days_to_ltcg}d</span> : null}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      <p className="mt-2 text-xs text-slate-500">{tdsNote}</p>
    </div>
  );
}

export function LedgerTable({ entries }: { entries: PortfolioAnalytics["ledger"] }) {
  if (!entries.length) return <p className="text-sm text-slate-500">No top-ups, withdrawals or tax refunds recorded.</p>;
  return (
    <table className="w-full text-sm" data-testid="portfolio-ledger">
      <thead className="text-left text-xs text-slate-500">
        <tr><th className="py-1">Date</th><th>Kind</th><th className="text-right">Amount</th><th>Note</th></tr>
      </thead>
      <tbody>
        {entries.map((entry, i) => {
          const amount = Number(entry.amount);
          const kind = entry.kind === "TAX_REFUND" ? "Tax refund" : entry.type === "CORRECTION" ? "Correction" : amount >= 0 ? "Top-up" : "Withdrawal";
          return (
            <tr key={`${entry.date}-${i}`} className="border-t border-white/5">
              <td className="py-1">{entry.date}</td>
              <td>{kind}</td>
              <td className={`text-right font-mono tabular-nums ${tone(amount)}`}>{rupees(amount)}</td>
              <td className="text-xs text-slate-400">{entry.note}</td>
            </tr>
          );
        })}
      </tbody>
    </table>
  );
}

// ------------------------------------------------------------------ the 5-step execution stepper

export const STEPS = ["Plan", "Approve / copy orders", "Place / send", "Read fills", "Confirm & book"] as const;

/** Which step this month's plan is on: 0-4, 5 when booked, null when the month was skipped. */
export function planStep(plan: PortfolioLivePlan | null, manual: boolean): number | null {
  if (!plan) return 0;
  // A refused manual plan (not logged in, candles late) is tried again the same day; the month is not skipped.
  if (manual && plan.status === "REJECTED" && plan.refused) return 0;
  if (plan.status === "REJECTED" || plan.status === "EXPIRED") return null;
  if (plan.status === "CLOSED") return 5;
  if (manual) {
    const filled = plan.lines.some((line) => Number(line.filled) > 0);
    const pendingBook = plan.lines.some((line) => Number(line.filled) > Number(line.applied ?? 0));
    if (pendingBook) return 4;
    if (filled) return 3;
    return 2;
  }
  if (plan.status === "PROPOSED") return 1;
  if (plan.status === "APPROVED" || plan.status === "SENDING") return 2;
  if (plan.status === "CLOSING") return 3;
  return 1;
}

export function ExecutionStepper({ plan, manual }: { plan: PortfolioLivePlan | null; manual: boolean }) {
  const step = planStep(plan, manual);
  const labels = manual
    ? ["Plan (9:00 AM)", "Copy orders", "Place on Kite", "Read fills", "Confirm & book"]
    : ["Plan (9:00 AM)", "Approve", "Send (from 9:30 AM)", "Read fills", "Book (3:00 PM)"];
  return (
    <ol className="grid gap-2 sm:grid-cols-5" data-testid="execution-stepper" aria-label="This month's rebalance">
      {labels.map((label, i) => {
        const done = step !== null && i < step;
        const current = step !== null && i === step;
        return (
          <li
            key={label}
            aria-current={current ? "step" : undefined}
            className={`flex items-center gap-2 rounded-md border px-3 py-2 text-xs ${
              done ? "border-emerald-500/40 text-emerald-300" : current ? "border-sky-400/60 text-sky-200" : "border-slate-700 text-slate-500"
            }`}
          >
            <span className={`flex h-5 w-5 shrink-0 items-center justify-center rounded-full border ${done ? "border-emerald-400" : current ? "border-sky-300" : "border-slate-600"}`}>
              {done ? <Check className="h-3 w-3" /> : i + 1}
            </span>
            {label}
          </li>
        );
      })}
      {step === null ? <li className="text-xs text-amber-300 sm:col-span-5">This month was skipped ({plan?.status}). The next plan comes with the next month.</li> : null}
    </ol>
  );
}

// ------------------------------------------------------------------ advisor report (print to PDF)

const HTML_ESCAPES: Record<string, string> = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };

function escapeHtml(value: string) {
  return value.replace(/[&<>"']/g, (c) => HTML_ESCAPES[c] ?? c);
}

export function advisorReportHtml(data: PortfolioAnalytics, sleeves: PortfolioSleevePlan | null): string {
  const curve = data.rule_curve;
  const book = data.book;
  const rows = data.holdings
    .map(
      (h) =>
        `<tr><td>${escapeHtml(h.symbol)}</td><td>${h.buy_date}</td><td>${h.quantity}</td><td>${rupees(h.cost)}</td><td>${rupees(h.value)}</td><td>${rupees(h.pnl)}</td><td>${h.weight_pct === null ? "—" : `${h.weight_pct.toFixed(1)}%`}</td><td>${h.term}</td></tr>`,
    )
    .join("");
  const months = curve.points
    .map((p) => `<tr><td>${p.month}</td><td>${rupees(p.contributed)}</td><td>${rupees(p.value)}</td><td>${rupees(p.benchmark_value)}</td><td>${p.drawdown_pct.toFixed(1)}%</td></tr>`)
    .join("");
  const sleeveText = sleeves ? sleeves.sleeves.map((s) => `${s.weight}% ${escapeHtml(s.variant)}`).join(" + ") : escapeHtml(data.variant);
  return `<!DOCTYPE html><html><head><meta charset="utf-8"><title>Sidra monthly portfolio report ${data.today}</title>
<style>body{font:12px system-ui,sans-serif;color:#111;margin:24px}h1{font-size:18px}h2{font-size:14px;margin-top:20px}table{border-collapse:collapse;width:100%}td,th{border-bottom:1px solid #ddd;padding:4px;text-align:left}.k{display:inline-block;margin-right:24px}</style></head><body>
<h1>Monthly portfolio report — ${data.today}</h1>
<p>Live rule: <b>${escapeHtml(data.variant)}</b> (${escapeHtml(data.mode)}). Planned sleeves: ${sleeveText}. Mechanical output of a rule, not investment advice.</p>
<h2>Live book</h2>
${book ? `<p><span class="k">Contributed ${rupees(book.contributed)}</span><span class="k">Value ${rupees(book.value)}</span><span class="k">Gain ${rupees(book.gain)}</span><span class="k">Cash ${rupees(book.cash)}</span></p>` : "<p>No live book yet.</p>"}
<h2>Rule performance (${escapeHtml(curve.source)})</h2>
<p><span class="k">XIRR ${pctOf(curve.xirr)}</span><span class="k">NIFTY SIP XIRR ${pctOf(curve.benchmark_xirr)}</span><span class="k">Max drawdown ${curve.max_drawdown_pct === null ? "—" : `${curve.max_drawdown_pct.toFixed(1)}%`}</span></p>
<h2>Holdings</h2><table><tr><th>Share</th><th>Bought</th><th>Qty</th><th>Cost</th><th>Value</th><th>P&amp;L</th><th>Weight</th><th>Term</th></tr>${rows || "<tr><td colspan=8>None</td></tr>"}</table>
<h2>Monthly history</h2><table><tr><th>Month</th><th>Contributed</th><th>Book</th><th>NIFTY SIP</th><th>Drawdown</th></tr>${months || "<tr><td colspan=5>None</td></tr>"}</table>
</body></html>`;
}

function exportReport(data: PortfolioAnalytics, sleeves: PortfolioSleevePlan | null, onMessage: (m: string) => void) {
  const popup = window.open("", "_blank");
  if (!popup) {
    onMessage("Allow pop-ups for this site to export the report");
    return;
  }
  popup.document.write(advisorReportHtml(data, sleeves));
  popup.document.close();
  popup.focus();
  popup.print();
}

// ------------------------------------------------------------------ overview tab

const sign = (value: number | null | undefined) => (!value ? undefined : value > 0 ? ("good" as const) : ("bad" as const));

/** The desk's dashboard, or, with `report`, what it has done so far: falls, months, ledger and the printed report. */
export function PortfolioOverviewPanel({ onMessage, onOpen, report = false }: { onMessage: (m: string) => void; onOpen?: (tab: string) => void; report?: boolean }) {
  const [data, setData] = useState<PortfolioAnalytics | null>(null);
  const [live, setLive] = useState<PortfolioLive | null>(null);
  const [sleeves, setSleeves] = useState<PortfolioSleevePlan | null>(null);
  const load = useCallback(async () => {
    const [analytics, desk, sleeve] = await Promise.allSettled([api.portfolioAnalytics(), api.portfolioLive(), api.portfolioSleeves()]);
    if (analytics.status === "fulfilled") setData(analytics.value);
    else onMessage(analytics.reason instanceof Error ? analytics.reason.message : "Could not load the portfolio analytics");
    if (desk.status === "fulfilled") setLive(desk.value);
    if (sleeve.status === "fulfilled") setSleeves(sleeve.value);
  }, [onMessage]);
  useEffect(() => {
    void load();
  }, [load]);

  if (!data) return <p className="text-sm text-slate-500">Loading the portfolio overview…</p>;
  const curve = data.rule_curve;
  const book = data.book;
  const excess = curve.xirr !== null && curve.benchmark_xirr !== null ? curve.xirr - curve.benchmark_xirr : null;
  const toolbar = (
    <div className="flex flex-wrap items-center gap-2">
      <p className="flex-1 basis-64 text-sm text-slate-300">
        Live rule <b>{data.variant}</b> · {data.mode === "MANUAL" ? "Manual (Zerodha Kite)" : "Approve & send"} · {data.enabled ? "on" : "off"}
      </p>
      <button className="secondary-button px-3 py-1.5 text-xs" onClick={() => void load()}>
        <RefreshCw className="h-3.5 w-3.5" />Refresh
      </button>
      {report && (
        <button className="secondary-button px-3 py-1.5 text-xs" onClick={() => exportReport(data, sleeves, onMessage)}>
          <FileDown className="h-3.5 w-3.5" />Export advisor report (PDF)
        </button>
      )}
    </div>
  );
  const drawdown = <StatTile label="Rule max drawdown" value={curve.max_drawdown_pct === null ? "—" : `${curve.max_drawdown_pct.toFixed(1)}%`} note="Monthly, new money taken out" />;
  const xirr = <StatTile label="Rule, a year (XIRR)" value={pctOf(curve.xirr)} note="The rule's paper book" />;

  if (report) {
    return (
      <div className="space-y-5" data-testid="portfolio-report">
        {toolbar}
        <StatRow label="The rule so far">
          {xirr}
          <StatTile label="Same SIP in NIFTY" value={pctOf(curve.benchmark_xirr)} note="XIRR, same dates" />
          <StatTile label="Ahead of NIFTY" value={excess === null ? "—" : `${excess >= 0 ? "+" : ""}${(excess * 100).toFixed(1)}%`} tone={sign(excess)} note={excess === null ? "Needs at least one month" : "A year"} />
          {drawdown}
        </StatRow>
        <article className="panel p-5">
          <h3 className="text-base font-bold text-white">Fall from the peak</h3>
          <p className="mb-3 mt-1 text-xs text-slate-500">Contributions are taken out, so a month of new money never hides a fall.</p>
          <DrawdownChart points={curve.points} />
          {curve.points.length < 2 && <p className="text-sm text-slate-500">Appears after the rule&apos;s second month.</p>}
        </article>
        <article className="panel p-5">
          <h3 className="text-base font-bold text-white">Month by month</h3>
          <p className="mb-3 mt-1 text-xs text-slate-500">{curve.source}</p>
          <MonthTable points={curve.points} />
        </article>
        <article className="panel p-5">
          <h3 className="mb-3 text-base font-bold text-white">Ledger: top-ups, withdrawals, tax refunds</h3>
          <LedgerTable entries={data.ledger} />
          <p className="mt-2 text-xs text-slate-500">Record a new entry in Month plan, in the book section.</p>
        </article>
      </div>
    );
  }

  const manual = live ? live.settings.mode === "MANUAL" : true;
  return (
    <div className="space-y-5" data-testid="portfolio-overview">
      {toolbar}
      <StatRow label="Portfolio now">
        <StatTile label="Portfolio value" value={rupees(book?.value)} note={book ? `Paid in ${rupees(book.contributed)}, cash ${rupees(book.cash)}` : "No live book yet: the first plan creates it"} />
        <StatTile label="Gain" value={rupees(book?.gain)} tone={sign(book?.gain)} note={gainNote(book?.prices_as_of ?? null, data.holdings)} />
        {xirr}
        <StatTile
          label="Next plan"
          value={live?.next_plan_day ? new Date(`${live.next_plan_day}T00:00:00Z`).toLocaleDateString("en-IN", { day: "numeric", month: "short", timeZone: "UTC" }) : "—"}
          note={!live ? "Could not be read" : live.calendar_missing_year ? `The ${live.calendar_missing_year} NSE calendar is not confirmed` : !live.next_plan_day ? "None can be made yet" : live.settings.enabled ? "9:00 AM" : "If the desk is switched on"}
        />
      </StatRow>

      <article className="panel space-y-3 p-5">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <h3 className="text-base font-bold text-white">This month&apos;s rebalance</h3>
          {onOpen && <button className="secondary-button px-3 py-1.5 text-xs" onClick={() => onOpen("live")}>Open month plan</button>}
        </div>
        <ExecutionStepper plan={live?.plan ?? null} manual={manual} />
      </article>

      <div className="grid gap-4 xl:grid-cols-[2fr_1fr]">
        <article className="panel p-5">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <h3 className="text-base font-bold text-white">Growth of 100, against NIFTY</h3>
            {onOpen && <button className="secondary-button px-3 py-1.5 text-xs" onClick={() => onOpen("report")}>Open reports</button>}
          </div>
          <p className="mb-3 mt-1 text-xs text-slate-500">{curve.source}</p>
          <GrowthChart points={curve.points} />
        </article>
        <article className="panel p-5">
          <h3 className="mb-4 text-base font-bold text-white">By sector</h3>
          <SectorBars sectors={data.sectors} />
        </article>
      </div>

      <article className="panel p-5">
        <h3 className="mb-3 text-base font-bold text-white">Holdings</h3>
        <HoldingsTable rows={data.holdings} tdsNote={`${live?.settings.tax_regime === "NRI_TDS" ? "NRI: on a sale the broker blocks provisional TDS (23.92% short-term, 14.95% long-term of the gain) until T+2. " : ""}LTCG starts on day 366.`} />
      </article>
    </div>
  );
}

function MonthTable({ points }: { points: PortfolioCurvePoint[] }) {
  if (!points.length) return <p className="text-sm text-slate-500">No month has run yet.</p>;
  return (
    <div className="overflow-x-auto" data-testid="portfolio-months">
      <table className="w-full text-sm">
        <thead className="text-left text-xs text-slate-500">
          <tr><th className="py-1">Month</th><th className="text-right">Paid in</th><th className="text-right">Rule&apos;s book</th><th className="text-right">NIFTY SIP</th><th className="text-right">Below peak</th></tr>
        </thead>
        <tbody>
          {[...points].reverse().map((p) => (
            <tr key={p.month} className="border-t border-slate-800">
              <td className="py-1.5">{monthLabel(p.month)}</td>
              <td className="numeric text-right">{rupees(p.contributed)}</td>
              <td className="numeric text-right">{rupees(p.value)}</td>
              <td className="numeric text-right">{rupees(p.benchmark_value)}</td>
              <td className="numeric text-right">{p.drawdown_pct.toFixed(1)}%</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

// ------------------------------------------------------------------ sleeve planner tab

export function SleevePlanner({ isAdmin, onMessage }: { isAdmin: boolean; onMessage: (m: string) => void }) {
  const [plan, setPlan] = useState<PortfolioSleevePlan | null>(null);
  const [draft, setDraft] = useState<{ sleeves: { variant: string; weight: number }[]; rebalance_day: number } | null>(null);
  const [reason, setReason] = useState("");
  const [saving, setSaving] = useState(false);
  const load = useCallback(async () => {
    try {
      const next = await api.portfolioSleeves();
      setPlan(next);
      setDraft({ sleeves: next.sleeves, rebalance_day: next.rebalance_day });
    } catch (error) {
      onMessage(error instanceof Error ? error.message : "Could not load the sleeve planner");
    }
  }, [onMessage]);
  useEffect(() => {
    void load();
  }, [load]);
  const total = useMemo(() => draft?.sleeves.reduce((sum, s) => sum + s.weight, 0) ?? 0, [draft]);
  if (!plan || !draft) return <p className="text-sm text-slate-500">Loading the sleeve planner…</p>;

  const save = async () => {
    setSaving(true);
    try {
      const saved = await api.savePortfolioSleeves({ ...draft, reason: reason.trim() });
      onMessage(`Sleeve plan saved${saved.preset ? ` (${plan.presets.find((p) => p.id === saved.preset)?.label ?? saved.preset})` : ""}`);
      setReason("");
      await load();
    } catch (error) {
      onMessage(error instanceof Error ? error.message : "Could not save the sleeve plan");
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="space-y-4" data-testid="sleeve-planner">
      <div className="flex gap-3 rounded-md border border-amber-500/40 bg-amber-950/20 p-3 text-sm text-amber-100">
        <Layers className="mt-0.5 h-4 w-4 shrink-0" />
        <p>{plan.note}</p>
      </div>
      <div className="panel space-y-4 rounded-md p-4">
        <div className="flex flex-wrap gap-2">
          {plan.presets.map((preset) => (
            <button
              key={preset.id}
              className="secondary-button px-3 py-1.5 text-xs"
              disabled={!isAdmin}
              onClick={() => setDraft({ ...draft, sleeves: preset.sleeves.map((s) => ({ ...s })) })}
            >
              {preset.label}
            </button>
          ))}
        </div>
        <table className="w-full max-w-xl text-sm">
          <thead className="text-left text-xs text-slate-500"><tr><th className="py-1">Rule</th><th className="text-right">Weight %</th></tr></thead>
          <tbody>
            {draft.sleeves.map((sleeve, i) => (
              <tr key={sleeve.variant} className="border-t border-white/5">
                <td className="py-1">{sleeve.variant}</td>
                <td className="text-right">
                  <input
                    type="number"
                    min={1}
                    max={100}
                    aria-label={`Weight of ${sleeve.variant}`}
                    className="field-input w-24 py-1 text-right"
                    value={sleeve.weight}
                    disabled={!isAdmin}
                    onChange={(event) =>
                      setDraft({ ...draft, sleeves: draft.sleeves.map((s, j) => (j === i ? { ...s, weight: Number(event.target.value) } : s)) })
                    }
                  />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        <p className={`text-xs ${total === 100 ? "text-slate-400" : "text-rose-300"}`} data-testid="sleeve-total">Total {total}%{total === 100 ? "" : " — must be 100%"}</p>
        <label className="block max-w-xs text-sm">
          Rebalance day of the month (1-28)
          <input
            type="number"
            min={1}
            max={28}
            className="field-input mt-1"
            value={draft.rebalance_day}
            disabled={!isAdmin}
            onChange={(event) => setDraft({ ...draft, rebalance_day: Number(event.target.value) })}
          />
        </label>
        <label className="block max-w-xl text-sm">
          Reason for the change
          <input className="field-input mt-1" value={reason} disabled={!isAdmin} onChange={(event) => setReason(event.target.value)} />
        </label>
        <div className="flex flex-wrap items-center gap-3">
          <button className="primary-button" disabled={!isAdmin || saving || total !== 100 || reason.trim().length < 10} onClick={() => void save()}>
            <Save className="h-4 w-4" />Save sleeve plan
          </button>
          <SaveHint isAdmin={isAdmin} reason={reason} extra={total !== 100 ? `Weights add up to ${total}%; they must total 100%.` : null} />
        </div>
      </div>
      <div className="panel rounded-md p-4">
        <p className="eyebrow">Blended targets{plan.as_of ? ` from the close of ${plan.as_of}` : ""} (saved plan)</p>
        {plan.targets.length ? (
          <table className="mt-2 w-full text-sm" data-testid="sleeve-targets">
            <thead className="text-left text-xs text-slate-500"><tr><th className="py-1">Share</th><th className="text-right">Target weight</th><th>From</th></tr></thead>
            <tbody>
              {plan.targets.map((row) => (
                <tr key={row.symbol} className="border-t border-white/5">
                  <td className="py-1">{row.symbol}</td>
                  <td className="text-right font-mono tabular-nums">{row.weight_pct.toFixed(2)}%</td>
                  <td className="text-xs text-slate-400">{row.sleeves.join(", ")}</td>
                </tr>
              ))}
            </tbody>
          </table>
        ) : (
          <p className="mt-2 text-sm text-slate-500">No stored closes to rank yet.</p>
        )}
      </div>
    </div>
  );
}
