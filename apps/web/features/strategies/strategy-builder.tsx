"use client";

import { ChevronDown, ChevronRight, ExternalLink, FlaskConical, Hammer, PieChart, Save, Trash2 } from "lucide-react";
import { useEffect, useMemo, useState } from "react";

import {
  api,
  type BacktestRunDetail,
  type BuilderCatalog,
  type BuilderInstrument,
  type BuilderTemplate,
  type PaperStrategy,
} from "../../components/api";
import { Modal } from "../../components/modal";
import { formatPrice } from "../../lib/formatting";
import { StrategyRulesForm } from "./rules-form";

/**
 * Strategies > Builder.
 *
 * 1. Start from a paper-vetted intraday strategy type, or from a strategy you already have.
 *    Failed / retired intraday templates stay tucked under an archived disclosure so the
 *    workspace stays uncluttered.
 * 2. Set its rules.
 * 3. Backtest the draft on the shares the scanner watches -- nothing is saved.
 * 4. Save it (always Off and paper-only; mode changes happen in the Control center).
 */

type Source = { kind: "template"; type: string } | { kind: "copy" | "edit"; id: string };

const KNOWN_VETTED_TYPES = new Set(["gap-fade-vwap-v1", "results-orb-v1", "gap-fade-5m-v1"]);

function isVettedTemplate(item: BuilderTemplate): boolean {
  if (item.status === "VETTED") return true;
  if (item.status === "ARCHIVED") return false;
  return KNOWN_VETTED_TYPES.has(item.strategy_type);
}

function isoDaysAgo(days: number): string {
  return new Date(Date.now() + 5.5 * 3600 * 1000 - days * 86400 * 1000).toISOString().slice(0, 10);
}

function errorText(error: unknown, fallback: string): string {
  return error instanceof Error ? error.message : fallback;
}

