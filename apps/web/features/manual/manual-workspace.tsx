"use client";

import { ExternalLink, RefreshCw, Save } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";

import { api, type ManualData, type ManualDeskSettings, type ManualMarket, type ManualNewsItem } from "../../components/api";
import { Paged } from "../../components/paged";
import { formatPrice } from "../../lib/formatting";
import { usePolling } from "../../lib/use-polling";
import { SaveHint } from "../portfolio/save-hint";
import { AnalysisPanels, IdeasTab, WatchlistTab } from "./analysis";
import { FundamentalsPanel } from "./fundamentals";
import { HoldingsTab, OrdersTab } from "./holdings";
import { ScorecardTab } from "./scorecard";
import { day, Empty, moment, Panel, type Props, rupees, said } from "./shared";

/**
 * The Manual Desk (docs/plans/manual-desk-plan-2026-12-24.md). Paper only.
 *
 * The market facts read from NSE, the price history behind them and the desk's
 * own settings. The AI's analysis is in analysis.tsx, paper orders in ticket.tsx
 * and holdings.tsx.
 */
export function ManualWorkspace({ tab, ...props }: Props & { tab: string }) {
  if (tab === "ideas") return <IdeasTab {...props} />;
  if (tab === "watchlist") return <WatchlistTab {...props} />;
  if (tab === "holdings") return <HoldingsTab {...props} />;
  if (tab === "orders") return <OrdersTab {...props} />;
  if (tab === "scorecard") return <ScorecardTab {...props} />;
  if (tab === "settings") return <SettingsTab {...props} />;
  return tab === "data" ? <DataTab {...props} /> : <TodayTab {...props} />;
}

// --- Today -------------------------------------------------------------------------------

