"use client";

import { PieChart, RefreshCw, Save } from "lucide-react";
import { useCallback, useEffect, useState } from "react";

import {
  api,
  type PortfolioBook,
  type PortfolioOverview,
  type PortfolioPreview,
  type PortfolioRun,
  type PortfolioSettings,
  type V3GSettings,
} from "../../components/api";
import { PortfolioBacktestPanel } from "./portfolio-backtest";
import { PortfolioLivePanel } from "./portfolio-live";
import { PortfolioOverviewPanel, SleevePlanner } from "./portfolio-pro";

/**
 * The monthly portfolio desk, on paper.
 *
 * Each rule (V1 Momentum 20, V2 Momentum + Low volatility 20) keeps its own
 * paper book, filled at the first session of each month and compared with the
 * same contributions put into NIFTY. Read-only except Settings, which an admin
 * saves like any setting. Nothing here reaches a broker, and what it shows is
 * the mechanical output of the chosen rule, not investment advice -- the
 * screen says so on every tab.
 */

const rupees = (value: number | null | undefined) =>
  value === null || value === undefined
    ? "—"
    : `${value < 0 ? "−" : ""}₹${Math.abs(value).toLocaleString("en-IN", { maximumFractionDigits: 0 })}`;

const pct = (value: number | null | undefined, digits = 1) =>
  value === null || value === undefined ? "—" : `${(value * 100).toFixed(digits)}%`;

const tone = (value: number | null | undefined) =>
  value === null || value === undefined || value === 0 ? "" : value > 0 ? "text-emerald-500" : "text-rose-500";

const EVIDENCE: Record<string, { label: string; className: string }> = {
  VALIDATED: { label: "Validated on unseen data", className: "border-emerald-500/40 text-emerald-300" },
  PROMISING: { label: "Promising, not proven", className: "border-amber-500/40 text-amber-300" },
  "PAPER TEST": { label: "Forward paper test (failed one study gate)", className: "border-sky-500/40 text-sky-300" },
};

function Banner({ overview, onRefresh }: { overview: PortfolioOverview | null; onRefresh: () => void }) {
  const on = overview?.settings.enabled;
  return (
    <div className="flex flex-wrap items-center gap-3 rounded-md border border-sky-500/30 bg-sky-950/20 p-3 text-sm text-sky-100">
      <PieChart className="h-4 w-4 shrink-0 text-sky-300" />
      <p className="flex-1">
        <b>Paper only.</b> No order from this desk reaches the broker. {overview?.disclaimer}
        <span className="mt-1 block text-xs opacity-90" data-testid="portfolio-status">
          {on
            ? `Running ${overview?.settings.variants.join(" and ")} with ₹${overview?.settings.monthly_contribution.toLocaleString("en-IN")} a month. Each month is decided on the last close and filled at the next session's open, in the evening after it.`
            : "Switched off. Turn it on in the Settings tab; the first month is the first session of the next month."}
        </span>
      </p>
      <button onClick={onRefresh} className="secondary-button px-3 py-1.5 text-xs">
        <RefreshCw className="h-3.5 w-3.5" />
        Refresh
      </button>
    </div>
  );
}

function Metric({ label, value, note, valueClass }: { label: string; value: string; note: string; valueClass?: string }) {
  return (
    <div className="glass-inset rounded-md p-4">
      <p className="eyebrow">{label}</p>
      <p className={`mt-1 text-xl font-semibold ${valueClass ?? ""}`}>{value}</p>
      <p className="mt-1 text-xs text-slate-500">{note}</p>
    </div>
  );
}

