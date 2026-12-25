"use client";

import { ExternalLink, Sparkles } from "lucide-react";
import { type ReactNode, useCallback, useEffect, useState } from "react";

import { api, type ManualAnalysis, type ManualBrief, type ManualDrop, type ManualIdea, type ManualRejectReason, type ManualSource, type ManualStance } from "../../components/api";
import { Paged } from "../../components/paged";
import { formatPrice } from "../../lib/formatting";
import { usePolling } from "../../lib/use-polling";
import { day, Empty, moment, Panel, type Props, rupees, said } from "./shared";
import { TicketButton } from "./ticket";

/** What the AI said, and what the app's checks made of it. Its words are shown as plain text only. */

const STANCE: Record<ManualStance, { label: string; pill: string }> = {
  STRONG: { label: "Strong", pill: "status-good" },
  RANGE: { label: "Sideways", pill: "status-muted" },
  WEAK: { label: "Weak", pill: "status-bad" },
};
const CONNECTION: Record<ManualAnalysis["connection"]["status"], { label: string; pill: string; help: string }> = {
  READY: { label: "Connected", pill: "status-good", help: "The AI worker is running and signed in to your Claude plan." },
  NO_LOGIN: { label: "No Claude login", pill: "status-bad", help: "The AI worker is running but has no Claude token." },
  OFFLINE: { label: "Not connected", pill: "status-bad", help: "The AI worker is not running. The market facts still work." },
};
const KIND: Record<ManualBrief["kind"], string> = { DAILY: "Daily analysis", MORNING: "Morning check", WEEKLY: "Weekend review" };
const VERDICT = {
  STILL_VALID: { label: "Still valid", pill: "status-good" },
  ENTRY_ADJUSTMENT: { label: "Better entry", pill: "status-muted" },
  WAIT: { label: "Wait", pill: "status-muted" },
  CANCELLED: { label: "Drop", pill: "status-bad" },
  KEEP: { label: "Keep", pill: "status-good" },
  CAUTION: { label: "Caution", pill: "status-muted" },
  DROP: { label: "Drop", pill: "status-bad" },
};
const SOURCE_NAME: Record<string, string> = { filings: "Filings", fii_dii: "FII / DII", deals: "Bulk and block deals", surveillance: "ASM / GSM / ESM", results: "Results dates" };
const CHECKED = { ...VERDICT, NOT_CHECKED: { label: "Not checked", pill: "status-bad" } };
const ENDED: Partial<Record<ManualIdea["status"], string>> = { TARGET: "Target", STOP: "Stop", TIME: "Time up", EXPIRED: "Not bought", REJECTED: "Rejected", UNRESOLVED: "Unresolved" };
const REJECT_REASONS: [ManualRejectReason, string][] = [
  ["RISK", "Too risky"], ["SETUP", "Do not trust the setup"], ["NEWS", "News about the company or market"],
  ["SECTOR", "Enough in this sector"], ["CASH", "No money for it"], ["OTHER", "Another reason"],
];
const ENTRY = { MARKET: "Buy at the next open, near", TRIGGER: "Buy when it rises to", LIMIT: "Buy when it falls to" };

const FIGURES: [string, string, string][] = [
  ["sales_growth_3y_percent", "Sales growth", "%"], ["profit_growth_3y_percent", "Profit growth", "%"], ["roe_percent", "ROE", "%"], ["roce_percent", "ROCE", "%"],
  ["debt_to_equity", "Debt to equity", ""], ["promoter_percent", "Promoters", "%"], ["pledged_percent", "Pledged", "%"], ["pe", "P/E", ""],
];

const signed = (value: number, unit = "%") => `${value > 0 ? "+" : ""}${value.toFixed(unit === "%" ? 1 : 2)}${unit}`;
const tone = (value: number) => (value >= 0 ? "text-emerald-300" : "text-rose-300");

