"use client";

import { ChevronDown, ChevronRight, Scale, ShieldAlert } from "lucide-react";
import { useEffect, useState } from "react";

import { api, type GovernanceLedger, type GovernanceStrategyRow, type StrategyGovernance } from "../../components/api";

function governanceTone(status: GovernanceStrategyRow["governance_status"]): string {
  switch (status) {
    case "PAPER ACTIVE":
      return "status-good";
    case "RESEARCH":
      return "status-watch";
    case "VALIDATION REQUIRED":
      return "status-watch";
    case "SUSPENDED":
      return "status-bad";
  }
}

function fmtInr(value: number, signed = false): string {
  const abs = Math.abs(value).toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  if (!signed) return `₹${abs}`;
  if (value > 0) return `+₹${abs}`;
  if (value < 0) return `-₹${abs}`;
  return `₹0.00`;
}

function LedgerCell({ ledger, target, desk }: { ledger: GovernanceLedger; target?: number; desk?: string }) {
  if (ledger.trades === 0 && ledger.voided_trades === 0) {
    return <span className="text-xs text-slate-500">0 trades</span>;
  }
  const unit = desk === "portfolio" ? "mo" : "tr";
  return (
    <div className="space-y-0.5 text-xs">
      <div className="font-mono text-slate-200">
        {ledger.closed_trades}
        {target ? `/${target} ${unit}` : ` ${unit}`}
        {ledger.open_trades > 0 && <span className="text-slate-400"> ({ledger.open_trades} open)</span>}
      </div>
      {ledger.closed_trades > 0 && (
        <>
          <div className={`font-mono font-semibold ${ledger.net_pnl >= 0 ? "text-emerald-300" : "text-rose-300"}`}>
            Net {fmtInr(ledger.net_pnl, true)}
            {ledger.average_r !== null && ` (${ledger.average_r >= 0 ? "+" : ""}${ledger.average_r.toFixed(2)}R)`}
          </div>
          <div className="font-mono text-[11px] text-slate-400">
            Gross {fmtInr(ledger.gross_pnl, true)} · Fees {fmtInr(ledger.charges)}
            {ledger.win_rate_percent !== null && ` · ${ledger.win_rate_percent.toFixed(1)}% W`}
          </div>
        </>
      )}
      {ledger.voided_trades > 0 && (
        <div className="text-[11px] text-amber-300/90">
          {ledger.voided_trades} voided split artifact excluded
        </div>
      )}
    </div>
  );
}