function TodayTab({ isAdmin, onMessage }: Props) {
  const [market, setMarket] = useState<ManualMarket | null>(null);
  const [failed, setFailed] = useState(false);
  const [reading, setReading] = useState(false);
  const load = useCallback(async () => {
    try {
      setMarket(await api.manualMarket());
      setFailed(false);
    } catch (error) {
      setFailed(true);
      onMessage(said(error, "Could not read the market facts"));
    }
  }, [onMessage]);
  useEffect(() => {
    void load();
  }, [load]);
  usePolling(load, 60000);
  const later = useRef<number | undefined>(undefined);
  useEffect(() => () => window.clearTimeout(later.current), []);

  async function collect() {
    setReading(true);
    try {
      onMessage((await api.collectManualMarket()).detail);
      later.current = window.setTimeout(() => void load().finally(() => setReading(false)), 10000);
    } catch (error) {
      setReading(false);
      onMessage(said(error, "Could not start reading NSE"));
    }
  }

  if (!market) return failed ? <Empty>The market facts could not be loaded. They are asked for again every minute.</Empty> : <div className="skeleton h-40" aria-busy="true" />;
  return (
    <div className="space-y-5" data-testid="manual-today">
      <AnalysisPanels isAdmin={isAdmin} onMessage={onMessage} />
      <Panel
        title="Market facts"
        note={
          market.enabled
            ? "Read from NSE at 8:10 AM, 6:10 PM, 6:25 PM and 9:00 PM on weekdays."
            : "The desk is off, so nothing is read on schedule. Switch it on in Settings, or read once now."
        }
        action={
          isAdmin ? (
            <button className="secondary-button" disabled={reading} onClick={() => void collect()}>
              <RefreshCw className={`h-4 w-4 ${reading ? "animate-spin" : ""}`} />
              {reading ? "Reading…" : "Read NSE now"}
            </button>
          ) : null
        }
      >
        {market.stale?.length ? (
          <div className="mb-3 rounded-md border border-amber-700 p-3 text-sm text-amber-300" role="status" data-testid="manual-stale">
            <p className="font-semibold">No new ideas until these are read completely:</p>
            <ul className="mt-1 list-disc pl-5">{market.stale.map((line) => <li key={line}>{line}</li>)}</ul>
          </div>
        ) : null}
        <ul className="grid gap-3 sm:grid-cols-2 xl:grid-cols-5" data-testid="manual-sources">
          {market.sources.map((source) => (
            <li key={source.id} className="rounded-md border border-slate-800 p-3">
              <div className="flex items-center justify-between gap-2">
                <p className="text-sm font-semibold text-slate-200">{source.label}</p>
                <span className={`status-pill ${source.ok ? "status-good" : source.ok === false ? "status-bad" : "status-muted"}`}>
                  {source.ok ? "Read" : source.state === "PARTIAL" ? "Incomplete" : source.ok === false ? "Failed" : "Not read"}
                </span>
              </div>
              <p className="mt-2 text-xs text-slate-400">{source.last_ok ? `Last good read ${moment(source.last_ok)}` : "No good read yet"}</p>
              {source.ok === false && source.detail ? <p className="mt-1 break-words text-xs text-rose-300">{source.detail}</p> : null}
            </li>
          ))}
        </ul>
      </Panel>

      <div className="grid gap-5 2xl:grid-cols-2">
        <Panel title="FII / DII" note="Net buying or selling in the cash market, ₹ crore." testId="manual-flows">
          {market.flows.length ? (
            <div className="table-scroll"><table className="terminal-table w-full">
              <thead><tr><th>Day</th><th>Who</th><th>Bought</th><th>Sold</th><th>Net</th></tr></thead>
              <tbody>
                {market.flows.map((row) => (
                  <tr key={row.id}>
                    <td>{day(row.day)}</td>
                    <td>{row.category}</td>
                    <td>{formatPrice(row.detail.buy ?? 0)}</td>
                    <td>{formatPrice(row.detail.sell ?? 0)}</td>
                    <td className={(row.detail.net ?? 0) >= 0 ? "text-emerald-300" : "text-rose-300"}>{formatPrice(row.detail.net ?? 0)}</td>
                  </tr>
                ))}
              </tbody>
            </table></div>
          ) : <Empty>Nothing read yet.</Empty>}
        </Panel>
        <Panel title="Under ASM, GSM or ESM" note={`Shares in your list that NSE has put under extra surveillance. The desk will leave them out. List of ${day(market.surveillance.day)}.`} testId="manual-surveillance">
          {market.surveillance.shares.length ? (
            <ul className="max-h-80 space-y-2 overflow-y-auto text-sm">
              {market.surveillance.shares.map((share) => (
                <li key={share.symbol}><b className="text-slate-200">{share.symbol}</b> <span className="text-xs text-slate-400">{share.measure}</span></li>
              ))}
            </ul>
          ) : <Empty>{market.surveillance.day ? "None of your shares." : "Nothing read yet."}</Empty>}
        </Panel>
      </div>

      <Panel title="Results dates" note="Board meetings NSE lists for results, for the shares in your list. The desk does not buy into them." testId="manual-results">
        {market.results?.length ? (
          <ul className="max-h-80 space-y-2 overflow-y-auto text-sm">
            {market.results.map((row) => (
              <li key={`${row.symbol}-${row.day}`}>
                <b className="text-slate-200">{row.symbol}</b> <span className="text-xs text-slate-400">{day(row.day)}{row.status === "WITHDRAWN" ? " · no longer listed by NSE" : ""}</span>
              </li>
            ))}
          </ul>
        ) : <Empty>{market.sources.find((source) => source.id === "results")?.ok ? "None listed by NSE for your shares." : "Results dates unknown."}</Empty>}
      </Panel>

      <NewsPanel title="Company filings" note={`Announcements by the shares in your list, newest first. Routine paperwork is left out. Latest: ${day(market.filings_day)}.`} rows={market.filings} testId="manual-filings" />
      <NewsPanel title="Bulk and block deals" note="Large trades NSE names, in the shares on your list." rows={market.deals} testId="manual-deals" />
    </div>
  );
}

