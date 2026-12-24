"use client";

import { Download, Upload } from "lucide-react";
import { type ChangeEvent, useCallback, useEffect, useState } from "react";

import { api, type ManualFundamentals } from "../../components/api";
import { day, Empty, Panel, type Props, said } from "./shared";

const MOST_BYTES = 3_000_000;
const STATE: Record<ManualFundamentals["state"], { label: string; pill: string }> = {
  NONE: { label: "No file", pill: "status-muted" },
  GOOD: { label: "In use", pill: "status-good" },
  OLD: { label: "Old, upload a new one", pill: "status-bad" },
  UNUSED: { label: "Too old, not used", pill: "status-bad" },
};

export function FundamentalsPanel({ isAdmin, onMessage }: Props) {
  const [data, setData] = useState<ManualFundamentals | null>(null);
  const [failed, setFailed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [refused, setRefused] = useState<string | null>(null);
  const load = useCallback(async () => {
    try {
      setData(await api.manualFundamentals());
      setFailed(false);
    } catch (error) {
      setFailed(true);
      onMessage(said(error, "Could not load the fundamentals"));
    }
  }, [onMessage]);
  useEffect(() => {
    void load();
  }, [load]);

  async function upload(event: ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!file) return;
    if (file.size > MOST_BYTES) return setRefused("The file is too large. A list of shares is well under 3 MB.");
    setBusy(true);
    setRefused(null);
    try {
      onMessage((await api.uploadManualFundamentals(file.name, await file.text())).detail);
      await load();
    } catch (error) {
      setRefused(said(error, "The file could not be read"));
    } finally {
      setBusy(false);
    }
  }

  async function template() {
    if (!data) return;
    try {
      const shares = await api.manualShares();
      const blanks = ",".repeat(data.columns.length);
      const text = [["Symbol", ...data.columns.map((column) => column.label)].join(","), ...shares.map((share) => `${share.symbol}${blanks}`)].join("\r\n");
      const link = document.createElement("a");
      link.href = URL.createObjectURL(new Blob([text], { type: "text/csv" }));
      link.download = "manual-desk-fundamentals.csv";
      link.click();
      window.setTimeout(() => URL.revokeObjectURL(link.href), 1000);
    } catch (error) {
      onMessage(said(error, "Could not make the empty file"));
    }
  }

  return (
    <Panel
      title="Fundamentals"
      testId="manual-fundamentals"
      note="Growth, debt, pledged shares and the like, from a CSV file you upload about once a month. The AI reads them beside the chart and the news; no rule buys or refuses a share because of them."
      action={
        isAdmin && data ? (
          <div className="flex flex-wrap gap-2">
            <button className="secondary-button" onClick={() => void template()}><Download className="h-4 w-4" />Empty file</button>
            <label className={`primary-button cursor-pointer ${busy ? "opacity-60" : ""}`}>
              <Upload className="h-4 w-4" />{busy ? "Reading…" : "Upload CSV"}
              <input type="file" accept=".csv,text/csv" className="sr-only" disabled={busy} onChange={(event) => void upload(event)} />
            </label>
          </div>
        ) : null
      }
    >
      {refused ? <p role="alert" className="mb-3 break-words text-sm text-rose-300">{refused} Nothing was changed.</p> : null}
      {!data ? (failed ? <Empty>The fundamentals could not be loaded. Open this tab again to retry.</Empty> : <div className="skeleton h-16" aria-busy="true" />) : (
        <div className="space-y-3 text-sm text-slate-300">
          <p>
            <span className={`status-pill ${STATE[data.state].pill}`}>{STATE[data.state].label}</span>{" "}
            {data.day ? <>{data.file}, {day(data.day)}: figures for {data.covered} of {data.listed} shares.</> : "The analysis works without it."}
          </p>
          {data.report ? (
            <p className="break-words text-xs text-slate-400">
              Read: {data.report.columns.join(", ")}.
              {data.report.ignored_columns.length ? ` Not used: ${data.report.ignored_columns.join(", ")}.` : ""}
              {data.report.unreadable ? ` ${data.report.unreadable} cells had no usable number.` : ""}
              {data.report.not_in_list ? ` ${data.report.not_in_list} rows are shares outside your list.` : ""}
            </p>
          ) : null}
          {data.missing.length ? <details className="text-xs text-slate-400"><summary className="cursor-pointer">{data.missing.length} shares without figures</summary><p className="mt-2 break-words">{data.missing.join(", ")}</p></details> : null}
          <details className="text-xs text-slate-400">
            <summary className="cursor-pointer">Column names the file may use</summary>
            <p className="mt-2">One column must name the share: Symbol, NSE Code or ISIN. Any of these may follow, in any order:</p>
            <ul className="mt-1 space-y-1">{data.columns.map((column) => <li key={column.label}>{[column.label, ...column.also].join(" / ")}</li>)}</ul>
          </details>
        </div>
      )}
    </Panel>
  );
}
