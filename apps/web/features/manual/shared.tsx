import type { ReactNode } from "react";

export type Props = { isAdmin: boolean; onMessage: (message: string) => void };

export const rupees = (value: number) => `₹${value.toLocaleString("en-IN", { maximumFractionDigits: 0 })}`;
export const day = (value: string | null | undefined) =>
  value ? new Intl.DateTimeFormat("en-IN", { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" }).format(new Date(`${value}T00:00:00Z`)) : "—";
export const moment = (value: string) =>
  new Intl.DateTimeFormat("en-IN", { day: "numeric", month: "short", hour: "numeric", minute: "2-digit", hour12: true, timeZone: "Asia/Kolkata" }).format(new Date(value));
export const said = (error: unknown, fallback: string) => (error instanceof Error ? error.message : fallback);

export function Panel({ title, note, action, testId, children }: { title: string; note?: ReactNode; action?: ReactNode; testId?: string; children: ReactNode }) {
  return (
    <section className="panel p-5" data-testid={testId}>
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <h2 className="font-semibold text-white">{title}</h2>
          {note ? <p className="mt-1 text-xs text-slate-400">{note}</p> : null}
        </div>
        {action}
      </div>
      <div className="mt-4">{children}</div>
    </section>
  );
}

export const Empty = ({ children }: { children: ReactNode }) => <p className="text-sm text-slate-400">{children}</p>;
