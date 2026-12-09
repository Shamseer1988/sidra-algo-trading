"use client";

import { useEffect, useMemo, useState } from "react";

import { api, type MarketCandle, type ScannerEvaluation } from "../../components/api";
import { formatPrice, statusTone, titleCase } from "../../lib/formatting";
import { resolveScriptName } from "../../lib/instruments";

const valueAt = (source: Record<string, unknown>, path: string): string | number | undefined =>
  path
    .split(".")
    .reduce<unknown>(
      (value, key) =>
        value && typeof value === "object"
          ? (value as Record<string, unknown>)[key]
          : undefined,
      source,
    ) as string | number | undefined;

const numberText = (value: string | number | undefined, suffix = "") =>
  typeof value === "number" ? `${value.toFixed(2)}${suffix}` : "—";

/** One check in full: the decision, its score, and the prices it would have used. */
export function SetupInspector({ evaluation }: { evaluation: ScannerEvaluation }) {
  const script = (evaluation.script_name || resolveScriptName(evaluation.instrument_token));
  const [candles, setCandles] = useState<MarketCandle[]>([]);

  useEffect(() => {
    void api
      .candles(evaluation.instrument_token, evaluation.session_date)
      .then(setCandles)
      .catch(() => setCandles([]));
  }, [evaluation.instrument_token, evaluation.session_date]);

  const risk =
    evaluation.entry_price !== null && evaluation.stop_price !== null
      ? Math.abs(evaluation.entry_price - evaluation.stop_price)
      : null;
  const reward =
    evaluation.entry_price !== null && evaluation.target_price !== null
      ? Math.abs(evaluation.target_price - evaluation.entry_price)
      : null;

  return (
    <aside>
      <div className="flex items-start justify-between gap-3">
        <div>
          <p className="eyebrow">Setup inspector</p>
          <div className="mt-1 flex items-center gap-2">
            <span className="rounded bg-emerald-500/15 px-2.5 py-1 text-sm font-bold text-emerald-600 dark:text-emerald-300 border border-emerald-500/25">
              {script}
            </span>
            <h3 className="text-sm font-mono opacity-80">{evaluation.instrument_token}</h3>
          </div>
          <p className="mt-1 text-xs opacity-70">
            {evaluation.strategy_name} · v{evaluation.strategy_version}
          </p>
        </div>
        <span className={`status-pill ${statusTone(evaluation.status)}`}>
          {titleCase(evaluation.status)}
        </span>
      </div>

      <p className="mt-5 text-sm leading-6 opacity-90">{evaluation.reason}</p>

      <CandleChart candles={candles} evaluation={evaluation} />

      <section className="mt-6">
        <p className="text-[11px] font-bold uppercase tracking-[.15em] text-slate-500 dark:text-slate-400">
          Score explanation
        </p>
        <div className="mt-3 space-y-3">
          {Object.entries(evaluation.score_breakdown).length ? (
            Object.entries(evaluation.score_breakdown).map(([label, score]) => (
              <div key={label}>
                <div className="mb-1 flex justify-between text-xs">
                  <span className="opacity-80">{label.replaceAll("_", " ")}</span>
                  <span className="numeric font-medium">{score}/20</span>
                </div>
                <div className="score-track">
                  <div
                    className="score-fill"
                    style={{ width: `${Math.min(score * 5, 100)}%` }}
                  />
                </div>
              </div>
            ))
          ) : (
            <p className="empty-inset text-xs">
              No score breakdown was produced because the evaluation was blocked before strategy scoring.
            </p>
          )}
        </div>
      </section>

      <InspectorConditions evaluation={evaluation} />

      <dl className="data-list mt-6">
        <div>
          <dt>Entry</dt>
          <dd className="numeric">
            {evaluation.entry_price === null ? "—" : `₹${formatPrice(evaluation.entry_price)}`}
          </dd>
        </div>
        <div>
          <dt>Stop</dt>
          <dd className="numeric">
            {evaluation.stop_price === null ? "—" : `₹${formatPrice(evaluation.stop_price)}`}
          </dd>
        </div>
        <div>
          <dt>Target</dt>
          <dd className="numeric">
            {evaluation.target_price === null ? "—" : `₹${formatPrice(evaluation.target_price)}`}
          </dd>
        </div>
        <div>
          <dt>Quantity</dt>
          <dd className="numeric">{evaluation.quantity ?? "—"}</dd>
        </div>
        <div>
          <dt>Paper risk</dt>
          <dd className="numeric">
            {evaluation.risk_amount === null ? "—" : `₹${formatPrice(evaluation.risk_amount)}`}
          </dd>
        </div>
        <div>
          <dt>Reward : risk</dt>
          <dd className="numeric">{risk && reward ? `${(reward / risk).toFixed(2)}R` : "—"}</dd>
        </div>
      </dl>

      <p className="mt-5 text-xs leading-5 text-slate-500 dark:text-slate-400">
        This is a strategy evaluation record, not a broker instruction or an open position.
      </p>
    </aside>
  );
}