function useAnalysis(onMessage: Props["onMessage"]) {
  const [data, setData] = useState<ManualAnalysis | null>(null);
  const [failed, setFailed] = useState(false);
  const load = useCallback(async () => {
    try {
      setData(await api.manualAnalysis());
      setFailed(false);
    } catch (error) {
      setFailed(true);
      onMessage(said(error, "Could not load the analysis"));
    }
  }, [onMessage]);
  useEffect(() => {
    void load();
  }, [load]);
  usePolling(load, data?.running ? 15000 : 60000);
  return { data, load, waiting: failed ? <Empty>The analysis could not be loaded. It is asked for again every minute.</Empty> : <div className="skeleton h-40" aria-busy="true" /> };
}

// What the app found when it asked for a cited page. OK and unchecked links carry no label.
const LINK_PROBLEM: Record<string, { label: string; tone: string }> = {
  MISSING: { label: "Page not found", tone: "text-rose-300" },
  UNREACHABLE: { label: "Could not be reached", tone: "text-amber-300" },
  REFUSED: { label: "Site blocks checks", tone: "text-slate-500" },
};
type Links = Record<string, string> | undefined;

function Sources({ rows, links }: { rows: ManualSource[] | undefined; links: Links }) {
  if (!rows?.length) return null;
  return (
    <ul className="mt-3 flex flex-wrap gap-x-4 gap-y-1 text-xs">
      {rows.map((row) => (
        <li key={row.url} className="min-w-0">
          <a className="inline-flex max-w-full items-center gap-1 break-all underline" href={row.url} target="_blank" rel="noopener noreferrer">
            {row.title} ({row.host}) <ExternalLink className="h-3 w-3 shrink-0" />
          </a>
          {LINK_PROBLEM[links?.[row.url] ?? ""] ? <span className={`ml-1 ${LINK_PROBLEM[links?.[row.url] ?? ""].tone}`}>({LINK_PROBLEM[links?.[row.url] ?? ""].label})</span> : null}
        </li>
      ))}
    </ul>
  );
}

function Named({ rows }: { rows: { symbol: string; why: string }[] }) {
  return (
    <ul className="space-y-2 text-sm">
      {rows.map((row) => <li key={row.symbol} className="break-words"><b className="text-slate-200">{row.symbol}</b> <span className="text-slate-400">{row.why}</span></li>)}
    </ul>
  );
}

/** When each NSE source behind a plan was read, and whether it was read completely. */
function Freshness({ brief }: { brief: ManualBrief | null | undefined }) {
  const all = brief?.facts.freshness;
  if (!brief || !all) return null;
  const rows = Object.entries(all).filter(([name]) => name in SOURCE_NAME);
  if (!rows.length) return null;
  const stale = rows.some(([, read]) => read.state !== "OK");
  return (
    <p className={`break-words text-xs ${stale ? "text-amber-300" : "text-slate-400"}`} role="status" data-testid="manual-freshness">
      {stale ? "Some facts were not read completely. " : ""}Facts for {day(brief.day)}:{" "}
      {rows.map(([name, read]) => `${SOURCE_NAME[name]} ${read.state === "OK" && read.at ? `${moment(read.at)} (${read.count ?? 0})` : "not complete"}`).join(", ")}.
      {all.fundamentals?.day ? ` Company figures of ${day(all.fundamentals.day)}.` : ""}
    </p>
  );
}

// --- Today -------------------------------------------------------------------------------