export function StrategyBuilder({
  isAdmin,
  onMessage,
  onOpenControlCenter,
  onOpenPortfolio,
}: {
  isAdmin: boolean;
  onMessage: (message: string) => void;
  onOpenControlCenter: () => void;
  onOpenPortfolio?: () => void;
}) {
  const [catalog, setCatalog] = useState<BuilderCatalog | null>(null);
  const [instruments, setInstruments] = useState<BuilderInstrument[]>([]);
  const [source, setSource] = useState<Source | null>(null);
  const [draft, setDraft] = useState<PaperStrategy | null>(null);
  const [picked, setPicked] = useState<string[]>([]);
  const [start, setStart] = useState(isoDaysAgo(28));
  const [end, setEnd] = useState(isoDaysAgo(1));
  const [run, setRun] = useState<BacktestRunDetail | null>(null);
  const [running, setRunning] = useState(false);
  const [reason, setReason] = useState("");
  const [deleting, setDeleting] = useState<{ id: string; name: string } | null>(null);
  const [showArchived, setShowArchived] = useState(false);

  const load = () =>
    void api
      .builderCatalog()
      .then(setCatalog)
      .catch((error: unknown) => onMessage(errorText(error, "Could not load the builder")));

  useEffect(load, []); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    void api
      .builderInstruments()
      .then(setInstruments)
      .catch(() => setInstruments([]));
  }, []);

  const editing = source?.kind === "edit" ? catalog?.strategies.find((item) => item.id === source.id) : undefined;
  const template = useMemo(
    () => catalog?.templates.find((item) => item.strategy_type === draft?.strategy_type),
    [catalog, draft?.strategy_type],
  );

  const { primaryTemplates, archivedTemplates } = useMemo(() => {
    const all = catalog?.templates ?? [];
    const vetted = all.filter(isVettedTemplate);
    const archived = all.filter((item) => !isVettedTemplate(item));
    // If a minimal catalog only contains non-vetted items (e.g. legacy mock), show them directly.
    if (vetted.length === 0) {
      return { primaryTemplates: all, archivedTemplates: [] as BuilderTemplate[] };
    }
    return { primaryTemplates: vetted, archivedTemplates: archived };
  }, [catalog]);

  function begin(next: Source) {
    if (!catalog) return;
    setSource(next);
    setRun(null);
    if (next.kind === "template") {
      const found = catalog.templates.find((item) => item.strategy_type === next.type);
      if (found) setDraft({ ...found.defaults });
    } else {
      const found = catalog.strategies.find((item) => item.id === next.id);
      if (!found) return;
      setDraft(
        next.kind === "copy"
          ? { ...found.configuration, id: "new", name: `${found.name} (copy)`.slice(0, 80), enabled: false, live_orders: false, version: 1 }
          : { ...found.configuration },
      );
    }
  }

  function togglePicked(token: string) {
    setPicked((current) =>
      current.includes(token) ? current.filter((item) => item !== token) : current.length >= 10 ? current : [...current, token],
    );
  }

  async function backtest() {
    if (!draft) return;
    if (!picked.length) return onMessage("Pick at least one share to test on.");
    setRunning(true);
    setRun(null);
    try {
      setRun(await api.backtestDraft({ draft, start_date: start, end_date: end, instrument_tokens: picked }));
    } catch (error) {
      onMessage(errorText(error, "The backtest failed"));
    } finally {
      setRunning(false);
    }
  }

  async function save() {
    if (!draft) return;
    try {
      if (editing) {
        await api.saveStrategy(editing.id, draft, reason);
        onMessage(`Saved the rules of ${draft.name}. Its mode (${editing.mode.toLowerCase()}) is unchanged.`);
      } else {
        await api.saveNewStrategy(draft, reason);
        onMessage(`Saved ${draft.name}, switched off. Set it to Paper in the control center to start paper trading it.`);
      }
      setSource(null);
      setDraft(null);
      setRun(null);
      setReason("");
      load();
    } catch (error) {
      onMessage(errorText(error, "Could not save the strategy"));
    }
  }

  async function remove() {
    if (!deleting) return;
    try {
      await api.deleteStrategy(deleting.id);
      onMessage(`Deleted ${deleting.name}.`);
      setDeleting(null);
      load();
    } catch (error) {
      onMessage(errorText(error, "Could not delete the strategy"));
    }
  }

  if (!isAdmin) {
    return (
      <article className="panel mt-6 p-5 text-sm text-slate-400">
        Only an administrator can build or change strategies. The control center shows what each one is doing.
      </article>
    );
  }

  const summary = run?.summary;

  function renderTemplateCard(item: BuilderTemplate, archived = false) {
    const chosen = source?.kind === "template" && source.type === item.strategy_type;
    return (
      <button
        key={item.strategy_type}
        type="button"
        role="radio"
        aria-checked={chosen}
        onClick={() => begin({ kind: "template", type: item.strategy_type })}
        className={`rounded-md border p-3.5 text-left transition ${
          chosen
            ? "border-[var(--primary)] bg-[var(--primary-soft)]"
            : archived
            ? "border-slate-800/80 opacity-85 hover:border-slate-600 hover:opacity-100"
            : "border-slate-800 hover:border-slate-600"
        }`}
      >
        <div className="flex flex-wrap items-center justify-between gap-2">
          <span className="text-sm font-semibold text-white">{item.name}</span>
          {item.verdict && (
            <span className={`status-pill ${archived ? "status-bad" : "status-good"}`}>
              {item.verdict}
            </span>
          )}
        </div>
        <span className="mt-1.5 block text-xs leading-5 text-slate-400">{item.about}</span>
      </button>
    );
  }

  return (
    <section className="mt-6 space-y-5" data-testid="strategy-builder">
      {deleting && (
        <Modal
          title={`Delete ${deleting.name}?`}
          eyebrow="Strategy builder"
          tone="warning"
          role="alertdialog"
          testId="delete-confirm"
          onClose={() => setDeleting(null)}
          footer={
            <>
              <button className="secondary-button" onClick={() => setDeleting(null)}>
                Cancel
              </button>
              <button className="danger-button" onClick={() => void remove()}>
                Yes, delete it
              </button>
            </>
          }
        >
          <p className="text-sm text-slate-300">Only the configuration goes. Its past signals, trades and backtests are kept.</p>
        </Modal>
      )}

      <article className="panel p-5 sm:p-7">
        <div className="flex items-center gap-3 border-b border-slate-800 pb-4">
          <Hammer className="h-5 w-5 text-emerald-400" />
          <div>
            <p className="eyebrow">Step 1 · Start from</p>
            <h3 className="font-semibold text-white">Vetted intraday strategy types, or one you already have</h3>
            <p className="mt-1 text-xs text-slate-400">
              New strategies are always saved <strong>Off</strong> and paper-only. Nothing here can place a real order.
            </p>
          </div>
        </div>

        <div className="mt-4 grid gap-3 sm:grid-cols-2" role="radiogroup" aria-label="Strategy type">
          {primaryTemplates.map((item) => renderTemplateCard(item, false))}
        </div>

        {/* Validated Monthly Portfolio Desk Callout */}
        <div className="glass-inset mt-4 flex flex-wrap items-center justify-between gap-3 rounded-md p-3.5">
          <div className="flex items-start gap-2.5">
            <PieChart className="mt-0.5 h-4 w-4 shrink-0 text-emerald-400" />
            <div className="text-xs leading-5 text-slate-400">
              <strong className="text-white">Validated Monthly Portfolio Rules (19y + Sealed Holdout PASS):</strong>{" "}
              <span className="font-mono">V3_SHARPE_MOM20</span>, <span className="font-mono">V2_MOMLV20</span>, and{" "}
              <span className="font-mono">V4_COMPACT_MOMLV12</span> use locked research rules and are switched On/Off directly from the Control center.
            </div>
          </div>
          <div className="flex flex-wrap gap-2">
            <button type="button" className="secondary-button px-2.5 py-1.5 text-xs" onClick={onOpenControlCenter}>
              Control center
            </button>
            {onOpenPortfolio && (
              <button type="button" className="secondary-button px-2.5 py-1.5 text-xs" onClick={onOpenPortfolio}>
                <ExternalLink className="h-3.5 w-3.5" />
                Portfolio desk
              </button>
            )}
          </div>
        </div>

        {/* Collapsible Archived / Failed Backtest Templates */}
        {archivedTemplates.length > 0 && (
          <div className="mt-4 border-t border-slate-800 pt-3">
            <button
              type="button"
              onClick={() => setShowArchived((v) => !v)}
              className="flex items-center gap-2 text-xs font-medium text-slate-400 hover:text-white"
              data-testid="toggle-archived-templates"
            >
              {showArchived ? <ChevronDown className="h-4 w-4" /> : <ChevronRight className="h-4 w-4" />}
              Archived / failed backtest templates ({archivedTemplates.length}) — not recommended for paper or live
            </button>
            {showArchived && (
              <div className="mt-3 grid gap-2 sm:grid-cols-2 xl:grid-cols-3" role="radiogroup" aria-label="Archived strategy types">
                {archivedTemplates.map((item) => renderTemplateCard(item, true))}
              </div>
            )}
          </div>
        )}

        {catalog && catalog.strategies.length > 0 && (
          <div className="table-scroll mt-5 border-t border-slate-800 pt-4">
            <p className="mb-2 text-xs font-semibold uppercase tracking-wide text-slate-500">Your active intraday configurations</p>
            <table className="w-full text-sm">
              <tbody>
                {catalog.strategies.map((item) => (
                  <tr key={item.id} className="border-t border-slate-800/60" data-testid={`existing-${item.id}`}>
                    <td className="py-2 pr-3 text-white">
                      {item.name} <span className="text-xs text-slate-500">v{item.version}</span>
                    </td>
                    <td className="py-2 pr-3">
                      <span className={`status-pill ${item.mode === "LIVE" ? "status-bad" : item.mode === "PAPER" ? "status-good" : "status-watch"}`}>
                        {item.mode === "LIVE" ? "Live" : item.mode === "PAPER" ? "Paper" : "Off"}
                      </span>
                    </td>
                    <td className="whitespace-nowrap py-2 text-right">
                      <button className="secondary-button px-2 py-1 text-xs" onClick={() => begin({ kind: "copy", id: item.id })}>
                        Copy
                      </button>{" "}
                      <button
                        className="secondary-button px-2 py-1 text-xs"
                        disabled={item.mode === "LIVE"}
                        title={item.mode === "LIVE" ? "A live strategy is edited from the control center, with a real-money confirmation." : undefined}
                        onClick={() => begin({ kind: "edit", id: item.id })}
                      >
                        Edit
                      </button>{" "}
                      <button
                        className="secondary-button px-2 py-1 text-xs"
                        disabled={item.mode !== "OFF"}
                        title={item.mode !== "OFF" ? "Only a strategy that is Off can be deleted." : undefined}
                        aria-label={`Delete ${item.name}`}
                        onClick={() => setDeleting({ id: item.id, name: item.name })}
                      >
                        <Trash2 className="h-3.5 w-3.5" />
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </article>

      {draft && (
        <article className="panel p-5 sm:p-7" data-testid="builder-rules">
          <p className="eyebrow">Step 2 · Rules{editing ? ` · editing ${editing.name}` : ""}</p>
          <h3 className="font-semibold text-white">{template?.name ?? draft.strategy_type}</h3>
          {template && <p className="mt-1 text-xs text-slate-400">{template.about}</p>}
          <div className="mt-4">
            <StrategyRulesForm draft={draft} onChange={setDraft} instruments={instruments} />
          </div>
        </article>
      )}

      {draft && (
        <article className="panel p-5 sm:p-7" data-testid="builder-test">
          <div className="flex items-center gap-3">
            <FlaskConical className="h-5 w-5 text-sky-300" />
            <div>
              <p className="eyebrow">Step 3 · Test</p>
              <h3 className="font-semibold text-white">Backtest this draft, without saving it</h3>
              <p className="mt-1 text-xs text-slate-400">
                Replays the stored 1-minute candles with today&apos;s charges and account limits. Up to 10 shares and 32 days a run.
                A few weeks is an anecdote, not proof.
              </p>
            </div>
          </div>
          <div className="mt-4 flex flex-wrap items-end gap-3">
            <label className="field-label">
              From
              <input aria-label="Backtest from" className="field-input mt-1" type="date" value={start} onChange={(event) => setStart(event.target.value)} />
            </label>
            <label className="field-label">
              To
              <input aria-label="Backtest to" className="field-input mt-1" type="date" value={end} onChange={(event) => setEnd(event.target.value)} />
            </label>
            <span className="text-xs text-slate-500">{picked.length}/10 shares picked</span>
          </div>
          <div className="mt-3 flex max-h-48 flex-wrap gap-2 overflow-y-auto" aria-label="Shares to test on">
            {instruments.map((item) => (
              <label
                key={item.instrument_token}
                className={`cursor-pointer rounded border px-2 py-1 text-xs ${picked.includes(item.instrument_token) ? "border-[var(--primary)] bg-[var(--primary-soft)] text-[var(--primary)]" : "border-slate-700 text-slate-400"}`}
              >
                <input
                  type="checkbox"
                  className="sr-only"
                  checked={picked.includes(item.instrument_token)}
                  onChange={() => togglePicked(item.instrument_token)}
                />
                {item.symbol}
              </label>
            ))}
            {!instruments.length && <span className="text-xs text-slate-500">No watchlist shares found.</span>}
          </div>
          <button className="primary-button mt-4" disabled={running || !picked.length} onClick={() => void backtest()}>
            <FlaskConical className="h-4 w-4" />
            {running ? "Replaying candles…" : "Run backtest"}
          </button>
          {summary && (
            <div className="mt-4 grid gap-3 sm:grid-cols-5" data-testid="builder-result">
              {[
                ["Trades", String(summary.trades)],
                ["Win rate", `${summary.win_rate}%`],
                ["Net P&L after charges", `₹${formatPrice(summary.net_pnl)}`],
                ["Profit factor", summary.profit_factor == null ? "—" : String(summary.profit_factor)],
                ["Worst drawdown", `₹${formatPrice(summary.max_drawdown)}`],
              ].map(([label, value]) => (
                <div key={label} className="glass-inset rounded-md p-3">
                  <p className="text-xs text-slate-500">{label}</p>
                  <p className="numeric mt-1 text-lg font-semibold text-white">{value}</p>
                </div>
              ))}
            </div>
          )}
        </article>
      )}

      {draft && (
        <article className="panel p-5 sm:p-7">
          <p className="eyebrow">Step 4 · Save</p>
          <h3 className="font-semibold text-white">{editing ? "Save these rules" : "Save as a new strategy (Off, paper only)"}</h3>
          <div className="mt-3 flex flex-wrap items-end gap-3">
            <label className="field-label min-w-[16rem] flex-1">
              Why (kept in the change history)
              <input className="field-input mt-1" value={reason} maxLength={300} onChange={(event) => setReason(event.target.value)} />
            </label>
            <button className="primary-button" onClick={() => void save()}>
              <Save className="h-4 w-4" />
              {editing ? "Save changes" : "Save strategy"}
            </button>
            <button className="secondary-button" onClick={onOpenControlCenter}>
              Open control center
            </button>
          </div>
        </article>
      )}
    </section>
  );
}