export function GovernanceMatrix({ refreshKey }: { refreshKey?: unknown }) {
  const [data, setData] = useState<StrategyGovernance | null>(null);
  const [showScaling, setShowScaling] = useState(false);

  useEffect(() => {
    void api.strategyGovernance().then(setData).catch(() => setData(null));
  }, [refreshKey]);

  if (!data) return null;

  return (
    <section className="mt-6 space-y-4" data-testid="strategy-governance-matrix">
      {/* Honesty & Live-Lock Banner */}
      <article className="panel overflow-hidden">
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-800 px-5 py-4">
          <div className="flex items-start gap-3">
            <ShieldAlert className="mt-0.5 h-5 w-5 shrink-0 text-amber-400" />
            <div>
              <p className="eyebrow">Strategy Audit &amp; Lifecycle Governance (Part 4 / 13)</p>
              <h3 className="font-semibold text-white">Backtest vs. Holdout vs. Forward Paper vs. Actual Live</h3>
              <p className="mt-1 text-xs text-slate-400">
                Historical backtests, sealed holdouts, forward paper runs, and actual live executions are strictly
                separated. Simulated or backtest P&amp;L is never displayed as live profitability.
              </p>
            </div>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <span className={`status-pill ${data.live_trading_locked_off ? "status-watch" : "status-bad"}`}>
              {data.live_trading_locked_off ? "LIVE DISABLED" : "LIVE ARMED"}
            </span>
            <span className="status-pill status-muted">
              Cost gate: {data.max_cost_to_risk_percent > 0 ? `≤ ${data.max_cost_to_risk_percent}% of 1R` : "Off"}
            </span>
          </div>
        </div>

        <div className="table-scroll">
          <table className="terminal-table w-full text-left text-xs">
            <thead>
              <tr>
                <th className="py-3 pl-5 pr-4">Strategy &amp; Status</th>
                <th className="py-3 px-4">Backtest Selection</th>
                <th className="py-3 px-4">Sealed Holdout</th>
                <th className="py-3 px-4">Forward Paper (Simulated)</th>
                <th className="py-3 pl-4 pr-5">Actual Live (Real Money)</th>
              </tr>
            </thead>
            <tbody>
              {data.strategies.map((row) => (
                <tr key={`${row.desk}-${row.id}`}>
                  <td className="py-3.5 pl-5 pr-4 align-top">
                    <strong className="block text-slate-100">{row.name}</strong>
                    <span className="block font-mono text-[11px] text-slate-500">
                      {row.desk.toUpperCase()} · {row.family} · {row.runtime_mode}
                    </span>
                    <div className="mt-1.5 flex flex-wrap gap-1.5">
                      <span className={`status-pill ${governanceTone(row.governance_status)}`}>
                        {row.governance_status}
                      </span>
                      <span className="status-pill status-muted">{row.live_status}</span>
                      {row.validation_required && row.governance_status !== "VALIDATION REQUIRED" && (
                        <span className="status-pill status-watch">VALIDATION REQUIRED</span>
                      )}
                    </div>
                  </td>
                  <td className="max-w-[260px] py-3.5 px-4 align-top">
                    {row.study_verdict && (
                      <span
                        className={`mb-1 inline-block rounded px-1.5 py-0.5 text-[10px] font-bold ${
                          row.study_verdict === "PASS" || row.study_verdict === "CONSISTENT"
                            ? "bg-emerald-500/15 text-emerald-300"
                            : row.study_verdict === "FAIL"
                            ? "bg-rose-500/15 text-rose-300"
                            : "bg-amber-500/15 text-amber-300"
                        }`}
                      >
                        {row.study_verdict}
                      </span>
                    )}
                    <p className="leading-5 text-slate-300">{row.selection_summary}</p>
                  </td>
                  <td className="max-w-[240px] py-3.5 px-4 align-top">
                    <span className="mb-1 inline-block font-mono text-[10px] uppercase tracking-wider text-slate-500">
                      holdout: {row.holdout_status}
                    </span>
                    <p className="leading-5 text-slate-300">{row.holdout_summary}</p>
                    <p className="mt-1 text-[11px] text-slate-500">{row.rationale}</p>
                  </td>
                  <td className="py-3.5 px-4 align-top">
                    <LedgerCell ledger={row.forward_paper} target={row.forward_target_trades} desk={row.desk} />
                  </td>
                  <td className="py-3.5 pl-4 pr-5 align-top">
                    <LedgerCell ledger={row.actual_live} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </article>

      {/* Part 12 Capital & Risk Cost-Drag Scaling Matrix */}
      <article className="panel overflow-hidden">
        <button
          type="button"
          className="flex w-full items-center justify-between px-5 py-3.5 text-left hover:bg-slate-800/30"
          onClick={() => setShowScaling((v) => !v)}
        >
          <span className="flex items-center gap-2 text-sm font-semibold text-white">
            <Scale className="h-4 w-4 text-emerald-400" />
            Capital &amp; risk cost-drag scaling (₹50k → ₹5L · 0.25% vs. 0.50% risk)
          </span>
          {showScaling ? (
            <ChevronDown className="h-4 w-4 text-slate-400" />
          ) : (
            <ChevronRight className="h-4 w-4 text-slate-400" />
          )}
        </button>
        {showScaling && (
          <div className="border-t border-slate-800 p-5 space-y-4">
            <p className="text-xs text-slate-400">
              Intraday rate card: {data.capital_scaling.intraday_rate_card.brokerage_percent}% capped at ₹
              {data.capital_scaling.intraday_rate_card.brokerage_cap_inr}/order +{" "}
              {data.capital_scaling.intraday_rate_card.slippage_bps_per_side} bps slippage per side. Below ₹66,667
              notional, friction scales strictly with stop tightness; above ₹66,667, the ₹20/order brokerage cap
              compresses cost drag.
            </p>
            <div className="table-scroll">
              <table className="terminal-table w-full text-right text-xs">
                <thead>
                  <tr>
                    <th className="py-2.5 pl-4 pr-3 text-left">Capital</th>
                    <th className="py-2.5 px-3">Risk %</th>
                    <th className="py-2.5 px-3">1R (₹)</th>
                    <th className="py-2.5 px-3">Stop %</th>
                    <th className="py-2.5 px-3">Notional</th>
                    <th className="py-2.5 px-3">Charges + Slip</th>
                    <th className="py-2.5 px-3">Cost % of 1R</th>
                    <th className="py-2.5 pl-3 pr-4 text-left">12% Gate</th>
                  </tr>
                </thead>
                <tbody>
                  {data.capital_scaling.intraday.map((r) => (
                    <tr key={`${r.capital}-${r.risk_percent}-${r.stop_percent}`}>
                      <td className="py-2 pl-4 pr-3 text-left font-mono text-slate-200">
                        ₹{r.capital.toLocaleString("en-IN")}
                      </td>
                      <td className="py-2 px-3 font-mono">{r.risk_percent.toFixed(2)}%</td>
                      <td className="py-2 px-3 font-mono">₹{r.risk_inr.toLocaleString("en-IN")}</td>
                      <td className="py-2 px-3 font-mono">{r.stop_percent.toFixed(1)}%</td>
                      <td className="py-2 px-3 font-mono">₹{r.notional_inr.toLocaleString("en-IN")}</td>
                      <td className="py-2 px-3 font-mono">{fmtInr(r.total_cost_inr)}</td>
                      <td
                        className={`py-2 px-3 font-mono font-semibold ${
                          r.passes_12pct_gate ? "text-emerald-300" : "text-rose-300"
                        }`}
                      >
                        {r.cost_to_risk_percent.toFixed(1)}%
                      </td>
                      <td className="py-2 pl-3 pr-4 text-left">
                        <span className={`status-pill ${r.passes_12pct_gate ? "status-good" : "status-bad"}`}>
                          {r.passes_12pct_gate ? "PASS" : "BLOCK"}
                        </span>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        )}
      </article>
    </section>
  );
}
