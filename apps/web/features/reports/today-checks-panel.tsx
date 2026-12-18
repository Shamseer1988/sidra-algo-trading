"use client";

import { CircleCheck, CircleX, Info, SearchCheck, Stethoscope, TriangleAlert } from "lucide-react";
import { useState } from "react";

import { api, type DiagnosticRun, type TodayChecks } from "../../components/api";
import { formatIstTimestamp } from "../../lib/formatting";

/**
 * Diagnostics: the two questions asked most days, one button each.
 *
 * "Check today" looks at whether the day is being served properly (workers,
 * login, candles, evaluations). "Why no trade" is the script of that name for
 * today. Both only read.
 */

const LOOK = {
  ok: { icon: CircleCheck, tone: "text-emerald-400", word: "OK" },
  warn: { icon: TriangleAlert, tone: "text-amber-400", word: "Check" },
  fail: { icon: CircleX, tone: "text-rose-400", word: "Problem" },
  info: { icon: Info, tone: "text-slate-400", word: "Note" },
} as const;

export function TodayChecksPanel({ onMessage }: { onMessage: (message: string) => void }) {
  const [busy, setBusy] = useState<"today" | "why" | null>(null);
  const [today, setToday] = useState<TodayChecks | null>(null);
  const [why, setWhy] = useState<DiagnosticRun | null>(null);

  async function ask(which: "today" | "why") {
    setBusy(which);
    try {
      if (which === "today") {
        setWhy(null);
        setToday(await api.checkToday());
      } else {
        setToday(null);
        setWhy(
          await api.runDiagnosticReport("why_no_trade", {
            session_date: null,
            from_date: null,
            to_date: null,
            after: null,
            no_broker: false,
          }),
        );
      }
    } catch (error) {
      onMessage(error instanceof Error ? error.message : "The check failed");
    } finally {
      setBusy(null);
    }
  }

  const problems = today?.checks.filter((check) => check.status === "fail").length ?? 0;
  const warnings = today?.checks.filter((check) => check.status === "warn").length ?? 0;

  return (
    <section className="space-y-5" data-testid="today-checks">
      <article className="panel p-5 sm:p-7">
        <div className="flex flex-wrap gap-3">
          <button className="primary-button" disabled={busy !== null} onClick={() => void ask("today")}>
            <Stethoscope className="h-4 w-4" />
            {busy === "today" ? "Checking…" : "Check today"}
          </button>
          <button className="secondary-button" disabled={busy !== null} onClick={() => void ask("why")}>
            <SearchCheck className="h-4 w-4" />
            {busy === "why" ? "Looking…" : "Why no trade today"}
          </button>
        </div>

        {today && (
          <div className="mt-5">
            <p className="text-sm font-semibold text-white">
              {problems ? `${problems} problem(s)` : warnings ? `${warnings} thing(s) to check` : "No problem found"}
              <span className="ml-2 text-xs font-normal text-slate-500">{formatIstTimestamp(today.checked_at)}</span>
            </p>
            <ul className="mt-3 divide-y divide-slate-800">
              {today.checks.map((check) => {
                const { icon: Icon, tone, word } = LOOK[check.status];
                return (
                  <li key={check.key} className="flex items-start gap-3 py-3" data-testid={`check-${check.key}`}>
                    <Icon className={`mt-0.5 h-4 w-4 shrink-0 ${tone}`} />
                    <div>
                      <p className="text-sm text-white">
                        {check.title} <span className={`text-xs ${tone}`}>· {word}</span>
                      </p>
                      <p className="mt-0.5 text-xs leading-5 text-slate-400">{check.detail}</p>
                    </div>
                  </li>
                );
              })}
            </ul>
          </div>
        )}

        {why && (
          <pre className="mt-5 max-h-[60vh] overflow-auto whitespace-pre font-mono text-xs leading-5 text-slate-200">
            {why.output}
          </pre>
        )}
      </article>
    </section>
  );
}
