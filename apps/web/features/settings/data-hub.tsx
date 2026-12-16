"use client";

import { Database, Download, RefreshCw } from "lucide-react";
import { useCallback, useEffect, useState } from "react";

import { api, type DataInventory, type SettingRevision } from "../../components/api";
import { formatIstTimestamp } from "../../lib/formatting";
import { NseCalendarPanel } from "../portfolio/portfolio-live";
import { ResultsCalendarPanel } from "../scanner/results-calendar-panel";
import { SwingDataPanel } from "../swing/swing-tools";

/**
 * The Data Hub: every data set the desks read, in one place, whichever desk is
 * switched on. These panels used to live under the Swing desk, which hid the
 * candle backfill and corporate actions whenever swing was off even though the
 * Monthly portfolio and the research lab depend on them too. The Swing desk
 * keeps its own Data tab as a shortcut.
 */
type LakeStatus = {
  available: boolean;
  source: string;
  parquet_root?: string;
  datasets?: { dataset_name?: string; timeframe?: string | null; row_count?: number | null; instrument_count?: number | null; min_date?: string | null; max_date?: string | null }[];
  benchmarks?: unknown[];
};

function LakePanel({ onMessage }: { onMessage: (m: string) => void }) {
  const [lake, setLake] = useState<LakeStatus | null>(null);
  const load = useCallback(async () => {
    try {
      setLake(await api.researchLake());
    } catch (error) {
      onMessage(error instanceof Error ? error.message : "Could not read the Parquet lake status");
    }
  }, [onMessage]);
  useEffect(() => {
    void load();
  }, [load]);
  return (
    <article className="panel p-5" data-testid="lake-status">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <p className="eyebrow flex items-center gap-1.5"><Database className="h-3.5 w-3.5" />Parquet lake (research VM)</p>
          <h3 className="mt-1 text-base font-semibold text-white">
            {lake ? (lake.available ? "Available" : "Not initialised") : "Loading…"}
            {lake ? <span className="ml-2 text-xs font-normal text-slate-500">source: {lake.source}</span> : null}
          </h3>
        </div>
        <button className="secondary-button px-3 py-1.5 text-xs" onClick={() => void load()}>
          <RefreshCw className="h-3.5 w-3.5" />Refresh
        </button>
      </div>
      {lake?.datasets?.length ? (
        <ul className="mt-3 grid gap-1 text-xs text-slate-400 sm:grid-cols-2">
          {lake.datasets.map((item, i) => (
            <li key={item.dataset_name ?? i} className="font-mono">
              {item.dataset_name ?? "dataset"}
              {item.timeframe ? ` · ${item.timeframe}` : ""}
              {typeof item.row_count === "number" ? ` · ${item.row_count.toLocaleString("en-IN")} rows` : ""}
              {typeof item.instrument_count === "number" ? ` · ${item.instrument_count} shares` : ""}
              {item.min_date && item.max_date ? ` · ${item.min_date} → ${item.max_date}` : ""}
            </li>
          ))}
        </ul>
      ) : null}
    </article>
  );
}

const TIMEFRAMES: Record<number, string> = { 60: "1-minute", 180: "3-minute", 300: "5-minute", 86400: "Daily" };

function InventoryTable({ title, head, rows }: { title: string; head: string[]; rows: (string | number)[][] }) {
  return (
    <article className="panel overflow-hidden">
      <p className="eyebrow border-b border-slate-800 px-5 py-3">{title}</p>
      <div className="overflow-x-auto">
        <table className="w-full text-left text-xs text-slate-300">
          <thead className="text-slate-500">
            <tr>{head.map((label) => <th key={label} className="px-4 py-2 font-medium">{label}</th>)}</tr>
          </thead>
          <tbody className="divide-y divide-slate-800">
            {rows.map((row, i) => (
              <tr key={i}>{row.map((cell, j) => <td key={j} className="px-4 py-2">{cell}</td>)}</tr>
            ))}
          </tbody>
        </table>
      </div>
    </article>
  );
}

