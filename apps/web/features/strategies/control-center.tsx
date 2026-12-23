"use client";

import { ExternalLink, FileText, Pencil, Radio, ShieldAlert, Trash2 } from "lucide-react";
import { type ReactNode, useCallback, useEffect, useState } from "react";

import {
  api,
  type PaperStrategy,
  type PortfolioOverview,
  type PortfolioVariantInfo,
  type StrategyDemotion,
  type StrategyMode,
  type SwingStrategy,
} from "../../components/api";
import { Modal } from "../../components/modal";
import { StrategyEditor } from "./strategy-editor";

/**
 * Every strategy across Intraday, Swing, and Monthly Portfolio, and what each
 * one is doing: Off, Paper, or Live.
 *
 * The one place a strategy's mode changes. Each change is saved on its own,
 * after a confirmation that says what it will do -- and for Live, that it
 * sends real orders with real money. Intraday live goes through the server's
 * confirmation gates; Swing live stays disabled until swing risk limits exist;
 * Portfolio live stays managed through Portfolio > Live desk with explicit
 * monthly plan approval.
 */

export function modeOf(item: Pick<PaperStrategy, "enabled" | "live_orders">): StrategyMode {
  if (!item.enabled) return "OFF";
  return item.live_orders ? "LIVE" : "PAPER";
}

const MODE_TEXT: Record<StrategyMode, string> = {
  OFF: "Off — not evaluated, no signals.",
  PAPER: "Paper — signals and simulated fills only. No order reaches the broker.",
  LIVE: "Live — sends real orders with real money, through every live safety gate.",
};

const PORTFOLIO_MODE_TEXT: Record<StrategyMode, string> = {
  OFF: "Off — excluded from monthly paper rebalances.",
  PAPER: "Paper — runs automatically at each month-end rebalance on the paper ledger. No broker order.",
  LIVE: "Live — real-money monthly orders require explicit approval in Portfolio > Live desk.",
};

const PORTFOLIO_LIVE_BLOCKED =
  "Real-money monthly orders use explicit plan approval in Portfolio > Live desk (live safety lock enforced).";

const SWING_LABELS: Record<string, string> = {
  "swing-trend-pullback-v1": "Trend Pullback",
  "swing-base-breakout-v1": "Base Breakout",
};

const PORTFOLIO_ORDER = ["V3_SHARPE_MOM20", "V2_MOMLV20", "V4_COMPACT_MOMLV12", "V1_MOM20"];

type Pending = {
  desk: "intraday" | "swing" | "portfolio";
  id: string;
  name: string;
  from: StrategyMode;
  to: StrategyMode;
};

function portfolioModeOf(overview: PortfolioOverview | null, variantId: string): StrategyMode {
  if (!overview || !overview.settings.enabled) return "OFF";
  return overview.settings.variants.includes(variantId) ? "PAPER" : "OFF";
}

function orderedPortfolioVariants(variants: PortfolioVariantInfo[]): PortfolioVariantInfo[] {
  return [...variants].sort((a, b) => {
    const ia = PORTFOLIO_ORDER.indexOf(a.id);
    const ib = PORTFOLIO_ORDER.indexOf(b.id);
    const ra = ia === -1 ? 99 : ia;
    const rb = ib === -1 ? 99 : ib;
    return ra - rb || a.name.localeCompare(b.name);
  });
}

