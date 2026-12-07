"use client";

import {
  CalendarDays,
  RefreshCw,
  Search,
  ShieldAlert,
  ShieldCheck,
} from "lucide-react";
import { useMemo, useState } from "react";

import { Pager } from "../../components/paged";
import type { DataQuality, DayType, MarketRegime, MarketSession, Overview, ScannerStatus } from "../../components/api";
import { formatIstTimestamp, statusTone, titleCase } from "../../lib/formatting";
import { resolveScriptName } from "../../lib/instruments";

export function MarketPanel({
  session,
  quality,
  overview,
  scanner,
  regime,
  dayType,
  onRefresh,
}: {
  session: MarketSession | null;
  quality: DataQuality[];
  overview: Overview;
  scanner: ScannerStatus;
  regime?: MarketRegime | null;
  dayType?: DayType | null;
  onRefresh: () => void;
}) {
  const [query, setQuery] = useState("");
  const [pageSize, setPageSize] = useState(10);
  const [page, setPage] = useState(1);

  const qualityGood = quality.filter((item) => item.allows_signals).length;
  const qualitySummary = useMemo(() => {
    let good = 0;
    let degraded = 0;
    let stale = 0;
    let invalid = 0;
    let noTrade = 0;
    let missing = 0;
    let synthetic = 0;
    let staleMin = 0;
    let invalidBars = 0;
    for (const item of quality) {
      if (item.state === "GOOD") good += 1;
      else if (item.state === "DEGRADED") degraded += 1;
      else if (item.state === "STALE") stale += 1;
      else if (item.state === "INVALID") invalid += 1;
      noTrade += item.no_trade_minutes ?? 0;
      missing += item.missing_data_minutes ?? 0;
      synthetic += item.synthetic_candles ?? 0;
      staleMin += item.stale_feed_minutes ?? 0;
      invalidBars += item.invalid_candles ?? 0;
    }
    return { good, degraded, stale, invalid, noTrade, missing, synthetic, staleMin, invalidBars };
  }, [quality]);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return quality;
    return quality.filter((item) => {
      const script = (item.script_name || resolveScriptName(item.instrument_token)).toLowerCase();
      const token = item.instrument_token.toLowerCase();
      const state = item.state.toLowerCase();
      const reason = item.reason.toLowerCase();
      return (
        script.includes(q) ||
        token.includes(q) ||
        state.includes(q) ||
        reason.includes(q)
      );
    });
  }, [quality, query]);

  const totalPages = Math.max(1, Math.ceil(filtered.length / pageSize));
  const currentPage = Math.min(page, totalPages);
  const paginated = useMemo(() => {
    const start = (currentPage - 1) * pageSize;
    return filtered.slice(start, start + pageSize);
  }, [filtered, currentPage, pageSize]);

  return (
    <section className="space-y-6">
      <div className="page-toolbar">
        <div>
          <p className="eyebrow">Market intelligence</p>
          <h2 className="page-title">Market and data feed</h2>
          <p className="page-copy">
            Session status and real-time market data feed quality for tracked instruments.
          </p>
        </div>
        <button className="secondary-button" onClick={onRefresh}>
          <RefreshCw className="h-4 w-4" />
          Refresh market state
        </button>
      </div>

      <DayTypeCard dayType={dayType ?? null} />
      {regime?.available && <MarketRegimeCard regime={regime} />}

      <div className="grid gap-4 lg:grid-cols-[.85fr_1.15fr]">
        <article className="panel p-5 sm:p-6">
          <div className="flex items-start justify-between gap-3">
            <div>
              <p className="eyebrow">NSE session</p>
              <h3 className="mt-1 text-lg font-semibold">
                {session ? titleCase(session.phase) : "Awaiting backend state"}
              </h3>
            </div>
            <CalendarDays className="h-5 w-5 text-emerald-500 dark:text-emerald-400" />
          </div>
          {session ? (
            <dl className="data-list mt-5">
              <div>
                <dt>Trading day</dt>
                <dd>{session.trading_day ? "Yes" : "No"}</dd>
              </div>
              <div>
                <dt>Session date</dt>
                <dd>{session.session_date ?? "—"}</dd>
              </div>
              <div>
                <dt>Regular session</dt>
                <dd>
                  {session.regular_open && session.regular_close
                    ? `${session.regular_open}–${session.regular_close} IST`
                    : "Not scheduled"}
                </dd>
              </div>
              <div>
                <dt>Evaluated at</dt>
                <dd className="numeric">{formatIstTimestamp(session.local_timestamp)}</dd>
              </div>
            </dl>
          ) : (
            <p className="empty-inset mt-5">
              The market calendar endpoint is not yet available from this environment. Core scanner operations remain unaffected.
            </p>
          )}
          <p className="mt-5 text-sm leading-6 text-slate-500 dark:text-slate-400">
            {session?.reason ?? "Session details will appear after the next successful backend refresh."}
          </p>
        </article>

        <article className="panel p-5 sm:p-6">
          <div className="flex items-start justify-between gap-3">
            <div>
              <p className="eyebrow">Ingestion status</p>
              <h3 className="mt-1 text-lg font-semibold">
                {titleCase(overview.market_data.status)}
              </h3>
            </div>
            <span className={`status-pill ${statusTone(overview.market_data.status)}`}>
              {titleCase(overview.market_data.status)}
            </span>
          </div>
          <p className="mt-4 text-sm leading-6 text-slate-500 dark:text-slate-400">{overview.market_data.detail}</p>
          <div className="mt-5 grid gap-3 sm:grid-cols-3">
            <Metric label="Scanner" value={titleCase(scanner.status)} />
            <Metric label="Tracked instruments" value={String(quality.length)} />
            <Metric label="Signal eligible" value={String(qualityGood)} />
          </div>
        </article>
      </div>

      {/* Aggregate Data Quality Summary Strip (Part 8 & Part 13) */}
      <article className="panel p-4 sm:p-5" data-testid="data-quality-summary-strip">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <p className="eyebrow">Data quality telemetry</p>
            <h3 className="text-sm font-semibold">Aggregate Feed Integrity Across {quality.length} Shares</h3>
          </div>
          <div className="flex flex-wrap gap-2 text-xs">
            <span className="status-pill status-good">GOOD {qualitySummary.good}</span>
            <span className="status-pill status-watch">DEGRADED {qualitySummary.degraded}</span>
            <span className="status-pill status-bad">STALE {qualitySummary.stale}</span>
            <span className="status-pill status-bad">INVALID {qualitySummary.invalid}</span>
          </div>
        </div>
        <div className="mt-4 grid gap-3 sm:grid-cols-5">
          <Metric label="No-trade min" value={qualitySummary.noTrade.toLocaleString("en-IN")} />
          <Metric label="Synthetic bars" value={qualitySummary.synthetic.toLocaleString("en-IN")} />
          <Metric label="Missing data min" value={qualitySummary.missing.toLocaleString("en-IN")} />
          <Metric label="Stale feed min" value={qualitySummary.staleMin.toLocaleString("en-IN")} />
          <Metric label="Invalid candles" value={qualitySummary.invalidBars.toLocaleString("en-IN")} />
        </div>
      </article>

      {/* Premium Theme-Adaptive Instrument Table */}
      <section className="panel overflow-hidden">
        {/* Table Header Controls */}
        <div className="flex flex-col gap-4 border-b border-slate-700/40 dark:border-slate-800/80 p-5 sm:flex-row sm:items-center sm:justify-between">
          <div>
            <p className="eyebrow">Instrument Readiness & Quality</p>
            <h3 className="mt-1 text-base font-semibold">
              Tracked Securities ({filtered.length} instruments)
            </h3>
          </div>

          <div className="flex flex-wrap items-center gap-3">
            {/* Live Search */}
            <div className="relative min-w-[220px]">
              <Search className="absolute left-3 top-2.5 h-4 w-4 text-slate-400" />
              <input
                type="text"
                value={query}
                onChange={(e) => {
                  setQuery(e.target.value);
                  setPage(1);
                }}
                placeholder="Search symbol, code..."
                className="field-input w-full pl-9 pr-3 text-xs"
              />
            </div>
          </div>
        </div>

        {/* Table with Vertical & Horizontal Scrolling and Sticky Header */}
        {filtered.length ? (
          <div className="table-scroll">
            <table className="terminal-table w-full text-left text-xs">
              <thead>
                <tr>
                  <th className="py-3.5 pl-5 pr-4">Share</th>
                  <th className="py-3.5 px-4">Code and note</th>
                  <th className="py-3.5 px-4">Data</th>
                  <th className="py-3.5 px-4 text-right">1-min candles</th>
                  <th className="py-3.5 px-4 text-right">Ticks</th>
                  <th className="py-3.5 px-4 text-right">Delay</th>
                  <th className="py-3.5 pl-4 pr-5">May signal?</th>
                </tr>
              </thead>
              <tbody>
                {paginated.map((item) => {
                  const script = (item.script_name || resolveScriptName(item.instrument_token));
                  return (
                    <tr key={item.instrument_token}>
                      {/* Script Name */}
                      <td className="py-3.5 pl-5 pr-4">
                        <span className="inline-block rounded bg-emerald-500/15 px-2.5 py-1 text-xs font-bold text-emerald-600 dark:text-emerald-300 border border-emerald-500/30">
                          {script}
                        </span>
                      </td>

                      {/* Instrument Code */}
                      <td className="py-3.5 px-4">
                        <strong className="block font-mono">{item.instrument_token}</strong>
                        <span className="block text-[11px] opacity-80">{item.reason}</span>
                      </td>

                      {/* Quality State */}
                      <td className="py-3.5 px-4">
                        <span className={`status-pill ${statusTone(item.state)}`}>
                          {item.state}
                        </span>
                      </td>

                      {/* Bars */}
                      <td className="py-3.5 px-4 text-right font-mono">
                        {item.received_bars} / {item.expected_bars}
                      </td>

                      {/* Ticks */}
                      <td className="py-3.5 px-4 text-right font-mono">
                        {item.received_ticks.toLocaleString("en-IN")}
                      </td>

                      {/* Latency */}
                      <td className="py-3.5 px-4 text-right font-mono">
                        <span
                          className={
                            item.average_latency_ms > 2000
                              ? "text-rose-600 dark:text-rose-400 font-semibold"
                              : item.average_latency_ms > 500
                              ? "text-amber-600 dark:text-amber-400 font-semibold"
                              : "text-emerald-600 dark:text-emerald-400 font-semibold"
                          }
                        >
                          {item.average_latency_ms.toFixed(0)} ms
                        </span>
                      </td>

                      {/* Signal Gate */}
                      <td className="py-3.5 pl-4 pr-5">
                        {item.allows_signals ? (
                          <span className="inline-flex items-center gap-1.5 font-medium text-emerald-600 dark:text-emerald-300">
                            <ShieldCheck className="h-4 w-4 text-emerald-500 dark:text-emerald-400" />
                            Eligible
                          </span>
                        ) : (
                          <span className="inline-flex items-center gap-1.5 font-medium text-rose-600 dark:text-rose-400">
                            <ShieldAlert className="h-4 w-4 text-rose-500 dark:text-rose-400" />
                            Blocked
                          </span>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        ) : (
          <div className="empty-inset m-6 text-sm">
            {query
              ? `No instruments match the search filter "${query}".`
              : "No instrument quality records have been reported. This is normal before the scanner processes the first market ticks."}
          </div>
        )}

        <Pager
          total={filtered.length}
          page={currentPage}
          size={pageSize}
          onPage={setPage}
          onSize={(size) => {
            setPageSize(size);
            setPage(1);
          }}
          label="shares"
        />
      </section>
    </section>
  );
}

function Metric({ label, value }: { label: string; value: string }) {
  return (
    <div className="glass-inset rounded-md p-3">
      <p className="text-[10px] font-bold uppercase tracking-[.14em] text-slate-500 dark:text-slate-400">{label}</p>
      <p className="mt-2 text-base font-semibold">{value}</p>
    </div>
  );
}

function MarketRegimeCard({ regime }: { regime: MarketRegime }) {
  const tone =
    regime.regime === "RISK_ON" ? "status-good" : regime.regime === "RISK_OFF" ? "status-bad" : "status-watch";
  const vix = regime.vix as { level?: number; state?: string } | null;
  const breadth = regime.breadth as { ratio?: number; state?: string } | null;
  return (
    <article className="panel p-5 sm:p-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <p className="eyebrow">Market regime</p>
          <div className="mt-1 flex items-center gap-2">
            <span className={`status-pill ${tone}`}>{(regime.regime ?? "NEUTRAL").replace("_", " ")}</span>
            <span className="text-sm text-slate-500 dark:text-slate-400">{regime.reason}</span>
          </div>
        </div>
        {!regime.enabled && (
          <span className="text-[11px] font-semibold uppercase tracking-[.14em] text-slate-500">Advisory only</span>
        )}
      </div>
      <div className="mt-5 grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
        <Metric label="Risk score" value={`${regime.score?.toFixed(0) ?? "—"} / 100`} />
        <Metric
          label="Allowed sides"
          value={
            regime.allow_long && regime.allow_short
              ? "Long + Short"
              : regime.allow_long
                ? "Long only"
                : regime.allow_short
                  ? "Short only"
                  : "Stand aside"
          }
        />
        <Metric
          label="Size multiplier"
          value={regime.size_multiplier != null ? `${regime.size_multiplier.toFixed(2)}x` : "—"}
        />
        <Metric
          label="India VIX"
          value={vix?.level != null ? `${vix.level.toFixed(2)} · ${vix.state ?? ""}` : "Not streamed"}
        />
        <Metric
          label="Breadth (above VWAP)"
          value={breadth?.ratio != null ? `${(breadth.ratio * 100).toFixed(0)}% · ${breadth.state ?? ""}` : "—"}
        />
      </div>
    </article>
  );
}

const DAY_TYPE_LABELS: Record<string, string> = {
  TREND_UP: "Trend up",
  TREND_DOWN: "Trend down",
  RANGE: "Range",
  VOLATILE: "Volatile – stand aside",
  UNDECIDED: "Undecided",
};

function DayTypeCard({ dayType }: { dayType: DayType | null }) {
  if (!dayType?.available) {
    return (
      <article className="panel p-5 sm:p-6">
        <p className="eyebrow">Today&apos;s market</p>
        <p className="mt-2 text-sm text-slate-500 dark:text-slate-400">
          No day type yet. It is worked out from NIFTY 50 once the opening range completes (9:30 AM) and updates every minute.
        </p>
      </article>
    );
  }
  const name = dayType.day_type ?? "UNDECIDED";
  const tone =
    name === "TREND_UP" ? "status-good" : name === "TREND_DOWN" || name === "VOLATILE" ? "status-bad" : "status-watch";
  const metric = (key: string) => {
    const value = dayType.metrics[key];
    return typeof value === "number" ? value : null;
  };
  const efficiency = metric("efficiency");
  const move = metric("move_percent");
  const gap = metric("gap_percent");
  const breadth = metric("breadth_ratio");
  const orAtr = metric("opening_range_atr");
  return (
    <article className="panel p-5 sm:p-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <p className="eyebrow">Today&apos;s market · day type</p>
          <div className="mt-1 flex flex-wrap items-center gap-2">
            <span className={`status-pill ${tone}`}>{DAY_TYPE_LABELS[name] ?? name}</span>
            <span className="text-sm text-slate-500 dark:text-slate-400">
              {dayType.allowed_sides.length === 0
                ? "No side suits this day"
                : dayType.allowed_sides.length === 2
                  ? "Both sides; range setups only"
                  : `${titleCase(dayType.allowed_sides[0])} setups only`}
            </span>
          </div>
        </div>
        <span className="text-[11px] font-semibold uppercase tracking-[.14em] text-slate-500">
          Advisory only · no trade reads this
        </span>
      </div>
      <div className="mt-5 grid gap-3 sm:grid-cols-2 xl:grid-cols-5">
        <Metric label="NIFTY gap" value={gap != null ? `${gap.toFixed(2)}%` : "—"} />
        <Metric label="Move since open" value={move != null ? `${move.toFixed(2)}%` : "—"} />
        <Metric label="Move efficiency" value={efficiency != null ? efficiency.toFixed(2) : "—"} />
        <Metric label="Opening range / daily ATR" value={orAtr != null ? `${orAtr.toFixed(2)}x` : "—"} />
        <Metric label="Breadth (above VWAP)" value={breadth != null ? `${(breadth * 100).toFixed(0)}%` : "—"} />
      </div>
      {dayType.reasons.length > 0 && (
        <ul className="mt-4 list-disc space-y-1 pl-5 text-sm text-slate-600 dark:text-slate-300">
          {dayType.reasons.map((reason) => (
            <li key={reason}>{reason}</li>
          ))}
        </ul>
      )}
      {dayType.changes.length > 1 && (
        <p className="mt-3 text-xs text-slate-500 dark:text-slate-400">
          Changed today:{" "}
          {dayType.changes
            .filter((change) => change.from)
            .map((change) => `${formatIstTimestamp(change.at)} ${DAY_TYPE_LABELS[change.from ?? ""] ?? change.from} → ${DAY_TYPE_LABELS[change.to] ?? change.to}`)
            .join(" · ")}
        </p>
      )}
    </article>
  );
}