function InventoryPanel() {
  const [data, setData] = useState<DataInventory | null>(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    void api
      .dataInventory()
      .then(setData)
      .catch(() => setFailed(true));
  }, []);
  if (failed) return <p className="text-xs text-slate-500">The data summary is not available right now.</p>;
  if (!data?.database) return <p className="text-xs text-slate-500">Counting the stored data…</p>;
  return (
    <section className="space-y-3" data-testid="data-inventory">
      <p className="eyebrow">Data summary</p>
      <InventoryTable
        title={`Live database (${data.database.size})`}
        head={["Candles", "Shares", "Rows", "From", "To"]}
        rows={data.database.candles.map((c) => [TIMEFRAMES[c.timeframe_seconds] ?? `${c.timeframe_seconds}s`, c.shares, c.rows.toLocaleString("en-IN"), c.first, c.last])}
      />
      <InventoryTable
        title="Largest database tables"
        head={["Table", "Size", "Rows (approx.)"]}
        rows={data.database.tables.map((t) => [t.name, t.size, t.rows.toLocaleString("en-IN")])}
      />
      <InventoryTable
        title={`Research data on the research VM (measured ${data.as_of})`}
        head={["Data set", "Candles", "Period", "Shares", "Size", "Where"]}
        rows={data.research.map((r) => [r.name, r.candles, r.period, r.shares, r.size, r.where])}
      />
      <InventoryTable title={`Backups and working files (measured ${data.as_of})`} head={["What", "Where", "Size"]} rows={data.files.map((f) => [f.name, f.where, f.size])} />
    </section>
  );
}

export function DataHub({ isAdmin, onMessage }: { isAdmin: boolean; onMessage: (m: string) => void }) {
  return (
    <div className="mt-6 space-y-6" data-testid="data-hub">
      <section>
        <p className="eyebrow mb-2">Daily candles, backfills and corporate actions</p>
        <SwingDataPanel isAdmin={isAdmin} onMessage={onMessage} />
      </section>
      <section>
        <p className="eyebrow mb-2">NSE results calendar</p>
        <ResultsCalendarPanel isAdmin={isAdmin} onMessage={onMessage} />
      </section>
      <section>
        <p className="eyebrow mb-2">NSE holidays &amp; special sessions</p>
        <NseCalendarPanel isAdmin={isAdmin} onMessage={onMessage} />
      </section>
      <LakePanel onMessage={onMessage} />
      <InventoryPanel />
    </div>
  );
}

function download(name: string, value: unknown) {
  const blob = new Blob([JSON.stringify(value, null, 2)], { type: "application/json" });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = name;
  link.click();
  URL.revokeObjectURL(url);
}

/** Saved changes to the trading settings, and a JSON export of the current values. Reads only. */
export function RevisionsPanel({ onMessage }: { onMessage: (m: string) => void }) {
  const [history, setHistory] = useState<SettingRevision[]>([]);
  useEffect(() => {
    void api
      .settingsHistory()
      .then(setHistory)
      .catch((error: unknown) => onMessage(error instanceof Error ? error.message : "Could not load the settings history"));
  }, [onMessage]);

  async function exportSettings() {
    try {
      const [controls, sleeves] = await Promise.allSettled([api.controls(), api.portfolioSleeves()]);
      download(`sidra-settings-${new Date().toISOString().slice(0, 10)}.json`, {
        exported_at: new Date().toISOString(),
        trading_controls: controls.status === "fulfilled" ? controls.value : null,
        portfolio_sleeves: sleeves.status === "fulfilled" ? { sleeves: sleeves.value.sleeves, rebalance_day: sleeves.value.rebalance_day } : null,
        history,
      });
      onMessage("Settings exported. Secrets and .env safety locks are never included.");
    } catch (error) {
      onMessage(error instanceof Error ? error.message : "Could not export the settings");
    }
  }

  return (
    <section className="mt-6 max-w-4xl space-y-4" data-testid="settings-revisions">
      <article className="panel p-5">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <p className="eyebrow">Export</p>
            <p className="mt-1 text-sm text-slate-300">
              The current trading settings and sleeve plan as JSON. Secrets and the .env master safety locks are not included.
            </p>
            <p className="mt-1 text-xs text-slate-500">
              Database backups run on the NAS schedule (DSM). Restoring a revision is done by an administrator, one change at a time.
            </p>
          </div>
          <button className="secondary-button" onClick={() => void exportSettings()}>
            <Download className="h-4 w-4" />Export settings (JSON)
          </button>
        </div>
      </article>
      <article className="panel overflow-hidden">
        <p className="eyebrow border-b border-slate-800 px-5 py-3">Saved changes ({history.length})</p>
        {history.length ? (
          <ul className="divide-y divide-slate-800">
            {history.map((item) => (
              <li key={item.created_at} className="px-5 py-3 text-sm">
                <span className="text-slate-400">{formatIstTimestamp(item.created_at)}</span>
                <span className="ml-3 text-slate-200">{item.changed_keys.join(", ") || "no change"}</span>
                {item.risk_increased.length ? <span className="ml-2 status-pill status-watch">risk up: {item.risk_increased.join(", ")}</span> : null}
              </li>
            ))}
          </ul>
        ) : (
          <p className="px-5 py-4 text-sm text-slate-500">No saved changes yet.</p>
        )}
      </article>
    </section>
  );
}