export function AnalysisPanels({ isAdmin, onMessage }: Props) {
  const { data, load, waiting } = useAnalysis(onMessage);
  const [kind, setKind] = useState<ManualBrief["kind"]>("DAILY");
  const [asked, setAsked] = useState(false);
  if (!data) return waiting;
  const running = data.running || asked;
  const { last_run: last, plan, morning } = data;
  const shown = plan ?? last;
  const connection = CONNECTION[data.connection.status];

  async function run() {
    setAsked(true);
    try {
      onMessage((await api.runManualAnalysis(kind)).detail);
      await load();
    } catch (error) {
      onMessage(said(error, "Could not start the analysis"));
    } finally {
      setAsked(false);
    }
  }

  return (
    <>
      <Panel
        title="AI analysis"
        testId="manual-ai"
        note="On trading days at 6:30 PM, with a check at 8:40 AM, and a review on Saturday at 10:00 AM. It suggests; you decide."
        action={
          isAdmin ? (
            <div className="flex flex-wrap items-center gap-2">
              <select aria-label="Kind of analysis" className="field-input w-auto" value={kind} disabled={running} onChange={(event) => setKind(event.target.value as ManualBrief["kind"])}>
                {(Object.keys(KIND) as ManualBrief["kind"][]).map((id) => <option key={id} value={id}>{KIND[id]}</option>)}
              </select>
              <button className="primary-button" disabled={running} onClick={() => void run()}>
                <Sparkles className="h-4 w-4" />
                {running ? "Running…" : "Run analysis now"}
              </button>
            </div>
          ) : null
        }
      >
        <p className="flex flex-wrap items-center gap-2 text-sm text-slate-300">
          <span className={`status-pill ${connection.pill}`}>{connection.label}</span> {connection.help}
        </p>
        {[last, morning].map((brief) =>
          brief ? (
            <p key={brief.id} className="mt-2 text-sm text-slate-300">
              <b>{KIND[brief.kind]}, {day(brief.day)}:</b>{" "}
              {brief.status === "FAILED" ? <span className="text-rose-300">{brief.failure}</span> : brief.status === "QUEUED" ? "with the AI now." : `done ${brief.finished_at ? moment(brief.finished_at) : ""}.`}
            </p>
          ) : null,
        )}
        {!last ? <p className="mt-2 text-sm text-slate-400">No analysis has run yet.</p> : null}
        <div className="mt-2"><Freshness brief={shown} /></div>
      </Panel>

      {morning?.status === "DONE" && morning.result && morning.day > (plan?.day ?? "") ? (
        <Panel title={`Before the open, ${day(morning.day)}`} testId="manual-morning">
          <p className="whitespace-pre-line break-words text-sm text-slate-300">{morning.result.market.view}</p>
          <p className="mt-2 whitespace-pre-line break-words text-sm text-slate-400">{morning.result.market.global_cues}</p>
          <Sources rows={morning.result.market.sources} links={morning.result.links} />
          {morning.result.verdicts?.length ? (
            <ul className="mt-3 space-y-1 text-sm">
              {morning.result.verdicts.map((row) => (
                <li key={row.symbol} className="break-words"><span className={`status-pill ${CHECKED[row.verdict].pill}`}>{CHECKED[row.verdict].label}</span> <b className="text-slate-200">{row.symbol}</b> <span className="text-slate-400">{row.why}</span>{row.suggested_entry ? <span className="text-slate-300"> Another entry: {formatPrice(row.suggested_entry.price)} ({row.suggested_entry.level}).</span> : null}</li>
              ))}
            </ul>
          ) : null}
        </Panel>
      ) : null}

      {shown?.facts.market?.stance ? <MarketView brief={shown} /> : null}
    </>
  );
}