function NewsPanel({ title, note, rows, testId }: { title: string; note: string; rows: ManualNewsItem[]; testId: string }) {
  return (
    <Panel title={title} note={note} testId={testId}>
      {rows.length ? (
        <ul className="max-h-[32rem] divide-y divide-slate-800 overflow-y-auto">
          {rows.map((row) => (
            <li key={row.id} className="py-3 text-sm">
              <p className="flex flex-wrap items-center gap-x-2 gap-y-1">
                <b className="text-white">{row.symbol}</b>
                <span className="text-xs text-slate-400">{row.category}</span>
                <span className="text-xs text-slate-500">{row.published_at ? moment(row.published_at) : day(row.day)}</span>
                {row.url ? (
                  <a className="inline-flex items-center gap-1 text-xs underline" href={row.url} target="_blank" rel="noopener noreferrer">
                    Filing <ExternalLink className="h-3 w-3" />
                  </a>
                ) : null}
              </p>
              <p className="mt-1 break-words text-slate-300">{row.headline}</p>
            </li>
          ))}
        </ul>
      ) : <Empty>Nothing read yet.</Empty>}
    </Panel>
  );
}

// --- Data --------------------------------------------------------------------------------

const STATUS: Record<ManualData["not_ready"][number]["status"] | "ready", { label: string; help: string }> = {
  ready: { label: "Ready", help: "A year or more of daily prices" },
  short: { label: "Too short", help: "Recently listed, or not fetched" },
  gaps: { label: "Gaps", help: "More than five days missing" },
  stale: { label: "Out of date", help: "Latest day missing" },
  empty: { label: "No data", help: "No daily prices stored" },
};
const STATUSES = Object.keys(STATUS) as (keyof typeof STATUS)[];

function DataTab({ isAdmin, onMessage }: Props) {
  const [data, setData] = useState<ManualData | null>(null);
  const [failed, setFailed] = useState(false);
  const load = useCallback(async () => {
    try {
      setData(await api.manualData());
      setFailed(false);
    } catch (error) {
      setFailed(true);
      onMessage(said(error, "Could not check the price history"));
    }
  }, [onMessage]);
  useEffect(() => {
    void load();
  }, [load]);
  const running = data?.job?.status === "running";
  usePolling(load, 20000, running);

  async function fetchHistory() {
    try {
      onMessage((await api.fetchManualHistory()).detail);
      await load();
    } catch (error) {
      onMessage(said(error, "Could not start the fetch"));
    }
  }

  if (!data) return failed ? <Empty>The price history could not be checked. Open this tab again to retry.</Empty> : <div className="skeleton h-40" aria-busy="true" />;
  return (
    <div className="space-y-5" data-testid="manual-data">
      <Panel
        title="Daily price history"
        note={`${data.shares} shares. A share needs ${data.minimum_sessions} trading days before it can be judged on its 200-day average and 52-week high.`}
        action={
          isAdmin ? (
            <button className="primary-button" disabled={running || data.market_hours || !data.not_ready.length} onClick={() => void fetchHistory()}>
              Fetch missing history
            </button>
          ) : null
        }
      >
        <dl className="grid grid-cols-2 gap-3 sm:grid-cols-5">
          {STATUSES.map((status) => (
            <div key={status} className="rounded-md border border-slate-800 p-3" data-testid={`history-${status}`}>
              <dt className="text-xs font-semibold text-slate-400">{STATUS[status].label}</dt>
              <dd className="mt-1 text-2xl font-bold text-white">{data.counts[status]}</dd>
              <dd className="mt-1 text-xs text-slate-500">{STATUS[status].help}</dd>
            </div>
          ))}
        </dl>
        {data.market_hours ? <p className="mt-3 text-xs text-amber-300">Market hours: a fetch waits until after 3:35 PM IST, so it never slows the intraday scanner.</p> : null}
        {data.job ? (
          <p className={`mt-3 text-sm ${data.job.status === "failed" ? "text-rose-300" : "text-slate-300"}`} data-testid="manual-history-job">
            <b>{data.job.status === "running" ? "Running." : data.job.status === "done" ? "Done." : "Failed."}</b> {data.job.detail}
          </p>
        ) : null}
      </Panel>

      <FundamentalsPanel isAdmin={isAdmin} onMessage={onMessage} />

      {data.not_ready.length ? (
        <Panel title="Shares not ready" note="The desk leaves these out until they are.">
          <Paged rows={data.not_ready} label="shares">
            {(rows) => (
              <div className="table-scroll"><table className="terminal-table w-full">
                <thead><tr><th>Share</th><th>Sector</th><th>State</th><th>Trading days</th><th>From</th><th>To</th></tr></thead>
                <tbody>
                  {rows.map((row) => (
                    <tr key={row.symbol}><td>{row.symbol}</td><td>{row.sector}</td><td>{STATUS[row.status].label}</td><td>{row.sessions}</td><td>{day(row.first)}</td><td>{day(row.last)}</td></tr>
                  ))}
                </tbody>
              </table></div>
            )}
          </Paged>
        </Panel>
      ) : null}

      <Panel title="Possible splits and bonuses" note="Overnight drops that match a split or bonus. Drops of a third or more are adjusted for; a smaller one could be a real fall, so it waits for a check." testId="manual-splits">
        {data.splits.length ? (
          <Paged rows={data.splits} label="drops">
            {(rows) => (
              <div className="table-scroll"><table className="terminal-table w-full">
                <thead><tr><th>Share</th><th>Day</th><th>Close before</th><th>Open</th><th>Factor</th><th>State</th></tr></thead>
                <tbody>
                  {rows.map((row) => (
                    <tr key={`${row.symbol}-${row.ex_date}`}><td>{row.symbol}</td><td>{day(row.ex_date)}</td><td>{formatPrice(row.previous_close)}</td><td>{formatPrice(row.open)}</td><td>{row.factor}</td><td>{row.confirmed ? "Confirmed" : row.adjusted ? "Adjusted, not confirmed" : "Needs a check"}</td></tr>
                  ))}
                </tbody>
              </table></div>
            )}
          </Paged>
        ) : <Empty>None found.</Empty>}
      </Panel>

      {data.unknown_sector.length ? (
        <Panel title={`Sector not known: ${data.unknown_sector.length}`} note="These have no sector yet. The sector limit counts all of them together as one sector.">
          <p className="break-words text-sm text-slate-300">{data.unknown_sector.join(", ")}</p>
        </Panel>
      ) : null}
    </div>
  );
}