function BookCard({ book }: { book: PortfolioBook }) {
  const ev = EVIDENCE[book.evidence];
  const gain = book.value - book.contributed;
  const bench = book.benchmark_value - book.contributed;
  return (
    <div className="panel space-y-4 rounded-md p-4" data-testid={`portfolio-book-${book.id}`}>
      <div className="flex flex-wrap items-center gap-2">
        <h3 className="text-base font-semibold">{book.name}</h3>
        <span className="text-xs text-slate-500">{book.id}</span>
        {ev ? <span className={`rounded border px-2 py-0.5 text-xs ${ev.className}`}>{ev.label}</span> : null}
        {!book.active ? <span className="rounded border border-slate-600 px-2 py-0.5 text-xs text-slate-400">not running</span> : null}
      </div>
      <p className="text-xs text-slate-400">{book.evidence_note}</p>
      <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
        <Metric label="Paid in" value={rupees(book.contributed)} note={`${book.months_run} month(s) since ${book.started_on}`} />
        <Metric label="Worth now" value={rupees(book.value)} note={`at the close of ${book.as_of}, cash ${rupees(book.cash)}`} valueClass={tone(gain)} />
        <Metric label="Return (XIRR)" value={pct(book.xirr)} note={`gain ${rupees(gain)}, after charges ${rupees(book.charges_paid)}`} valueClass={tone(book.xirr)} />
        <Metric label="Same SIP in NIFTY" value={rupees(book.benchmark_value)} note={`XIRR ${pct(book.benchmark_xirr)}, gain ${rupees(bench)}`} valueClass={tone(bench)} />
      </div>
      <p className="text-xs text-slate-500">
        Tax paid so far {rupees(book.tax_paid)} · realised gains {rupees(book.realised_gain)}. Tax is paid from each April contribution
        (STCG 20%, LTCG 12.5% above ₹1.25 lakh a year).
      </p>
      {book.holdings.length ? (
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead className="text-left text-xs text-slate-500">
              <tr>
                <th className="py-1">Share</th>
                <th className="text-right">Qty</th>
                <th className="text-right">Cost</th>
                <th className="text-right">Last close</th>
                <th className="text-right">Value</th>
                <th className="text-right">Weight</th>
                <th className="text-right">Gain</th>
              </tr>
            </thead>
            <tbody>
              {book.holdings.map((h) => (
                <tr key={h.symbol} className="border-t border-white/5">
                  <td className="py-1">{h.symbol}</td>
                  <td className="text-right">{h.quantity}</td>
                  <td className="text-right">{rupees(h.basis)}</td>
                  <td className="text-right">{h.last_close ?? "—"}</td>
                  <td className="text-right">{rupees(h.value)}</td>
                  <td className="text-right">{h.weight_pct === null ? "—" : `${h.weight_pct}%`}</td>
                  <td className={`text-right ${tone(h.unrealised)}`}>{rupees(h.unrealised)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <p className="text-sm text-slate-500">Nothing held yet. The first month buys up to 20 shares.</p>
      )}
      {book.last_run ? <RunDetail run={book.last_run} /> : null}
    </div>
  );
}

function RunDetail({ run }: { run: PortfolioRun }) {
  const trades = run.detail.trades ?? [];
  return (
    <div className="space-y-2">
      <p className="text-sm">
        <b>{run.month.slice(0, 7)}</b>: decided on the close of {run.signal_date}, filled at the open of {run.fill_date}. Paid in{" "}
        {rupees(run.contribution)}, charges {rupees(run.charges)}
        {run.tax_paid ? `, tax ${rupees(run.tax_paid)}` : ""}. Worth {rupees(run.value_after)} against {rupees(run.benchmark_value_after)} in NIFTY.
      </p>
      {trades.length ? (
        <ul className="space-y-0.5 text-xs text-slate-300">
          {trades.map((t) => (
            <li key={`${t.side}-${t.symbol}-${t.reason}`}>
              <span className={t.side === "BUY" ? "text-emerald-400" : "text-rose-400"}>{t.side}</span> {t.quantity} {t.symbol} at ₹{t.price.toFixed(2)} (
              {rupees(t.value)}) — {t.reason}
            </li>
          ))}
        </ul>
      ) : (
        <p className="text-xs text-slate-500">No trades that month.</p>
      )}
      {run.detail.skipped?.length ? <p className="text-xs text-amber-300">Skipped: {run.detail.skipped.join("; ")}</p> : null}
    </div>
  );
}

function PreviewPanel({ onMessage }: { onMessage: (m: string) => void }) {
  const [preview, setPreview] = useState<PortfolioPreview | null>(null);
  useEffect(() => {
    api.portfolioPreview().then(setPreview).catch((e) => onMessage(e instanceof Error ? e.message : "Could not load the preview"));
  }, [onMessage]);
  if (!preview) return <p className="text-sm text-slate-500">Ranking the NIFTY 200 from stored daily candles…</p>;
  if (!preview.as_of) return <p className="text-sm text-slate-500">No daily candles stored yet.</p>;
  return (
    <div className="space-y-3">
      <p className="text-sm text-slate-300">
        What each rule would hold if the month ended at the close of <b>{preview.as_of}</b> ({preview.universe} shares with a full year of
        history). Information only: nothing is recorded or traded from this tab.
      </p>
      <div className="grid gap-4 lg:grid-cols-2">
        {Object.entries(preview.variants).map(([variant, rows]) => (
          <div key={variant} className="panel rounded-md p-4">
            <h3 className="mb-2 font-semibold">{variant}</h3>
            <table className="w-full text-sm">
              <thead className="text-left text-xs text-slate-500">
                <tr>
                  <th>#</th>
                  <th>Share</th>
                  <th className="text-right">12-1 month return</th>
                  <th className="text-right">Daily volatility</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((r) => (
                  <tr key={r.symbol} className="border-t border-white/5">
                    <td>{r.rank}</td>
                    <td>{r.symbol}</td>
                    <td className={`text-right ${tone(r.mom_pct)}`}>{r.mom_pct}%</td>
                    <td className="text-right">{r.vol_pct}%</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ))}
      </div>
    </div>
  );
}

function HistoryPanel({ books, onMessage }: { books: PortfolioBook[]; onMessage: (m: string) => void }) {
  const [book, setBook] = useState(books[0]?.id ?? "V1_MOM20");
  const [runs, setRuns] = useState<PortfolioRun[] | null>(null);
  useEffect(() => {
    setRuns(null);
    api.portfolioRuns(book).then(setRuns).catch((e) => onMessage(e instanceof Error ? e.message : "Could not load the months"));
  }, [book, onMessage]);
  return (
    <div className="space-y-3">
      <select value={book} onChange={(e) => setBook(e.target.value)} className="field-input max-w-xs">
        {(books.length ? books.map((b) => b.id) : ["V3_SHARPE_MOM20", "V2_MOMLV20", "V4_COMPACT_MOMLV12", "V1_MOM20"]).map((id) => (
          <option key={id} value={id}>
            {id}
          </option>
        ))}
      </select>
      {!runs ? (
        <p className="text-sm text-slate-500">Loading…</p>
      ) : runs.length ? (
        runs.map((run) => (
          <div key={run.month} className="panel rounded-md p-4">
            <RunDetail run={run} />
          </div>
        ))
      ) : (
        <p className="text-sm text-slate-500">No month has run on this book yet.</p>
      )}
    </div>
  );
}

function SettingsTab({
  overview,
  isAdmin,
  onSaved,
  onMessage,
}: {
  overview: PortfolioOverview;
  isAdmin: boolean;
  onSaved: () => void;
  onMessage: (m: string) => void;
}) {
  const [draft, setDraft] = useState<PortfolioSettings>(overview.settings);
  const [reason, setReason] = useState("");
  const [saving, setSaving] = useState(false);
  const toggle = (id: string) =>
    setDraft((d) => ({ ...d, variants: d.variants.includes(id) ? d.variants.filter((v) => v !== id) : [...d.variants, id] }));
  const save = async () => {
    setSaving(true);
    try {
      await api.savePortfolioSettings({ ...draft, reason: reason.trim() || null });
      onMessage("Portfolio desk settings saved");
      onSaved();
    } catch (e) {
      onMessage(e instanceof Error ? e.message : "Could not save");
    } finally {
      setSaving(false);
    }
  };
  return (
    <div className="panel max-w-2xl space-y-4 rounded-md p-4" data-testid="portfolio-settings">
      <label className="flex items-center gap-2 text-sm">
        <input type="checkbox" checked={draft.enabled} disabled={!isAdmin} onChange={(e) => setDraft({ ...draft, enabled: e.target.checked })} />
        Run the portfolio desk on paper
      </label>
      <label className="block text-sm">
        Monthly contribution (₹)
        <input
          type="number"
          className="field-input mt-1"
          min={1000}
          step={1000}
          value={draft.monthly_contribution}
          disabled={!isAdmin}
          onChange={(e) => setDraft({ ...draft, monthly_contribution: Number(e.target.value) })}
        />
      </label>
      <div className="space-y-2 text-sm">
        <p>Rules to run (each keeps its own paper book)</p>
        {overview.variants.map((v) => (
          <label key={v.id} className="flex items-start gap-2">
            <input type="checkbox" checked={draft.variants.includes(v.id)} disabled={!isAdmin} onChange={() => toggle(v.id)} />
            <span>
              <b>{v.name}</b> <span className="text-xs text-slate-500">({v.id}, {EVIDENCE[v.evidence]?.label ?? v.evidence})</span>
              <span className="block text-xs text-slate-400">{v.note}</span>
            </span>
          </label>
        ))}
      </div>
      <label className="block text-sm">
        Reason for the change
        <input className="field-input mt-1" value={reason} disabled={!isAdmin} onChange={(e) => setReason(e.target.value)} />
      </label>
      <button className="primary-button" disabled={!isAdmin || saving || !draft.variants.length} onClick={() => void save()}>
        <Save className="h-4 w-4" />
        Save
      </button>
      {!isAdmin ? <p className="text-xs text-slate-500">Only an admin can change these settings.</p> : null}
    </div>
  );
}

/** V3G 70/30: its own paper book, its own switch and lump sum. Paper only. */
function V3GSettingsCard({ isAdmin, onSaved, onMessage }: { isAdmin: boolean; onSaved: () => void; onMessage: (m: string) => void }) {
  const [draft, setDraft] = useState<V3GSettings | null>(null);
  const [reason, setReason] = useState("");
  const [saving, setSaving] = useState(false);
  useEffect(() => {
    api
      .v3gSettings()
      .then(setDraft)
      .catch((e) => onMessage(e instanceof Error ? e.message : "Could not load the V3G settings"));
  }, [onMessage]);
  if (!draft) return null;
  const save = async () => {
    setSaving(true);
    try {
      await api.saveV3GSettings({ enabled: draft.enabled, capital: draft.capital, reason: reason.trim() || null });
      onMessage("V3G 70/30 paper settings saved");
      onSaved();
    } catch (e) {
      onMessage(e instanceof Error ? e.message : "Could not save");
    } finally {
      setSaving(false);
    }
  };
  return (
    <div className="panel max-w-2xl space-y-4 rounded-md p-4" data-testid="portfolio-v3g-settings">
      <p className="text-sm font-semibold">{draft.name ?? "V3G 70/30 (paper)"}</p>
      <p className="text-xs text-slate-400">
        70% Risk-Adjusted Momentum 20 (top 20, 4 a sector, kept while in the top 40), 30% GOLDBEES always held. Back to
        70/30 at a month-end only when gold is more than 7 points off. One lump sum, no monthly contribution. Paper only:
        no order is ever sent.
      </p>
      {draft.note ? <p className="text-xs text-amber-300">{draft.note}</p> : null}
      <label className="flex items-center gap-2 text-sm">
        <input type="checkbox" checked={draft.enabled} disabled={!isAdmin} onChange={(e) => setDraft({ ...draft, enabled: e.target.checked })} />
        Run V3G 70/30 on paper
      </label>
      <label className="block text-sm">
        Paper capital (₹, paid in once at the first month)
        <input
          type="number"
          className="field-input mt-1"
          min={50000}
          step={10000}
          value={draft.capital}
          disabled={!isAdmin}
          onChange={(e) => setDraft({ ...draft, capital: Number(e.target.value) })}
        />
      </label>
      <label className="block text-sm">
        Reason for the change
        <input className="field-input mt-1" value={reason} disabled={!isAdmin} onChange={(e) => setReason(e.target.value)} />
      </label>
      <button className="primary-button" disabled={!isAdmin || saving} onClick={() => void save()}>
        <Save className="h-4 w-4" />
        Save V3G
      </button>
    </div>
  );
}

export function PortfolioWorkspace({ tab, isAdmin = false, onMessage, onOpen }: { tab: string; isAdmin?: boolean; onMessage: (message: string) => void; onOpen?: (tab: string) => void }) {
  const [overview, setOverview] = useState<PortfolioOverview | null>(null);
  const load = useCallback(async () => {
    try {
      setOverview(await api.portfolioOverview());
    } catch (error) {
      onMessage(error instanceof Error ? error.message : "Could not load the portfolio desk");
    }
  }, [onMessage]);
  useEffect(() => {
    void load();
  }, [load]);

  return (
    <section className="mt-6 space-y-5" data-testid="portfolio-workspace">
      {["live", "overview", "report", "sleeves", "backtest", "settings"].includes(tab) ? null : <Banner overview={overview} onRefresh={() => void load()} />}
      {tab === "overview" ? (
        <PortfolioOverviewPanel key="overview" onMessage={onMessage} onOpen={onOpen} />
      ) : tab === "report" ? (
        <PortfolioOverviewPanel key="report" report onMessage={onMessage} />
      ) : tab === "sleeves" ? (
        <SleevePlanner isAdmin={isAdmin} onMessage={onMessage} />
      ) : tab === "backtest" ? (
        <PortfolioBacktestPanel isAdmin={isAdmin} onMessage={onMessage} />
      ) : tab === "live" ? (
        <PortfolioLivePanel isAdmin={isAdmin} onMessage={onMessage} onOpenSettings={onOpen ? () => onOpen("settings") : undefined} />
      ) : tab === "preview" ? (
        <PreviewPanel onMessage={onMessage} />
      ) : !overview ? (
        <p className="text-sm text-slate-500">Loading the portfolio desk…</p>
      ) : tab === "history" ? (
        <HistoryPanel books={overview.books} onMessage={onMessage} />
      ) : tab === "settings" ? (
        <>
          <h3 className="text-lg font-bold text-white">Real money, on Zerodha</h3>
          <PortfolioLivePanel part="settings" isAdmin={isAdmin} onMessage={onMessage} />
          <h3 className="pt-3 text-lg font-bold text-white">Paper books</h3>
          <SettingsTab overview={overview} isAdmin={isAdmin} onSaved={() => void load()} onMessage={onMessage} />
          <V3GSettingsCard isAdmin={isAdmin} onSaved={() => void load()} onMessage={onMessage} />
        </>
      ) : overview.books.length ? (
        overview.books.map((book) => <BookCard key={book.id} book={book} />)
      ) : (
        <p className="text-sm text-slate-500">
          No book yet. Switch the desk on in the Settings tab; each rule&apos;s book starts at the first session of the next month.
        </p>
      )}
    </section>
  );
}