function MarketView({ brief }: { brief: ManualBrief }) {
  const { market, sectors, left_out: leftOut, warnings } = brief.facts;
  if (!market?.stance || !market.nifty || !market.percent_above) return null;
  const answer = brief.result;
  return (
    <>
      <Panel title={`Market, ${day(brief.day)}`} note="The measured state is worked out by rule from prices. The AI gives its own opinion beside it." testId="manual-view">
        <dl className="grid grid-cols-2 gap-3 text-sm lg:grid-cols-5">
          <Fact label="Measured"><span className={`status-pill ${STANCE[market.stance].pill}`}>{STANCE[market.stance].label}</span></Fact>
          <Fact label="AI's opinion">{answer ? <span className={`status-pill ${STANCE[answer.market.stance].pill}`}>{STANCE[answer.market.stance].label}</span> : "None"}</Fact>
          <Fact label="NIFTY">{formatPrice(market.nifty.close)} <span className={tone(market.nifty.change_1d)}>{signed(market.nifty.change_1d)}</span></Fact>
          <Fact label="India VIX">{market.vix ? <>{market.vix.level.toFixed(2)} {market.vix.change_5d !== null ? <span className="text-slate-400">({signed(market.vix.change_5d, "")} points in 5 days)</span> : null}</> : "Unavailable"}</Fact>
          <Fact label="Shares above 50-day average">{market.percent_above["50_day"]}% <span className="text-slate-400">({market.rose_today} up, {market.fell_today} down)</span></Fact>
        </dl>
        {answer ? (
          <div className="mt-4 space-y-2 text-sm">
            <p className="whitespace-pre-line break-words text-slate-300">{answer.market.view}</p>
            <p className="whitespace-pre-line break-words text-slate-400">{answer.market.global_cues}</p>
            <Sources rows={answer.market.sources} links={answer.links} />
          </div>
        ) : null}
        <p className="mt-4 text-xs text-slate-400">
          {brief.facts.looked_at} shares looked at, {brief.facts.usable} usable.
          {leftOut && Object.keys(leftOut).length ? ` Left out: ${Object.entries(leftOut).map(([why, count]) => `${count} ${why}`).join(", ")}.` : ""}
        </p>
        {warnings?.map((warning) => <p key={warning} className="mt-1 text-xs text-amber-300">{warning}</p>)}
      </Panel>
      {sectors?.length ? (
        <Panel title="Sectors" note="The middle share's change in each sector, strongest month first." testId="manual-sectors">
          <Paged rows={sectors} label="sectors">
            {(rows) => (
              <div className="table-scroll"><table className="terminal-table w-full">
                <thead><tr><th>Sector</th><th>Shares</th><th>Day</th><th>5 days</th><th>20 days</th><th>Above 50-day</th><th title="Places moved in the sector ranking over 5 days">Rank, 5 days</th></tr></thead>
                <tbody>
                  {rows.map((row) => (
                    <tr key={row.sector}><td>{row.sector}</td><td>{row.shares}</td><td className={tone(row.change_1d)}>{signed(row.change_1d)}</td><td className={tone(row.change_5d)}>{signed(row.change_5d)}</td><td className={tone(row.change_20d)}>{signed(row.change_20d)}</td><td>{row.percent_above_50_day}%</td><td className={row.rank_change_5d ? tone(row.rank_change_5d) : "text-slate-400"}>{typeof row.rank_change_5d !== "number" ? "—" : row.rank_change_5d > 0 ? `+${row.rank_change_5d}` : row.rank_change_5d < 0 ? `−${-row.rank_change_5d}` : "0"}</td></tr>
                  ))}
                </tbody>
              </table></div>
            )}
          </Paged>
        </Panel>
      ) : null}
      {answer?.weak?.length ? <Panel title="Stay away from" testId="manual-weak"><Named rows={answer.weak} /></Panel> : null}
    </>
  );
}

function Fact({ label, children }: { label: string; children: ReactNode }) {
  return <div className="rounded-md border border-slate-800 p-3"><dt className="text-xs font-semibold text-slate-400">{label}</dt><dd className="mt-1 text-slate-200">{children}</dd></div>;
}

// --- Ideas -------------------------------------------------------------------------------

