"use client";

import { CalendarDays, Upload } from "lucide-react";
import { useCallback, useEffect, useState } from "react";

import { api, type ResultsCalendar } from "../../components/api";

/**
 * The results calendar the results-day breakout (paper) trades from.
 *
 * The app reads NSE's latest filings before the open and in the evening; this
 * tab shows what it found, and lets an admin add NSE's own results CSV
 * (Corporate Filings > Financial Results, or Integrated Filing - Financials)
 * when the automatic read missed something. A day with no entry means the
 * strategy stands aside that day.
 */
export function ResultsCalendarPanel({ isAdmin, onMessage }: { isAdmin: boolean; onMessage: (message: string) => void }) {
  const [calendar, setCalendar] = useState<ResultsCalendar | null>(null);
  const [text, setText] = useState("");
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    try {
      setCalendar(await api.resultsCalendar());
    } catch (error) {
      onMessage(error instanceof Error ? error.message : "Could not load the results calendar");
    }
  }, [onMessage]);

  useEffect(() => {
    void load();
  }, [load]);

  async function readFile(file: File | undefined) {
    if (file) setText(await file.text());
  }

  async function upload() {
    setBusy(true);
    try {
      const result = await api.uploadResultsCalendar({ csv_text: text, reason });
      onMessage(`Read ${result.parsed.rows} rows (${result.parsed.nifty200} NIFTY 200 filings); ${result.event_days_added.length} event day(s).`);
      setText("");
      setReason("");
      await load();
    } catch (error) {
      onMessage(error instanceof Error ? error.message : "Could not read that CSV");
    } finally {
      setBusy(false);
    }
  }

  const days = Object.entries(calendar?.days ?? {}).sort(([a], [b]) => (a < b ? 1 : -1));
  return (
    <section className="mt-6 space-y-5" data-testid="results-calendar">
      <article className="panel p-5 sm:p-7">
        <div className="flex items-center gap-3 border-b border-slate-800 pb-4">
          <CalendarDays className="h-5 w-5 text-emerald-400" />
          <div>
            <p className="eyebrow">Results calendar · paper strategy input</p>
            <h3 className="font-semibold text-white">NIFTY 200 shares with quarterly results to react to, by day</h3>
            <p className="mt-1 text-xs text-slate-400">
              Results published after 3:30 PM count for the next session; before 9:15 AM, for that day; during market hours, not at all.
              {calendar?.updated_at ? ` Updated ${calendar.updated_at}.` : ""}
            </p>
          </div>
        </div>
        {days.length ? (
          <table className="terminal-table mt-4">
            <thead>
              <tr>
                <th>Day</th>
                <th>Shares</th>
                <th>Source</th>
              </tr>
            </thead>
            <tbody>
              {days.map(([day, entry]) => (
                <tr key={day}>
                  <td className="whitespace-nowrap">{day}</td>
                  <td className="text-xs">
                    <div style={{ whiteSpace: "normal", maxWidth: "40rem" }}>{entry.symbols.join(", ") || "—"}</div>
                  </td>
                  <td className="text-xs text-slate-400">{entry.sources.join(", ")}</td>
                </tr>
              ))}
            </tbody>
          </table>
        ) : (
          <p className="mt-4 text-sm text-slate-500">No results days recorded yet. The strategy stands aside until there are.</p>
        )}
      </article>

      {isAdmin && (
        <article className="panel space-y-3 p-5 sm:p-7">
          <p className="eyebrow">Add NSE&apos;s results CSV</p>
          <p className="text-xs text-slate-400">
            Download from nseindia.com: Corporate Filings → Financial Results, or Integrated Filing → Financials (Download .csv).
          </p>
          <input type="file" accept=".csv,text/csv" onChange={(event) => void readFile(event.target.files?.[0])} />
          <label className="field-label block max-w-xl">
            Reason
            <input className="field-input mt-1" value={reason} onChange={(event) => setReason(event.target.value)} />
          </label>
          <button className="primary-button" disabled={busy || text.length < 10 || !reason.trim()} onClick={() => void upload()}>
            <Upload className="h-4 w-4" />
            Add to the calendar
          </button>
        </article>
      )}
    </section>
  );
}
