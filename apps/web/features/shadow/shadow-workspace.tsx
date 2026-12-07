"use client";

import { Activity, Ghost, Radio, RefreshCw, ShieldCheck } from "lucide-react";
import { useEffect, useState } from "react";

import { Paged } from "../../components/paged";
import { api, type ExecutionParityReport, type ShadowOrder, type ShadowSummary } from "../../components/api";
import { formatIstTimestamp, formatPrice, statusTone, titleCase } from "../../lib/formatting";
import { resolveScriptName } from "../../lib/instruments";

const empty: ShadowSummary = {
  intended_orders: 0,
  compared_orders: 0,
  awaiting_paper_fill: 0,
  average_price_delta: 0,
  broker_submissions: 0,
};

export function ShadowWorkspace() {
  const [summary, setSummary] = useState(empty);
  const [orders, setOrders] = useState<ShadowOrder[]>([]);
  const [parity, setParity] = useState<ExecutionParityReport | null>(null);
  const [loading, setLoading] = useState(true);

  const load = () => {
    setLoading(true);
    void api.executionParity().then(setParity).catch(() => setParity(null));
    void Promise.all([api.shadowSummary(), api.shadowOrders()])
      .then(([next, rows]) => {
        setSummary(next);
        setOrders(rows);
      })
      .finally(() => setLoading(false));
  };

  useEffect(load, []);

  return (
    <section className="space-y-6">
      <div className="page-toolbar">
        <div>
          <p className="eyebrow">Real inputs · zero submission</p>
          <h2 className="page-title">Shadow mode &amp; execution parity</h2>
          <p className="page-copy">
            Intended orders are observed from the paper OMS and compared against local simulated fills, live order-book
            spreads, Upstox Portfolio Streamer events, and historical matched fills. Broker submissions remain permanently zero.
          </p>
        </div>
        <button className="secondary-button" onClick={load}>
          <RefreshCw className={`h-4 w-4 ${loading ? "animate-spin" : ""}`} />
          Refresh
        </button>
      </div>

      <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
        <Metric label="Intended orders" value={summary.intended_orders} />
        <Metric label="Compared" value={summary.compared_orders} />
        <Metric label="Awaiting fill" value={summary.awaiting_paper_fill} />
        <Metric
          label="Broker submissions"
          value={summary.broker_submissions}
          tone="text-emerald-500 dark:text-emerald-300"
        />
      </div>

      {/* Part 6 Execution Microstructure, Portfolio Streamer & Parity Cards */}
      {parity && (
        <>
          <div className="grid gap-4 lg:grid-cols-3">
            {/* Portfolio Streamer */}
            <article className="panel p-5" data-testid="portfolio-streamer-card">
              <div className="flex items-center justify-between gap-2">
                <span className="flex items-center gap-2 text-sm font-semibold text-white">
                  <Radio className="h-4 w-4 text-emerald-400" />
                  Upstox Portfolio Streamer
                </span>
                <span className={`status-pill ${statusTone(parity.portfolio_streamer.status)}`}>
                  {titleCase(parity.portfolio_streamer.status)}
                </span>
              </div>
              <p className="mt-2 text-xs text-slate-400">{parity.portfolio_streamer.detail}</p>
              <div className="mt-4 grid grid-cols-3 gap-2 text-xs">
                <MiniStat label="Persisted" value={String(parity.portfolio_streamer.metrics.persisted ?? 0)} />
                <MiniStat label="Deduped" value={String(parity.portfolio_streamer.metrics.duplicates_dropped ?? 0)} />
                <MiniStat label="Out-of-order" value={String(parity.portfolio_streamer.metrics.out_of_order_dropped ?? 0)} />
              </div>
            </article>

            {/* Live Spreads & Depth Gates */}
            <article className="panel p-5" data-testid="live-spreads-card">
              <div className="flex items-center justify-between gap-2">
                <span className="flex items-center gap-2 text-sm font-semibold text-white">
                  <Activity className="h-4 w-4 text-emerald-400" />
                  Order-book spreads &amp; gates
                </span>
                <span className={`status-pill ${parity.live_spreads.available ? "status-good" : "status-muted"}`}>
                  {parity.live_spreads.available ? `${parity.live_spreads.instruments} live` : "Market closed"}
                </span>
              </div>
              <div className="mt-4 grid grid-cols-3 gap-2 text-xs">
                <MiniStat
                  label="Median spread"
                  value={parity.live_spreads.available && parity.live_spreads.median_spread_bps !== undefined ? `${parity.live_spreads.median_spread_bps} bps` : "—"}
                />
                <MiniStat
                  label="Spread gate"
                  value={parity.microstructure_gates.max_entry_spread_bps > 0 ? `≤ ${parity.microstructure_gates.max_entry_spread_bps} bps` : "Off"}
                />
                <MiniStat
                  label="Depth gate"
                  value={parity.microstructure_gates.min_orderbook_depth_multiple > 0 ? `≥ ${parity.microstructure_gates.min_orderbook_depth_multiple}x` : "Off"}
                />
              </div>
            </article>

            {/* Protective SL-M & Adaptive Limit-Chase Policy */}
            <article className="panel p-5" data-testid="protective-invariants-card">
              <div className="flex items-center justify-between gap-2">
                <span className="flex items-center gap-2 text-sm font-semibold text-white">
                  <ShieldCheck className="h-4 w-4 text-emerald-400" />
                  Execution safeguards
                </span>
                <span className="status-pill status-good">SL-M + No MKT Fallback</span>
              </div>
              <div className="mt-4 grid grid-cols-3 gap-2 text-xs">
                <MiniStat
                  label="Chase cap"
                  value={`${parity.adaptive_chase_policy.max_drift_bps} bps / ${parity.adaptive_chase_policy.max_drift_r}R`}
                />
                <MiniStat
                  label="Chase window"
                  value={`${parity.adaptive_chase_policy.max_chase_seconds}s (${parity.adaptive_chase_policy.max_reprices}x)`}
                />
                <MiniStat
                  label="SL-M band"
                  value={`${parity.protective_invariants.upstox_market_protection_percent}%`}
                />
              </div>
            </article>
          </div>

          {/* Paper vs Live Execution Parity Summary */}
          <article className="panel overflow-hidden" data-testid="execution-parity-table">
            <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-200 dark:border-slate-800 px-5 py-4">
              <div>
                <p className="eyebrow">Historical matched entries ({parity.parity_summary.matched_entries} signals)</p>
                <h3 className="font-semibold text-slate-900 dark:text-white">Paper vs. Live Implementation Shortfall</h3>
              </div>
              <div className="flex flex-wrap gap-3 text-xs font-mono text-slate-400">
                <span>
                  Live shortfall:{" "}
                  <strong className="text-slate-200">
                    {parity.parity_summary.avg_live_shortfall_bps !== null
                      ? `${parity.parity_summary.avg_live_shortfall_bps} bps`
                      : "—"}
                  </strong>
                </span>
                <span>
                  Paper shortfall:{" "}
                  <strong className="text-slate-200">
                    {parity.parity_summary.avg_paper_shortfall_bps !== null
                      ? `${parity.parity_summary.avg_paper_shortfall_bps} bps`
                      : "—"}
                  </strong>
                </span>
                <span>
                  Partial fills: <strong className="text-slate-200">{parity.parity_summary.partial_fills}</strong>
                </span>
              </div>
            </div>
            {parity.recent_matched.length > 0 ? (
              <div className="table-scroll">
                <table className="terminal-table w-full text-left text-xs">
                  <thead>
                    <tr>
                      <th className="py-3 pl-5 pr-3">Date / Share</th>
                      <th className="py-3 px-3">Strategy</th>
                      <th className="py-3 px-3 text-right">Signal</th>
                      <th className="py-3 px-3 text-right">Paper entry</th>
                      <th className="py-3 px-3 text-right">Live entry</th>
                      <th className="py-3 px-3 text-right">Live shortfall</th>
                      <th className="py-3 pl-3 pr-5 text-right">Live − Paper</th>
                    </tr>
                  </thead>
                  <tbody>
                    {parity.recent_matched.slice(0, 10).map((row) => (
                      <tr key={row.signal_id}>
                        <td className="py-2.5 pl-5 pr-3">
                          <strong className="text-slate-200">{row.script_name}</strong>
                          <span className="ml-2 font-mono text-[11px] text-slate-500">
                            {row.session_date} · {row.side}
                          </span>
                        </td>
                        <td className="py-2.5 px-3 font-mono text-[11px] text-slate-400">{row.strategy_version}</td>
                        <td className="py-2.5 px-3 text-right font-mono">₹{formatPrice(row.signal_price)}</td>
                        <td className="py-2.5 px-3 text-right font-mono">
                          {row.paper_entry_price !== null ? `₹${formatPrice(row.paper_entry_price)}` : "—"}
                        </td>
                        <td className="py-2.5 px-3 text-right font-mono">₹{formatPrice(row.live_entry_price)}</td>
                        <td className="py-2.5 px-3 text-right font-mono">{row.live_shortfall_bps.toFixed(1)} bps</td>
                        <td className="py-2.5 pl-3 pr-5 text-right font-mono">
                          {row.live_minus_paper_bps !== null ? `${row.live_minus_paper_bps.toFixed(1)} bps` : "—"}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : (
              <p className="p-5 text-xs text-slate-500">No matched live-and-paper entries recorded yet.</p>
            )}
          </article>
        </>
      )}

      <article className="panel overflow-hidden">
        <div className="flex items-center gap-3 border-b border-slate-200 dark:border-slate-800 px-5 py-4">
          <Ghost className="h-5 w-5 text-sky-500 dark:text-sky-300" />
          <div>
            <p className="eyebrow">Observed execution delta</p>
            <h3 className="font-semibold text-slate-900 dark:text-white">Shadow comparison ledger</h3>
          </div>
        </div>
        {orders.length ? (
          <Paged rows={orders}>
            {(visible) => (
              <div className="table-scroll">
                <table className="terminal-table">
                  <thead>
                    <tr>
                      <th>Script</th>
                      <th>Instrument</th>
                      <th>Intended</th>
                      <th>Paper fill</th>
                      <th>Delta</th>
                      <th>Status</th>
                      <th>Observed</th>
                    </tr>
                  </thead>
                  <tbody>
                    {visible.map((item) => {
                      const script = resolveScriptName(item.instrument_token);
                      return (
                        <tr key={item.id}>
                          <td>
                            <span className="inline-block rounded bg-emerald-500/15 px-2.5 py-0.5 text-xs font-bold text-emerald-600 dark:text-emerald-300 border border-emerald-500/30">
                              {script}
                            </span>
                          </td>
                          <td>
                            <strong className="block font-mono text-slate-900 dark:text-slate-100">
                              {item.instrument_token}
                            </strong>
                            <span className="text-[11px] opacity-75">
                              {item.side} · {item.intended_quantity}
                            </span>
                          </td>
                          <td className="numeric">₹{formatPrice(item.intended_price)}</td>
                          <td className="numeric">
                            {item.paper_fill_price === null ? "—" : `₹${formatPrice(item.paper_fill_price)}`}
                          </td>
                          <td className="numeric">
                            {item.price_delta === null ? "—" : `₹${formatPrice(item.price_delta)}`}
                          </td>
                          <td>
                            <span className="status-pill status-watch">
                              {titleCase(item.comparison_status)}
                            </span>
                          </td>
                          <td className="muted-cell">{formatIstTimestamp(item.observed_at)}</td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )}
          </Paged>
        ) : (
          <div className="empty-inset m-5 p-8 text-center text-sm text-slate-500 dark:text-slate-400">
            Shadow records appear automatically from real scanner inputs after the paper OMS queues an entry.
          </div>
        )}
      </article>
    </section>
  );
}

function Metric({
  label,
  value,
  tone = "text-slate-900 dark:text-white",
}: {
  label: string;
  value: number;
  tone?: string;
}) {
  return (
    <article className="glass-inset rounded-md p-4">
      <p className="eyebrow">{label}</p>
      <p className={`mt-2 numeric text-2xl font-semibold ${tone}`}>{value}</p>
    </article>
  );
}

function MiniStat({ label, value }: { label: string; value: string }) {
  return (
    <div className="glass-inset rounded p-2.5">
      <p className="text-[10px] font-bold uppercase tracking-[.1em] text-slate-500">{label}</p>
      <p className="mt-1 font-mono text-xs font-semibold text-white">{value}</p>
    </div>
  );
}