export function IdeasTab({ isAdmin, onMessage }: Props) {
  const { data, load, waiting } = useAnalysis(onMessage);
  if (!data) return waiting;
  const { plan, last_run: last } = data;
  // Each analysis checked its own cited pages; an idea from an older one may have no result here.
  const links = { ...data.morning?.result?.links, ...last?.result?.links, ...plan?.result?.links };
  const refused = data.history.filter((idea) => idea.status === "REFUSED");
  const finished = data.history.filter((idea) => idea.status !== "REFUSED");
  const closed = finished.filter((idea) => idea.r !== null);
  const average = closed.reduce((sum, idea) => sum + (idea.r ?? 0), 0) / (closed.length || 1);
  return (
    <div className="space-y-5" data-testid="manual-ideas">
      <Freshness brief={plan} />
      {plan && last && last.status === "FAILED" && last.id !== plan.id ? (
        <p className="text-sm text-amber-300" data-testid="manual-old-picks">The latest analysis failed. These ideas are from {day(plan.day)} or earlier.</p>
      ) : null}
      {data.drops?.length ? (
        <Panel title="Dropped by the morning check" note="Nothing can be approved or filled in these shares until you set the DROP aside with a reason. Doing so places no order." testId="manual-drops">
          <ul className="space-y-4 text-sm">
            {data.drops.map((drop) => <DropRow key={drop.id} drop={drop} isAdmin={isAdmin} onMessage={onMessage} onResolved={load} />)}
          </ul>
        </Panel>
      ) : null}
      <Panel title="Open ideas" note="Prices come from the app's own price levels, not from the AI. Every idea is followed to its end, whether or not you take it.">
        {data.ideas.length ? (
          <div className="grid gap-4 xl:grid-cols-2">{data.ideas.map((idea) => <IdeaCard key={idea.id} idea={idea} links={links} action={isAdmin ? <><TicketButton idea={idea} onMessage={onMessage} />{idea.status === "PENDING" ? <RejectIdea idea={idea} onMessage={onMessage} onRejected={load} /> : null}</> : null} />)}</div>
        ) : <Empty>{plan ? "Nothing to buy now." : "No analysis has finished yet."}</Empty>}
        {plan?.result?.why_so_few ? <p className="mt-4 break-words text-sm text-slate-400"><b>AI on {day(plan.day)}:</b> {plan.result.why_so_few}</p> : null}
      </Panel>
      <Panel
        title="Finished ideas"
        testId="manual-finished"
        note={closed.length ? `${closed.length} closed, average ${signed(average, "R")} after charges. Scorecard says how much that is worth.` : "R is the result in multiples of the money risked, after charges."}
      >
        {finished.length ? (
          <Paged rows={finished} label="ideas">
            {(rows) => (
              <div className="table-scroll"><table className="terminal-table w-full">
                <thead><tr><th>Share</th><th>Given</th><th>End</th><th>Bought</th><th>Sold</th><th>R</th><th>Why</th></tr></thead>
                <tbody>
                  {rows.map((idea) => (
                    <tr key={idea.id}>
                      <td>{idea.symbol}</td><td>{day(idea.day)}</td><td>{ENDED[idea.status]}</td>
                      <td>{idea.detail.outcome?.entry_price ? formatPrice(idea.detail.outcome.entry_price) : "—"}</td>
                      <td>{idea.detail.outcome?.exit_price ? formatPrice(idea.detail.outcome.exit_price) : "—"}</td>
                      <td className={idea.r === null ? "" : tone(idea.r)}>{idea.r === null ? "—" : signed(idea.r, "R")}</td>
                      <td>{idea.detail.rejected ? `${idea.detail.rejected.label}${idea.detail.rejected.note ? `: ${idea.detail.rejected.note}` : ""}` : idea.detail.outcome?.reason}</td>
                    </tr>
                  ))}
                </tbody>
              </table></div>
            )}
          </Paged>
        ) : <Empty>None yet.</Empty>}
      </Panel>
      {refused.length ? (
        <Panel title="Refused by the app" note="The AI suggested these, but they broke a rule of the desk." testId="manual-refused">
          <ul className="space-y-2 text-sm">
            {refused.slice(0, 20).map((idea) => (
              <li key={idea.id} className="break-words"><b className="text-slate-200">{idea.symbol}</b> <span className="text-xs text-slate-500">{day(idea.day)}</span> <span className="text-slate-400">{idea.detail.refused.join(" ")}</span></li>
            ))}
          </ul>
        </Panel>
      ) : null}
    </div>
  );
}