function InspectorConditions({ evaluation }: { evaluation: ScannerEvaluation }) {
  const snapshot = evaluation.indicator_snapshot;
  const conditions = [
    ["Breakout / retest", evaluation.decision_state.replaceAll("_", " ")],
    ["Volume confirmation", `RVOL ${numberText(valueAt(snapshot, "volume.relative_volume"))}`],
    ["VWAP", numberText(valueAt(snapshot, "vwap"))],
    ["EMA", `${numberText(valueAt(snapshot, "ema_fast"))} / ${numberText(valueAt(snapshot, "ema_slow"))}`],
    ["Market confirmation", String(valueAt(snapshot, "nifty_regime.regime") ?? "—")],
    [
      "Relative strength",
      numberText(valueAt(snapshot, "relative_strength.relative_strength_percent"), "%"),
    ],
  ];

  return (
    <section className="mt-6">
      <p className="text-[11px] font-bold uppercase tracking-[.15em] text-slate-500 dark:text-slate-400">
        Conditions
      </p>
      <div className="data-list mt-3">
        {conditions.map(([label, value]) => (
          <div key={label}>
            <dt>{label}</dt>
            <dd>{value}</dd>
          </div>
        ))}
      </div>
      {evaluation.failed_conditions.length > 0 && (
        <div className="mt-4 rounded-md border border-rose-900/40 bg-rose-950/20 p-4">
          <p className="text-[10px] font-bold uppercase tracking-[.15em] text-rose-600 dark:text-rose-300">
            Failed conditions
          </p>
          <ul className="mt-2 space-y-1 text-xs leading-5 text-rose-700 dark:text-rose-200">
            {evaluation.failed_conditions.map((condition) => (
              <li key={condition}>• {condition}</li>
            ))}
          </ul>
        </div>
      )}
    </section>
  );
}

const istTime = (value: string) =>
  new Intl.DateTimeFormat("en-IN", { timeZone: "Asia/Kolkata", hour: "numeric", minute: "2-digit", hour12: true }).format(new Date(value));

function CandleChart({
  candles,
  evaluation,
}: {
  candles: MarketCandle[];
  evaluation: ScannerEvaluation;
}) {
  const { entry_price: entry, stop_price: stop, target_price: target, candle_close: close } = evaluation;
  // Every level is inside the range whichever side it is on: a short's target is
  // the lowest of them and its stop the highest.
  const range = useMemo(() => {
    const levels = [entry, stop, target, close].filter((price) => price !== null);
    return {
      low: Math.min(...candles.map((item) => item.low), ...levels),
      high: Math.max(...candles.map((item) => item.high), ...levels),
    };
  }, [candles, entry, stop, target, close]);

  const width = 400;
  const height = 170;
  const [left, right, top, bottom] = [6, 310, 18, 142];
  const spread = Math.max(range.high - range.low, 0.01);
  const y = (price: number) => bottom - ((price - range.low) / spread) * (bottom - top);
  const points = candles
    .map((item, index) => `${left + (index / Math.max(candles.length - 1, 1)) * (right - left)},${y(item.close)}`)
    .join(" ");
  const lines = [
    { name: "Target", price: target, stroke: "var(--positive)" },
    { name: "Entry", price: entry, stroke: "var(--muted-strong)" },
    { name: "Stop", price: stop, stroke: "var(--negative)" },
  ]
    .flatMap((line) => (line.price === null ? [] : [{ ...line, price: line.price, labelY: y(line.price) + 3 }]))
    .sort((a, b) => a.labelY - b.labelY);
  // Labels keep a line's height between them when two levels are close.
  for (let i = 1; i < lines.length; i += 1) lines[i].labelY = Math.max(lines[i].labelY, lines[i - 1].labelY + 10);

  return (
    <section className="mt-6">
      <div className="mb-3 flex justify-between text-[11px] font-semibold uppercase tracking-[.14em] text-slate-500 dark:text-slate-400">
        <span>Completed-candle chart</span>
        <span>{candles.length} candles</span>
      </div>
      {candles.length ? (
        <svg
          viewBox={`0 0 ${width} ${height}`}
          className="signal-chart max-w-xl"
          role="img"
          aria-label={`${candles.length} closes between ₹${formatPrice(range.low)} and ₹${formatPrice(range.high)}`}
          data-testid="setup-chart"
        >
          {lines.map((line) => (
            <g key={line.name}>
              <line x1={left} x2={right} y1={y(line.price)} y2={y(line.price)} stroke={line.stroke} strokeDasharray="4 3" />
              <text x={right + 4} y={line.labelY} fontSize="9" fill="var(--muted-strong)">
                {line.name} {formatPrice(line.price)}
              </text>
            </g>
          ))}
          <polyline points={points} fill="none" stroke="var(--foreground)" strokeWidth="1.5" />
          <g fontSize="9" fill="var(--muted)">
            <text x={left} y={11}>₹{formatPrice(range.high)}</text>
            <text x={left} y={bottom + 11}>₹{formatPrice(range.low)}</text>
            <text x={left} y={height - 5}>{istTime(candles[0].opened_at)}</text>
            <text x={right} y={height - 5} textAnchor="end">{istTime(candles[candles.length - 1].opened_at)}</text>
          </g>
        </svg>
      ) : (
        <div className="empty-inset text-xs">
          No completed candles are retained for this evaluation’s session.
        </div>
      )}
    </section>
  );
}