export function StrategyControlCenter({
  strategies,
  isAdmin,
  onIntradayChanged,
  onModeChanged,
  onMessage,
  onDetails,
  onOpenPortfolio,
}: {
  strategies: PaperStrategy[];
  isAdmin: boolean;
  onIntradayChanged: (next: PaperStrategy[]) => void;
  onModeChanged?: () => void;
  onMessage: (message: string) => void;
  onDetails?: (id: string) => void;
  onOpenPortfolio?: () => void;
}) {
  const [swing, setSwing] = useState<SwingStrategy[]>([]);
  const [portfolio, setPortfolio] = useState<PortfolioOverview | null>(null);
  const [demotion, setDemotion] = useState<StrategyDemotion | null>(null);
  useEffect(() => {
    void api
      .strategyDemotion()
      .then(setDemotion)
      .catch(() => setDemotion(null));
  }, [strategies]);
  const [pending, setPending] = useState<Pending | null>(null);
  const [editing, setEditing] = useState<PaperStrategy | null>(null);
  const [deleting, setDeleting] = useState<PaperStrategy | null>(null);
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);

  const loadSwing = useCallback(async () => {
    try {
      setSwing(await api.swingStrategies());
    } catch {
      setSwing([]);
    }
  }, []);

  const loadPortfolio = useCallback(async () => {
    try {
      setPortfolio(await api.portfolioOverview());
    } catch {
      setPortfolio(null);
    }
  }, []);

  useEffect(() => {
    void loadSwing();
    void loadPortfolio();
  }, [loadSwing, loadPortfolio]);

  async function confirm() {
    if (!pending) return;
    setBusy(true);
    try {
      if (pending.desk === "intraday") {
        onIntradayChanged(await api.setStrategyMode(pending.id, pending.to, pending.to === "LIVE", reason || null));
      } else if (pending.desk === "swing") {
        setSwing(await api.setSwingStrategyMode(pending.id, pending.to, reason || null));
      } else if (portfolio) {
        const cur = portfolio.settings;
        let nextEnabled = cur.enabled;
        let nextVariants = [...cur.variants];
        if (pending.to === "PAPER") {
          nextEnabled = true;
          nextVariants = cur.enabled
            ? Array.from(new Set([...cur.variants, pending.id]))
            : [pending.id];
        } else {
          const remaining = cur.variants.filter((v) => v !== pending.id);
          if (remaining.length > 0) {
            nextEnabled = true;
            nextVariants = remaining;
          } else {
            // Backend requires at least one variant in the saved list; setting enabled=false pauses all books.
            nextEnabled = false;
            nextVariants = [pending.id];
          }
        }
        const saved = await api.savePortfolioSettings({
          enabled: nextEnabled,
          monthly_contribution: cur.monthly_contribution,
          variants: nextVariants,
          reason: reason || null,
        });
        setPortfolio((prev) => (prev ? { ...prev, settings: saved } : prev));
      }
      onModeChanged?.();
      onMessage(`${pending.name} is now ${pending.to.toLowerCase()}.`);
      setPending(null);
      setReason("");
    } catch (error) {
      onMessage(error instanceof Error ? error.message : "Could not change the mode");
    } finally {
      setBusy(false);
    }
  }

  async function remove() {
    if (!deleting) return;
    setBusy(true);
    try {
      onIntradayChanged(await api.deleteStrategy(deleting.id));
      onModeChanged?.();
      onMessage(`Deleted ${deleting.name}.`);
      setDeleting(null);
    } catch (error) {
      onMessage(error instanceof Error ? error.message : "Could not delete the strategy");
    } finally {
      setBusy(false);
    }
  }

  const portfolioVariants = portfolio ? orderedPortfolioVariants(portfolio.variants) : [];

  return (
    <article className="panel overflow-hidden" data-testid="strategy-control-center">
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-800 px-5 py-4">
        <div className="flex items-center gap-3">
          <Radio className="h-5 w-5 text-emerald-400" />
          <div>
            <p className="eyebrow">What runs, and with what money</p>
            <h3 className="font-semibold text-white">Strategy control center</h3>
          </div>
        </div>
        {portfolio && (
          <span className="status-pill status-muted">
            Portfolio SIP: ₹{portfolio.settings.monthly_contribution.toLocaleString("en-IN")}/mo
          </span>
        )}
      </div>
      <div className="table-scroll">
        <table className="terminal-table">
          <thead>
            <tr>
              <th>Strategy</th>
              <th>Desk</th>
              <th>Mode</th>
              <th>What it means</th>
              <th>Action</th>
            </tr>
          </thead>
          <tbody>
            {portfolioVariants.map((variant) => {
              const mode = portfolioModeOf(portfolio, variant.id);
              const badge = variant.evidence === "VALIDATED" ? "Validated (19y + holdout PASS)" : variant.evidence;
              return (
                <ModeRow
                  key={variant.id}
                  id={`portfolio-${variant.id}`}
                  name={variant.name}
                  detail={`${variant.id} · ${badge}`}
                  badge={variant.evidence === "VALIDATED" ? "PASS" : undefined}
                  desk="Portfolio"
                  mode={mode}
                  modeText={PORTFOLIO_MODE_TEXT[mode]}
                  isAdmin={isAdmin}
                  liveBlocked={PORTFOLIO_LIVE_BLOCKED}
                  onPick={(to) => setPending({ desk: "portfolio", id: variant.id, name: variant.name, from: mode, to })}
                  actions={
                    onOpenPortfolio ? (
                      <button
                        type="button"
                        className="secondary-button px-2.5 py-1 text-xs"
                        onClick={onOpenPortfolio}
                      >
                        <ExternalLink className="h-3.5 w-3.5" />
                        Portfolio desk
                      </button>
                    ) : (
                      <span className="text-xs text-slate-500">Monthly desk</span>
                    )
                  }
                />
              );
            })}
            {strategies.map((item) => (
              <ModeRow
                key={item.id}
                id={`intraday-${item.id}`}
                name={item.name}
                detail={demotionNote(item, demotion)}
                desk="Intraday"
                mode={modeOf(item)}
                isAdmin={isAdmin}
                liveBlocked={null}
                onPick={(to) => setPending({ desk: "intraday", id: item.id, name: item.name, from: modeOf(item), to })}
                actions={
                  <div className="flex gap-1.5">
                    {isAdmin && (
                      <button className="secondary-button px-2 py-1 text-xs" aria-label={`Edit ${item.name}`} onClick={() => setEditing(item)}>
                        <Pencil className="h-3.5 w-3.5" />
                        Edit
                      </button>
                    )}
                    {onDetails && (
                      <button className="secondary-button px-2 py-1 text-xs" aria-label={`Details of ${item.name}`} title="Details" onClick={() => onDetails(item.id)}>
                        <FileText className="h-3.5 w-3.5" />
                      </button>
                    )}
                    {isAdmin && modeOf(item) === "OFF" && (
                      <button className="secondary-button px-2 py-1 text-xs" aria-label={`Delete ${item.name}`} title="Delete" onClick={() => setDeleting(item)}>
                        <Trash2 className="h-3.5 w-3.5" />
                      </button>
                    )}
                  </div>
                }
              />
            ))}
            {swing.map((item) => (
              <ModeRow
                key={item.id}
                id={`swing-${item.id}`}
                name={SWING_LABELS[item.id] ?? item.name}
                detail={item.evidence}
                desk="Swing"
                mode={item.mode}
                isAdmin={isAdmin}
                liveBlocked={item.live_available ? null : item.live_blocked_reason}
                onPick={(to) =>
                  setPending({ desk: "swing", id: item.id, name: SWING_LABELS[item.id] ?? item.name, from: item.mode, to })
                }
                actions={<span className="text-xs text-slate-500">Mode only</span>}
              />
            ))}
          </tbody>
        </table>
      </div>

      {pending && (
        <Modal
          role="alertdialog"
          testId="mode-confirm"
          busy={busy}
          tone={pending.to === "LIVE" ? "danger" : "warning"}
          eyebrow={
            pending.desk === "intraday"
              ? "Intraday strategy"
              : pending.desk === "portfolio"
              ? "Monthly portfolio strategy"
              : "Swing strategy"
          }
          title={`${pending.name}: ${pending.from.toLowerCase()} → ${pending.to.toLowerCase()}?`}
          onClose={() => setPending(null)}
          footer={
            <>
              <button disabled={busy} onClick={() => setPending(null)} className="secondary-button">
                Cancel
              </button>
              <button disabled={busy} onClick={() => void confirm()} className={pending.to === "LIVE" ? "danger-button" : "primary-button"}>
                {pending.to === "LIVE" ? "Yes, trade this live" : `Yes, set to ${pending.to.toLowerCase()}`}
              </button>
            </>
          }
        >
          <p className={`flex items-center gap-2 text-sm ${pending.to === "LIVE" ? "font-semibold text-rose-300" : "text-slate-300"}`}>
            {pending.to === "LIVE" && <ShieldAlert className="h-4 w-4" />}
            {pending.desk === "portfolio" ? PORTFOLIO_MODE_TEXT[pending.to] : MODE_TEXT[pending.to]}
          </p>
          {pending.to === "LIVE" && (
            <p className="mt-2 text-xs font-semibold leading-5 text-rose-300">
              Real money. Orders go to the broker automatically under your current approval mode and limits.
            </p>
          )}
          <label className="field-label mt-4 block">
            Why (kept in the change history)
            <input
              className="field-input mt-1"
              value={reason}
              maxLength={300}
              onChange={(event) => setReason(event.target.value)}
              placeholder="e.g. forward test before going live"
            />
          </label>
        </Modal>
      )}

      {editing && (
        <StrategyEditor strategy={editing} onClose={() => setEditing(null)} onSaved={onIntradayChanged} onMessage={onMessage} />
      )}

      {deleting && (
        <Modal
          role="alertdialog"
          testId="delete-confirm"
          busy={busy}
          tone="warning"
          eyebrow="Intraday strategy"
          title={`Delete ${deleting.name}?`}
          onClose={() => setDeleting(null)}
          footer={
            <>
              <button disabled={busy} className="secondary-button" onClick={() => setDeleting(null)}>
                Cancel
              </button>
              <button disabled={busy} className="danger-button" onClick={() => void remove()}>
                Yes, delete it
              </button>
            </>
          }
        >
          <p className="text-sm text-slate-300">It is Off. Only the configuration goes; its past signals, trades and backtests are kept.</p>
        </Modal>
      )}
    </article>
  );
}