function DropRow({ drop, isAdmin, onMessage, onResolved }: { drop: ManualDrop; isAdmin: boolean; onMessage: Props["onMessage"]; onResolved: () => Promise<void> }) {
  const [reason, setReason] = useState("");
  const [sending, setSending] = useState(false);
  async function resolve() {
    setSending(true);
    try {
      onMessage((await api.resolveManualDrop(drop.id, { idea_id: drop.idea_ids[0] ?? null, brief_id: drop.brief_id, reason })).detail);
      await onResolved();
    } catch (error) {
      onMessage(said(error, "Could not set the DROP aside"));
    } finally {
      setSending(false);
    }
  }
  return (
    <li data-testid={`manual-drop-${drop.symbol}`}>
      <p className="break-words"><span className="status-pill status-bad">Drop</span> <b className="text-slate-200">{drop.symbol}</b> <span className="text-slate-400">{day(drop.day)}: {drop.why}</span></p>
      {isAdmin ? (
        <div className="mt-2 flex flex-wrap items-center gap-2">
          <input aria-label={`Why set aside the DROP on ${drop.symbol}`} className="field-input min-w-0 flex-1" maxLength={1000} placeholder="Why you set it aside (at least 30 characters)" value={reason} onChange={(event) => setReason(event.target.value)} />
          <button className="secondary-button" disabled={sending || reason.trim().length < 30} onClick={() => void resolve()}>Set aside</button>
        </div>
      ) : null}
    </li>
  );
}

/** Turning an idea down keeps it in the record; its prices are still followed. */
function RejectIdea({ idea, onMessage, onRejected }: { idea: ManualIdea; onMessage: Props["onMessage"]; onRejected: () => Promise<void> }) {
  const [open, setOpen] = useState(false);
  const [reason, setReason] = useState<ManualRejectReason>("RISK");
  const [note, setNote] = useState("");
  const [sending, setSending] = useState(false);
  async function send() {
    setSending(true);
    try {
      onMessage((await api.rejectManualIdea(idea.id, { reason, note })).detail);
      await onRejected();
    } catch (error) {
      onMessage(said(error, "Could not reject the idea"));
    } finally {
      setSending(false);
    }
  }
  if (!open) return <button className="secondary-button mt-2" onClick={() => setOpen(true)}>Reject</button>;
  return (
    <div className="mt-2 flex flex-wrap items-center gap-2">
      <select aria-label={`Why reject ${idea.symbol}`} className="field-input" value={reason} onChange={(event) => setReason(event.target.value as ManualRejectReason)}>
        {REJECT_REASONS.map(([id, label]) => <option key={id} value={id}>{label}</option>)}
      </select>
      <input aria-label={`Note on rejecting ${idea.symbol}`} className="field-input min-w-0 flex-1" maxLength={500} placeholder={reason === "OTHER" ? "Say why (at least 10 characters)" : "Note (optional)"} value={note} onChange={(event) => setNote(event.target.value)} />
      <button className="secondary-button" disabled={sending || (reason === "OTHER" && note.trim().length < 10)} onClick={() => void send()}>Confirm reject</button>
      <button className="secondary-button" disabled={sending} onClick={() => setOpen(false)}>Keep it</button>
    </div>
  );
}

