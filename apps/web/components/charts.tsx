"use client";

import { type KeyboardEvent, type PointerEvent, type ReactNode, useState } from "react";

/** One figure with its name above and what it means below. */
export function StatTile({ label, value, note, tone, meter }: {
  label: string;
  value: ReactNode;
  note?: ReactNode;
  tone?: "good" | "bad";
  /** How much of a limit is used, 0 to 1. The figures must also say it. */
  meter?: number;
}) {
  const color = tone === "good" ? "var(--positive)" : tone === "bad" ? "var(--negative)" : "var(--foreground)";
  return (
    <div className="panel min-w-0 p-4">
      <dt className="text-xs font-semibold" style={{ color: "var(--muted)" }}>{label}</dt>
      <dd className="mt-1 text-xl font-bold sm:text-2xl" style={{ color }}>{value}</dd>
      {meter !== undefined && (
        <dd aria-hidden className="my-1.5 h-1.5 overflow-hidden rounded-full" style={{ background: "var(--glass-muted)" }}>
          <div className="h-full rounded-full" style={{ width: `${Math.min(100, Math.max(0, meter * 100))}%`, background: meter > 0.9 ? "var(--warning)" : "var(--primary)" }} />
        </dd>
      )}
      {note && <dd className="mt-0.5 text-xs" style={{ color: "var(--muted)" }}>{note}</dd>}
    </div>
  );
}

/** Two across on a phone, four on a wide screen. */
export function StatRow({ children, label }: { children: ReactNode; label: string }) {
  return <dl aria-label={label} className="grid grid-cols-2 gap-3 lg:grid-cols-4">{children}</dl>;
}

export type LinePoint = { label: string; value: number; other?: number | null };

export const wholeRupees = (value: number) => `${value < 0 ? "−" : ""}₹${Math.abs(Math.round(value)).toLocaleString("en-IN")}`;

/** Each result added to the ones before it, from a zero start. */
export function runningTotal(steps: { label: string; value: number }[]): LinePoint[] {
  return steps.reduce<LinePoint[]>((points, step) => [...points, { label: step.label, value: points[points.length - 1].value + step.value }], [{ label: "Start", value: 0 }]);
}

/** Named amounts as bars from one side. The sign is in the text, so colour is never the only cue. */
export function BarList({ items }: { items: { label: string; value: number; text: string; note?: string; signed?: boolean }[] }) {
  const most = Math.max(...items.map((item) => Math.abs(item.value)), 1e-9);
  return (
    <ul className="space-y-3">
      {items.map((item) => (
        <li key={item.label}>
          <div className="flex items-baseline justify-between gap-3 text-sm">
            <span className="min-w-0" style={{ color: "var(--foreground)" }}>{item.label}{item.note && <span className="ml-2 text-xs" style={{ color: "var(--muted)" }}>{item.note}</span>}</span>
            <b className="numeric shrink-0" style={{ color: "var(--foreground)" }}>{item.text}</b>
          </div>
          <div className="mt-1.5 h-2 overflow-hidden rounded-full" style={{ background: "var(--glass-muted)" }}>
            <div className="h-full rounded-full" style={{ width: `${(Math.abs(item.value) / most) * 100}%`, background: !item.signed ? "var(--chart-rule)" : item.value < 0 ? "var(--negative)" : "var(--positive)" }} />
          </div>
        </li>
      ))}
    </ul>
  );
}

/**
 * One measure over time, with an optional dashed line to compare it against.
 *
 * The labels are HTML, not SVG text, so they stay readable when the plot is
 * squeezed to a phone's width. A finger, a pointer or the arrow keys pick a
 * point, which is read out in the line above the plot.
 */
