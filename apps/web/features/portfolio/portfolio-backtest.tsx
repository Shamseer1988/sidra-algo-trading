"use client";

import { FlaskConical, Play, RefreshCw } from "lucide-react";
import { useCallback, useEffect, useState } from "react";

import { api, type PortfolioBacktestResult, type PortfolioBacktestRun, type PortfolioBacktests } from "../../components/api";
import { DrawdownChart, GrowthChart } from "./portfolio-pro";

const rupees = (value: number | null | undefined) =>
  value === null || value === undefined ? "—" : `₹${Math.round(value).toLocaleString("en-IN")}`;
const pct = (value: number | null | undefined, signed = false) =>
  value === null || value === undefined ? "—" : `${signed && value > 0 ? "+" : ""}${value.toFixed(2)}%`;

const POLL_MS = 10_000;

function Metric({ label, value, sub }: { label: string; value: string; sub?: string }) {
  return (
    <div className="rounded-md border border-slate-800 p-3">
      <p className="text-xs uppercase tracking-wide text-slate-500">{label}</p>
      <p className="mt-1 text-lg font-semibold text-slate-100">{value}</p>
      {sub ? <p className="text-xs text-slate-500">{sub}</p> : null}
    </div>
  );
}

function ResultView({ result }: { result: PortfolioBacktestResult }) {
  const p = result.portfolio;
  const n = result.nifty;
  return (
    <div className="space-y-4" data-testid="backtest-result">
      <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
        <Metric label="CAGR (after tax)" value={pct(p.cagr_pct)} sub={`NIFTY ${pct(n.cagr_pct)} · excess ${pct(result.excess_cagr_pct, true)}`} />
        <Metric label="Max drawdown" value={p.max_dd_pct === null || p.max_dd_pct === undefined ? "—" : `-${p.max_dd_pct.toFixed(1)}%`} sub={`NIFTY -${(n.max_dd_pct ?? 0).toFixed(1)}%`} />
        <Metric label="Sharpe" value={p.sharpe === null || p.sharpe === undefined ? "—" : p.sharpe.toFixed(2)} sub={`Sortino ${p.sortino?.toFixed(2) ?? "—"} · vol ${pct(p.ann_vol_pct)}`} />
        <Metric label="Final value" value={rupees(result.final_value)} sub={`Put in ${rupees(result.contributed)} · fees ${rupees(result.fees)} · tax ${rupees(result.tax)}`} />
      </div>
      <div className="panel rounded-md p-4">
        <p className="eyebrow">Growth of 100 — rule (solid) vs NIFTY (dashed), {result.first_month} to {result.last_month}</p>
        <GrowthChart points={result.curve} />
      </div>
      <div className="panel rounded-md p-4">
        <p className="eyebrow">Drawdown from the previous peak</p>
        <DrawdownChart points={result.curve} />
      </div>
      <div className="panel overflow-x-auto rounded-md p-4">
        <p className="eyebrow">Calendar years</p>
        <table className="mt-2 w-full text-sm" data-testid="backtest-years">
          <thead className="text-left text-xs uppercase text-slate-500">
            <tr>
              <th className="py-1">Year</th>
              <th className="py-1 text-right">Months</th>
              <th className="py-1 text-right">Rule</th>
              <th className="py-1 text-right">NIFTY</th>
              <th className="py-1 text-right">Excess</th>
            </tr>
          </thead>
          <tbody>
            {result.years.map((row) => (
              <tr key={row.year} className="border-t border-slate-800">
                <td className="py-1">{row.year}</td>
                <td className="py-1 text-right">{row.months}</td>
                <td className="py-1 text-right">{pct(row.return_pct)}</td>
                <td className="py-1 text-right">{pct(row.nifty_pct)}</td>
                <td className={`py-1 text-right ${row.excess_pct >= 0 ? "text-emerald-300" : "text-rose-300"}`}>{pct(row.excess_pct, true)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="text-xs text-slate-500">{result.note}</p>
    </div>
  );
}

export function PortfolioBacktestPanel({ isAdmin, onMessage }: { isAdmin: boolean; onMessage: (m: string) => void }) {
  const [data, setData] = useState<PortfolioBacktests | null>(null);
  const [variant, setVariant] = useState("V3_SHARPE_MOM20");
  const [start, setStart] = useState("2010-01-01");
  const [end, setEnd] = useState("");
  const [capital, setCapital] = useState(100000);
  const [sip, setSip] = useState(100000);
  const [busy, setBusy] = useState(false);
  const [shown, setShown] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      const next = await api.portfolioBacktests();
      setData(next);
      setEnd((current) => current || next.today);
    } catch (error) {
      onMessage(error instanceof Error ? error.message : "Could not load the backtests");
    }
  }, [onMessage]);
  useEffect(() => {
    void load();
  }, [load]);

  const active = data?.runs.some((run) => run.status === "queued" || run.status === "running") ?? false;
  useEffect(() => {
    if (!active) return;
    const timer = window.setInterval(() => void load(), POLL_MS);
    return () => window.clearInterval(timer);
  }, [active, load]);

  async function run() {
    setBusy(true);
    try {
      const next = await api.runPortfolioBacktest({ variant, start_date: start, end_date: end, initial_capital: capital, monthly_sip: sip });
      setData(next);
      setShown(null);
      onMessage("Backtest queued for the research VM");
    } catch (error) {
      onMessage(error instanceof Error ? error.message : "Could not queue the backtest");
    } finally {
      setBusy(false);
    }
  }

  if (!data) return <p className="text-sm text-slate-500">Loading backtests…</p>;
  const done = data.runs.filter((r) => r.status === "done" && r.result);
  const selected: PortfolioBacktestRun | undefined = data.runs.find((r) => r.id === shown) ?? done[0];
  const latest = data.runs[0];

  return (
    <div className="space-y-5" data-testid="portfolio-backtest">
      <div className="panel space-y-3 rounded-md p-4">
        <h3 className="flex items-center gap-2 text-base font-semibold">
          <FlaskConical className="h-4 w-4" />
          Backtest a monthly rule
        </h3>
        <p className="text-sm text-slate-400">
          Runs on the research VM over survivorship-free NSE data from 2010 (delisted shares included). Research only: nothing here touches the live desk, a setting or a broker.
        </p>
        <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-5">
          <label className="text-sm">
            Rule
            <select className="field-input mt-1" data-testid="backtest-rule" value={variant} disabled={!isAdmin} onChange={(e) => setVariant(e.target.value)}>
              {data.variants.map((v) => (
                <option key={v.id} value={v.id}>
                  {v.id === "V3_SHARPE_MOM20" ? "★ " : ""}
                  {v.name} ({v.id.split("_")[0]})
                </option>
              ))}
            </select>
          </label>
          <label className="text-sm">
            From
            <input className="field-input mt-1" type="date" min={data.earliest} max={data.today} value={start} disabled={!isAdmin} onChange={(e) => setStart(e.target.value)} />
          </label>
          <label className="text-sm">
            To
            <input className="field-input mt-1" type="date" min={data.earliest} max={data.today} value={end} disabled={!isAdmin} onChange={(e) => setEnd(e.target.value)} />
          </label>
          <label className="text-sm">
            Starting capital (₹)
            <input className="field-input mt-1" type="number" min={10000} value={capital} disabled={!isAdmin} onChange={(e) => setCapital(Number(e.target.value))} />
          </label>
          <label className="text-sm">
            Monthly SIP (₹)
            <input className="field-input mt-1" data-testid="backtest-sip" type="number" min={0} value={sip} disabled={!isAdmin} onChange={(e) => setSip(Number(e.target.value))} />
          </label>
        </div>
        <div className="flex flex-wrap items-center gap-3">
          <button className="primary-button" disabled={!isAdmin || busy || active || !start || !end} onClick={() => void run()}>
            <Play className="h-4 w-4" />
            Run backtest
          </button>
          <button className="secondary-button" onClick={() => void load()}>
            <RefreshCw className="h-4 w-4" />
            Refresh
          </button>
          <span className="text-xs text-slate-500" data-testid="backtest-hint">
            {!isAdmin
              ? "Only an administrator can run a backtest."
              : active
                ? "A backtest is queued or running; this page refreshes every 10 seconds."
                : data.research_window_open
                  ? "Starts within a minute and takes about 2-4 minutes."
                  : "Queued runs start after 3:40 PM IST: research never runs in market hours."}
          </span>
        </div>
        {latest && latest.status !== "done" ? (
          <p className={`text-sm ${latest.status === "failed" ? "text-rose-300" : "text-amber-200"}`} data-testid="backtest-status">
            {latest.params.variant}: {latest.detail}
          </p>
        ) : null}
      </div>

      {data.runs.length ? (
        <div className="panel overflow-x-auto rounded-md p-4">
          <p className="eyebrow">Runs (newest first)</p>
          <table className="mt-2 w-full text-sm" data-testid="backtest-runs">
            <thead className="text-left text-xs uppercase text-slate-500">
              <tr>
                <th className="py-1">Rule</th>
                <th className="py-1">Period</th>
                <th className="py-1 text-right">Capital / SIP</th>
                <th className="py-1 text-right">CAGR</th>
                <th className="py-1 text-right">NIFTY</th>
                <th className="py-1 text-right">Max DD</th>
                <th className="py-1">Status</th>
              </tr>
            </thead>
            <tbody>
              {data.runs.map((r) => (
                <tr
                  key={r.id}
                  className={`cursor-pointer border-t border-slate-800 ${selected?.id === r.id ? "bg-slate-800/50" : ""}`}
                  onClick={() => r.result && setShown(r.id)}
                >
                  <td className="py-1">{r.params.variant}</td>
                  <td className="py-1">
                    {r.params.start_date} → {r.params.end_date}
                  </td>
                  <td className="py-1 text-right">
                    {rupees(r.params.initial_capital)} / {rupees(r.params.monthly_sip)}
                  </td>
                  <td className="py-1 text-right">{pct(r.result?.portfolio.cagr_pct)}</td>
                  <td className="py-1 text-right">{pct(r.result?.nifty.cagr_pct)}</td>
                  <td className="py-1 text-right">{r.result?.portfolio.max_dd_pct === undefined || r.result?.portfolio.max_dd_pct === null ? "—" : `-${r.result.portfolio.max_dd_pct.toFixed(1)}%`}</td>
                  <td className="py-1">{r.status}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <p className="text-sm text-slate-500">No backtests yet. Choose a rule and press Run backtest.</p>
      )}

      {selected?.result ? <ResultView result={selected.result} /> : null}
    </div>
  );
}