/** Where the last close sits between what is lost and what is aimed for. */
function Ladder({ stop, close, entry, target }: { stop: number; close: number; entry: number; target: number }) {
  const low = Math.min(stop, close);
  const span = Math.max(target, close) - low;
  if (span <= 0) return null;
  const at = (price: number) => `${((price - low) / span) * 100}%`;
  return (
    <div className="mt-3" role="img" aria-label={`Stop ${formatPrice(stop)}, last close ${formatPrice(close)}, entry ${formatPrice(entry)}, target ${formatPrice(target)}`} data-testid="manual-ladder">
      <div className="relative h-2 rounded-full bg-slate-800">
        <div className="absolute h-full rounded-l-full bg-rose-400/50" style={{ left: at(stop), width: `calc(${at(entry)} - ${at(stop)})` }} />
        <div className="absolute h-full rounded-r-full bg-emerald-400/50" style={{ left: at(entry), width: `calc(${at(target)} - ${at(entry)})` }} />
        <span className="absolute -top-1 h-4 w-0.5 bg-slate-200" style={{ left: at(entry) }} />
        <span className="absolute -top-0.5 h-3 w-3 -translate-x-1/2 rounded-full border-2 border-slate-900 bg-sky-300" style={{ left: at(close) }} />
      </div>
      <p className="mt-1 flex justify-between text-xs text-slate-400"><span>Stop</span><span>Dot: last close. Line: entry.</span><span>Target</span></p>
    </div>
  );
}

function Badges({ idea }: { idea: ManualIdea }) {
  const { detail } = idea;
  const badges = [
    detail.setup_type ? detail.setup_type.replaceAll("_", " ").toLowerCase() : null,
    detail.weekly_trend ? `Weekly ${detail.weekly_trend.toLowerCase()}` : null,
    detail.rs_52w_high ? "RS 52W high" : null,
    typeof detail.rs_3m === "number" ? `3 months vs NIFTY ${signed(detail.rs_3m)}` : null,
    detail.results_on ? `Results ${day(detail.results_on)}` : "No results date known",
    `Prices of ${day(idea.day)}`,
  ].filter(Boolean);
  return <p className="mt-2 flex flex-wrap gap-1">{badges.map((badge) => <span key={badge} className="status-pill status-muted">{badge}</span>)}</p>;
}