// --- Settings ----------------------------------------------------------------------------

type NumberKey = { [K in keyof ManualDeskSettings]: ManualDeskSettings[K] extends number ? K : never }[keyof ManualDeskSettings];
type NumberField = { key: NumberKey; label: string; help?: string; min: number; max: number; step?: number };

const CAPITALS: [string, number][] = [["₹5 lakh", 500_000], ["₹10 lakh", 1_000_000], ["₹20 lakh", 2_000_000], ["₹1 crore", 10_000_000]];
const ALLOCATION: NumberField[] = [
  { key: "risk_per_trade_percent", label: "Risk in one trade (%)", min: 0.1, max: 3, step: 0.05 },
  { key: "max_position_percent", label: "Most in one share (%)", min: 1, max: 100 },
  { key: "max_sector_percent", label: "Most in one sector (%)", min: 1, max: 100 },
  { key: "max_open_risk_percent", label: "Risk of all open trades (%)", min: 0.1, max: 20, step: 0.1 },
  { key: "monthly_loss_stop_percent", label: "Stop new entries at a month's loss of (%)", min: 0.5, max: 30, step: 0.5 },
];
const MARKET_RISK: NumberField[] = [
  { key: "risk_multiplier_strong", label: "Strong market", min: 0, max: 1, step: 0.01 },
  { key: "risk_multiplier_range", label: "Sideways market", min: 0, max: 1, step: 0.01 },
  { key: "risk_multiplier_narrow", label: "Sideways, under 40% of shares above their 50-day average", min: 0, max: 1, step: 0.01 },
  { key: "risk_multiplier_weak", label: "Weak market, or NIFTY broken down (0 stops new purchases)", min: 0, max: 1, step: 0.01 },
];
const OTHER: NumberField[] = [
  { key: "invested_strong_percent", label: "Invested in a strong market, at most (%)", min: 0, max: 100 },
  { key: "invested_range_percent", label: "Invested in a sideways market, at most (%)", min: 0, max: 100 },
  { key: "invested_weak_percent", label: "Invested in a weak market, at most (%)", min: 0, max: 100 },
  { key: "max_positions", label: "Open positions, at most", min: 1, max: 30, step: 1 },
  { key: "max_holding_days", label: "Holding time, at most (trading days)", min: 5, max: 30, step: 1 },
  { key: "max_turnover_percent", label: "One order, at most (% of the share's daily trading)", min: 0.1, max: 5, step: 0.1 },
  { key: "slippage_bps", label: "Price lost each side in the scorecard (basis points, 100 = 1%)", min: 0, max: 50, step: 1 },
];
const SELECTION: NumberField[] = [
  { key: "candidates", label: "Shares sent to the AI each day", min: 20, max: 60, step: 1 },
  { key: "max_ideas", label: "Ideas a day, at most", help: "\"Buy nothing today\" is always a valid answer.", min: 1, max: 10, step: 1 },
];
const RUPEES: Partial<Record<NumberKey, true>> = { risk_per_trade_percent: true, max_position_percent: true, max_sector_percent: true, max_open_risk_percent: true, monthly_loss_stop_percent: true };
const NUMBERS: NumberKey[] = ["capital", ...[...ALLOCATION, ...MARKET_RISK, ...OTHER, ...SELECTION].map((field) => field.key)];