/** The demotion rule's last word on a live strategy, under its name. */
function demotionNote(item: PaperStrategy, demotion: StrategyDemotion | null): string {
  const base = `v${item.version}`;
  const last = demotion?.last[item.strategy_type];
  if (!item.live_orders || !demotion) return base;
  if (!last) return `${base} · live record from ${demotion.since[item.strategy_type] ?? demotion.rule.rule_start}; checked after the close`;
  return `${base} · live ${last.trades} trade(s), ${last.total_r >= 0 ? "+" : ""}${last.total_r.toFixed(2)}R. Moves to paper at ${demotion.rule.fuse_r}R in the first ${demotion.rule.fuse_trades}, or mean+2SE < 0 from ${demotion.rule.test_from}.`;
}

function ModeRow({
  id,
  name,
  detail,
  badge,
  desk,
  mode,
  modeText,
  isAdmin,
  liveBlocked,
  onPick,
  actions,
}: {
  id: string;
  name: string;
  detail: string;
  badge?: string;
  desk: string;
  mode: StrategyMode;
  modeText?: string;
  isAdmin: boolean;
  liveBlocked: string | null;
  onPick: (to: StrategyMode) => void;
  actions?: ReactNode;
}) {
  const tone: Record<StrategyMode, string> = {
    OFF: "border-slate-600 bg-slate-500/15 text-slate-200",
    PAPER: "border-sky-500/50 bg-sky-500/15 text-sky-300",
    LIVE: "border-rose-500/60 bg-rose-500/20 text-rose-300",
  };
  const description = modeText ?? MODE_TEXT[mode];
  return (
    <tr data-testid={`mode-row-${id}`}>
      <td className="!whitespace-normal align-top">
        <div className="min-w-[14rem] max-w-[19rem] whitespace-normal break-words">
          <div className="flex flex-wrap items-center gap-1.5">
            <strong className="text-white">{name}</strong>
            {badge && <span className="status-pill status-good">{badge}</span>}
          </div>
          <span className="text-[11px] leading-4 opacity-80">{detail}</span>
        </div>
      </td>
      <td className="align-top">
        <span className={`status-pill ${desk === "Portfolio" ? "status-good" : "status-muted"}`}>{desk}</span>
      </td>
      <td className="align-top">
        <div className="inline-flex overflow-hidden rounded-md border border-slate-700" role="group" aria-label={`${name} mode`}>
          {(["OFF", "PAPER", "LIVE"] as StrategyMode[]).map((option) => {
            const blocked = option === "LIVE" && liveBlocked !== null;
            const active = option === mode;
            return (
              <button
                key={option}
                type="button"
                aria-pressed={active}
                title={blocked ? liveBlocked ?? "" : undefined}
                disabled={!isAdmin || active || blocked}
                onClick={() => onPick(option)}
                className={`px-3 py-1 text-xs font-semibold ${active ? tone[option] : "text-slate-400 hover:text-white"} ${blocked ? "cursor-not-allowed opacity-40" : ""}`}
              >
                {option === "OFF" ? "Off" : option === "PAPER" ? "Paper" : "Live"}
              </button>
            );
          })}
        </div>
      </td>
      <td className="!whitespace-normal align-top text-xs leading-5 text-slate-400">
        <div className="max-w-[20rem] whitespace-normal break-words sm:min-w-[15rem]">
          {liveBlocked && mode !== "LIVE" ? `${description} ${liveBlocked}` : description}
        </div>
      </td>
      <td className="align-top">{actions}</td>
    </tr>
  );
}