function IdeaCard({ idea, links, action }: { idea: ManualIdea; links: Links; action: ReactNode }) {
  const { detail } = idea;
  const amount = (idea.entry ?? 0) * detail.quantity;
  const risk = ((idea.entry ?? 0) - (idea.stop ?? 0)) * detail.quantity;
  const morning = detail.morning;
  const figures = FIGURES.filter(([id]) => detail.fundamentals?.[id] !== undefined).map(([id, label, unit]) => `${label} ${detail.fundamentals?.[id]}${unit}`);
  return (
    <article className="rounded-md border border-slate-800 p-4 text-sm" data-testid={`manual-idea-${idea.symbol}`}>
      <header className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="min-w-0 break-words font-semibold text-white">{idea.symbol} <span className="text-xs font-normal text-slate-400">{detail.name && detail.name !== idea.symbol ? `${detail.name}, ` : ""}{idea.sector}</span></h3>
        <span className={`status-pill ${idea.status === "ACTIVE" ? "status-good" : "status-muted"}`}>{idea.status === "ACTIVE" ? "Entry reached" : "Waiting for entry"}</span>
      </header>
      <Badges idea={idea} />
      <p className="mt-3 text-slate-200">
        {idea.entry_type ? ENTRY[idea.entry_type] : null} <b>{formatPrice(idea.entry ?? 0)}</b>
        <span className="text-slate-400">, until {day(idea.valid_until)}. Last close when given: {formatPrice(detail.close)}.</span>
      </p>
      <dl className="mt-3 grid grid-cols-2 gap-3 sm:grid-cols-4">
        <Fact label="Stop loss"><span className="text-rose-300">{formatPrice(idea.stop ?? 0)}</span></Fact>
        <Fact label="Target"><span className="text-emerald-300">{formatPrice(idea.target ?? 0)}</span></Fact>
        <Fact label="Size">{detail.quantity} shares<br /><span className="text-xs text-slate-400">{rupees(amount)}, {((amount / detail.capital) * 100).toFixed(1)}% of capital</span></Fact>
        <Fact label="Risk">{rupees(risk)}<br /><span className="text-xs text-slate-400">target pays {detail.reward?.toFixed(1)}×</span></Fact>
      </dl>
      {idea.entry !== null && idea.stop !== null && idea.target !== null ? <Ladder stop={idea.stop} close={detail.close} entry={idea.entry} target={idea.target} /> : null}
      {morning ? <p className="mt-3 break-words"><span className={`status-pill ${VERDICT[morning.verdict].pill}`}>{VERDICT[morning.verdict].label}</span> <span className="text-slate-300">{day(morning.day)}: {morning.why}{morning.suggested_entry ? ` Another entry: ${formatPrice(morning.suggested_entry.price)} (${morning.suggested_entry.level}).` : ""}</span></p> : null}
      <dl className="mt-3 space-y-2 break-words text-slate-300">
        <div><dt className="inline font-semibold">Why: </dt><dd className="inline">{detail.why}</dd></div>
        <div><dt className="inline font-semibold">Before buying: </dt><dd className="inline">{detail.wait_for}</dd></div>
        <div><dt className="inline font-semibold">What could go wrong: </dt><dd className="inline">{detail.risks}</dd></div>
      </dl>
      {figures.length ? <p className="mt-3 text-xs text-slate-400">Company, from your file: {figures.join(", ")}.</p> : null}
      <p className="mt-3 text-xs text-slate-400">AI&apos;s confidence: {detail.confidence?.toLowerCase()}. Hold up to {detail.holding_days} trading days. Given {day(idea.day)}.</p>
      {detail.notes.map((note) => <p key={note} className="mt-1 text-xs text-amber-300">{note}</p>)}
      {detail.news?.length ? (
        <ul className="mt-3 space-y-1 text-xs text-slate-400">
          {detail.news.map((row) => <li key={row.id} className="break-words">{day(row.day)}: {row.headline} {row.url ? <a className="underline" href={row.url} target="_blank" rel="noopener noreferrer">Filing</a> : null}</li>)}
        </ul>
      ) : null}
      <Sources rows={detail.sources} links={links} />
      {action ? <div className="mt-4">{action}</div> : null}
    </article>
  );
}

// --- Watchlist ---------------------------------------------------------------------------

export function WatchlistTab({ isAdmin, onMessage }: Props) {
  const { data, waiting } = useAnalysis(onMessage);
  if (!data) return waiting;
  const removed = data.plan?.result?.removed ?? [];
  return (
    <div className="space-y-5" data-testid="manual-watchlist">
      <Panel title="Waiting" note={data.plan ? `Close to a buy but not ready, as of ${day(data.plan.day)}. A share that becomes ready moves to Ideas.` : undefined} testId="manual-watch">
        {data.watch.length ? (
          <div className="table-scroll"><table className="terminal-table w-full">
            <thead><tr><th>Share</th><th>Sector</th><th>Waiting for</th><th>Why</th><th>Entry</th><th>Stop</th><th>Target</th>{isAdmin ? <th>Action</th> : null}</tr></thead>
            <tbody>
              {data.watch.map((row) => {
                const usable = !row.detail.refused.length;
                return (
                  <tr key={row.id}>
                    <td>{row.symbol}</td><td>{row.sector}</td><td>{row.detail.wait_for}</td><td>{row.detail.why}</td>
                    {[row.entry, row.stop, row.target].map((price, index) => <td key={index}>{usable && price !== null ? formatPrice(price) : "—"}</td>)}
                    {isAdmin ? <td>{usable ? <TicketButton idea={row} onMessage={onMessage} /> : "—"}</td> : null}
                  </tr>
                );
              })}
            </tbody>
          </table></div>
        ) : <Empty>{data.plan ? "Nothing is being watched." : "No analysis has finished yet."}</Empty>}
      </Panel>
      {removed.length ? <Panel title="Taken off the list" testId="manual-removed"><Named rows={removed} /></Panel> : null}
    </div>
  );
}