export function LineChart({
  points,
  name,
  otherName,
  format,
  zero = false,
}: {
  points: LinePoint[];
  name: string;
  otherName?: string;
  format: (value: number) => string;
  /** Draw the zero line and keep it in view: for a result that can be a loss. */
  zero?: boolean;
}) {
  const [at, setAt] = useState<number | null>(null);
  const last = points.length - 1;
  const values = points.flatMap((point) => (point.other === null || point.other === undefined ? [point.value] : [point.value, point.other]));
  if (zero) values.push(0);
  const low = Math.min(...values);
  const high = Math.max(...values);
  const pad = (high - low || Math.abs(high) || 1) * 0.06;
  const x = (index: number) => (index / Math.max(last, 1)) * 100;
  const y = (value: number) => ((high + pad - value) / (high - low + 2 * pad)) * 100;
  const path = (read: (point: LinePoint) => number | null | undefined) => {
    let pen = false;
    return points
      .map((point, index) => {
        const value = read(point);
        if (value === null || value === undefined) { pen = false; return ""; }
        const step = `${pen ? "L" : "M"}${x(index)},${y(value)}`;
        pen = true;
        return step;
      })
      .join(" ");
  };
  const shown = points[at ?? last];
  const choose = (event: PointerEvent<HTMLDivElement>) => {
    const box = event.currentTarget.getBoundingClientRect();
    setAt(Math.max(0, Math.min(last, Math.round(((event.clientX - box.left) / box.width) * last))));
  };
  const onKey = (event: KeyboardEvent) => {
    const step = event.key === "ArrowLeft" ? -1 : event.key === "ArrowRight" ? 1 : 0;
    if (!step) return;
    event.preventDefault();
    setAt((current) => Math.max(0, Math.min(last, (current ?? last) + step)));
  };
  return (
    <figure>
      <figcaption className="flex min-h-5 flex-wrap items-center gap-x-4 gap-y-1 text-xs" aria-live="polite" style={{ color: "var(--muted-strong)" }}>
        <b>{shown.label}</b>
        <span className="flex items-center gap-1.5"><i aria-hidden className="inline-block w-4 border-t-2" style={{ borderColor: "var(--chart-rule)" }} />{name} {format(shown.value)}</span>
        {otherName && shown.other !== null && shown.other !== undefined && (
          <span className="flex items-center gap-1.5"><i aria-hidden className="inline-block w-4 border-t-2 border-dashed" style={{ borderColor: "var(--chart-benchmark)" }} />{otherName} {format(shown.other)}</span>
        )}
      </figcaption>
      <div className="mt-3 flex gap-2">
        <div className="relative h-40 min-w-0 flex-1 touch-pan-y sm:h-48" tabIndex={0} role="img" aria-label={`${name}, ${points[0].label} to ${points[last].label}, ending at ${format(points[last].value)}. Arrow keys read each point.`} onPointerMove={choose} onPointerDown={choose} onPointerLeave={() => setAt(null)} onKeyDown={onKey} onBlur={() => setAt(null)}>
          <svg viewBox="0 0 100 100" preserveAspectRatio="none" className="absolute inset-0 h-full w-full" aria-hidden>
            {[high, (high + low) / 2, low].map((value, index) => <line key={index} x1={0} x2={100} y1={y(value)} y2={y(value)} stroke="var(--glass-border)" strokeWidth={1} vectorEffect="non-scaling-stroke" />)}
            {zero && <line x1={0} x2={100} y1={y(0)} y2={y(0)} stroke="var(--muted)" strokeWidth={1} vectorEffect="non-scaling-stroke" />}
            {otherName && <path d={path((point) => point.other)} fill="none" stroke="var(--chart-benchmark)" strokeWidth={2} strokeDasharray="5 4" vectorEffect="non-scaling-stroke" />}
            <path d={path((point) => point.value)} fill="none" stroke="var(--chart-rule)" strokeWidth={2} strokeLinejoin="round" vectorEffect="non-scaling-stroke" />
            {at !== null && <line x1={x(at)} x2={x(at)} y1={0} y2={100} stroke="var(--muted)" strokeWidth={1} vectorEffect="non-scaling-stroke" />}
          </svg>
          <i aria-hidden className="absolute h-2.5 w-2.5 -translate-x-1/2 -translate-y-1/2 rounded-full border-2" style={{ left: `${x(at ?? last)}%`, top: `${y(shown.value)}%`, background: "var(--chart-rule)", borderColor: "var(--surface)" }} />
        </div>
        <div className="numeric relative w-16 shrink-0 text-[11px]" aria-hidden style={{ color: "var(--muted)" }}>
          <span className="absolute -translate-y-1/2" style={{ top: `${y(high)}%` }}>{format(high)}</span>
          {high !== low && <span className="absolute -translate-y-1/2" style={{ top: `${y(low)}%` }}>{format(low)}</span>}
        </div>
      </div>
      <div className="mt-1.5 flex justify-between pr-[72px] text-[11px]" style={{ color: "var(--muted)" }}>
        <span>{points[0].label}</span>
        <span>{points[last].label}</span>
      </div>
    </figure>
  );
}