type Draft = Omit<ManualDeskSettings, NumberKey> & Record<NumberKey, string>;
// Numbers are kept as typed, so a field can be emptied and retyped.
const toDraft = (value: ManualDeskSettings) => ({ ...value, ...Object.fromEntries(NUMBERS.map((key) => [key, String(value[key])])) }) as unknown as Draft;
const toSettings = (draft: Draft) => ({ ...draft, ...Object.fromEntries(NUMBERS.map((key) => [key, Number(draft[key])])) }) as unknown as ManualDeskSettings;

function SettingsTab({ isAdmin, onMessage }: Props) {
  const [draft, setDraft] = useState<Draft | null>(null);
  const [failed, setFailed] = useState(false);
  const [reason, setReason] = useState("");
  const [saving, setSaving] = useState(false);
  useEffect(() => {
    api
      .manualDeskSettings()
      .then((view) => setDraft(toDraft(view.settings)))
      .catch((error) => {
        setFailed(true);
        onMessage(said(error, "Could not load the Manual Desk settings"));
      });
  }, [onMessage]);
  if (!draft) return failed ? <Empty>The settings could not be loaded. Open this tab again to retry.</Empty> : <div className="skeleton h-40" aria-busy="true" />;

  const capital = Number(draft.capital);
  const blank = NUMBERS.some((key) => draft[key].trim() === "");
  const field = ({ key, label, help, min, max, step = 1 }: NumberField) => (
    <label key={key} className="block text-sm">
      {label}
      <input type="number" className="field-input mt-1" min={min} max={max} step={step} value={draft[key]} disabled={!isAdmin} onChange={(event) => setDraft({ ...draft, [key]: event.target.value })} />
      {RUPEES[key] ? <span className="mt-1 block text-xs text-slate-400" data-testid={`rupees-${key}`}>{rupees((capital * Number(draft[key])) / 100)}</span> : null}
      {help ? <span className="mt-1 block text-xs text-slate-400">{help}</span> : null}
    </label>
  );

  async function save() {
    if (!draft) return;
    setSaving(true);
    try {
      const view = await api.saveManualDeskSettings({ ...toSettings(draft), reason: reason.trim() });
      setDraft(toDraft(view.settings));
      setReason("");
      onMessage("Manual Desk settings saved");
      window.dispatchEvent(new Event("sidra:controls-saved"));
    } catch (error) {
      onMessage(said(error, "Could not save"));
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="max-w-4xl space-y-5" data-testid="manual-settings">
      <Panel title="Manual Desk" note="Paper only. This desk has no way to send an order to a broker, and its settings touch no other desk.">
        <label className="flex items-center gap-2 text-sm">
          <input type="checkbox" checked={draft.enabled} disabled={!isAdmin} onChange={(event) => setDraft({ ...draft, enabled: event.target.checked })} />
          Desk on: read the market facts and run the AI analysis on schedule
        </label>
        <label className="mt-3 flex items-center gap-2 text-sm">
          <input type="checkbox" checked={draft.telegram} disabled={!isAdmin} onChange={(event) => setDraft({ ...draft, telegram: event.target.checked })} />
          Telegram messages: the evening plan, a morning warning, and paper trades
        </label>
      </Panel>
      <Panel title="Capital" note="Every limit below is a percentage of this, so changing it changes them all. It applies to new trades only.">
        <div className="flex flex-wrap items-end gap-3">
          <label className="block text-sm">
            Capital (₹)
            <input type="number" className="field-input mt-1" min={10000} step={10000} value={draft.capital} disabled={!isAdmin} onChange={(event) => setDraft({ ...draft, capital: event.target.value })} />
          </label>
          {CAPITALS.map(([label, amount]) => (
            <button key={amount} type="button" aria-pressed={capital === amount} className="secondary-button" disabled={!isAdmin} onClick={() => setDraft({ ...draft, capital: String(amount) })}>
              {label}
            </button>
          ))}
        </div>
      </Panel>
      <Panel title="Allocation" note="Every idea and every paper ticket follows these. A change counts for new trades only.">
        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">{[...ALLOCATION, ...OTHER].map(field)}</div>
      </Panel>
      <Panel title="Risk by market" note="The part of the usual risk in one trade that a new purchase may carry: 1 is all of it, 0 stops new purchases. The market is taken from the last analysis; without one in three trading days it counts as weak.">
        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">{MARKET_RISK.map(field)}</div>
      </Panel>
      <Panel title="Choosing shares" note="Used from the next analysis on.">
        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
          <label className="block text-sm">
            Shares to look at
            <select className="field-input mt-1" value={draft.universe} disabled={!isAdmin} onChange={(event) => setDraft({ ...draft, universe: event.target.value as Draft["universe"] })}>
              <option value="WATCHLIST">Your watchlist (about 500)</option>
              <option value="NIFTY200">NIFTY 200</option>
            </select>
          </label>
          {SELECTION.map(field)}
          <label className="block text-sm">
            AI model
            <select className="field-input mt-1" value={draft.ai_model} disabled={!isAdmin} onChange={(event) => setDraft({ ...draft, ai_model: event.target.value as Draft["ai_model"] })}>
              <option value="claude-sonnet-5-6">Claude Sonnet 5.6</option>
              <option value="claude-opus-5-6">Claude Opus 5.6</option>
              <option value="claude-haiku-5-5">Claude Haiku 5.5</option>
            </select>
            <span className="mt-1 block text-xs text-slate-400">Through your own Claude subscription.</span>
          </label>
          <label className="flex items-center gap-2 self-center text-sm">
            <input type="checkbox" checked={draft.ai_web_search} disabled={!isAdmin} onChange={(event) => setDraft({ ...draft, ai_web_search: event.target.checked })} />
            Let the AI search the web for news
          </label>
        </div>
      </Panel>
      <Panel title="Save">
        <label className="block text-sm">
          Reason for the change
          <input className="field-input mt-1" value={reason} disabled={!isAdmin} onChange={(event) => setReason(event.target.value)} />
        </label>
        <div className="mt-3 flex flex-wrap items-center gap-3">
          <button className="primary-button" disabled={!isAdmin || saving || blank || reason.trim().length < 10} onClick={() => void save()}>
            <Save className="h-4 w-4" />
            Save
          </button>
          <SaveHint isAdmin={isAdmin} reason={reason} extra={blank ? "Fill in every number." : null} />
        </div>
      </Panel>
    </div>
  );
}
