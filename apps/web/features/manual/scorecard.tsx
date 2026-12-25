"use client";

import { useCallback, useEffect, useState } from "react";

import { api, type ManualScore, type ManualScorecard, type ManualScoreVersion } from "../../components/api";
import { usePolling } from "../../lib/use-polling";
import { day, Empty, Panel, type Props, rupees, said } from "./shared";

/** How the AI's ideas and the paper trades have done, beside what they must beat. */

const MODEL: Record<string, string> = { "claude-sonnet-5-6": "Claude Sonnet 5.6", "claude-opus-5-6": "Claude Opus 5.6", "claude-haiku-5-5": "Claude Haiku 5.5" };
const LEVEL = { HIGH: "High", MEDIUM: "Medium", LOW: "Low" };
const GROUPS: [keyof ManualScorecard["groups"], string, string][] = [
  ["ai", "All the AI's ideas", "Followed by rule, taken or not"],
  ["taken", "Ideas you took", "The idea's own result"],
  ["left", "Ideas you left", "If these do better, your choosing costs money"],
  ["rejected", "Ideas you rejected", "What the prices did with them"],
  ["your_ai_trades", "Your trades on the AI's plan", "Bought with the plan's own numbers"],
  ["your_edited_ai_trades", "Your trades, edited from the plan", "You changed entry, stop, target or size"],
  ["your_own_trades", "Your own trades", "Shares you chose yourself"],
  ["swing_desk", "Swing desk", "The app's rule-based paper trades from the same days"],
];

const tone = (value: number | null) => (value === null ? "" : value >= 0 ? "text-emerald-300" : "text-rose-300");
const signed = (value: number | null, unit = "R") => (value === null ? "—" : `${value > 0 ? "+" : value < 0 ? "−" : ""}${Math.abs(value).toFixed(2)}${unit}`);
const won = (row: ManualScore) => (row.count ? `${Math.round((row.won / row.count) * 100)}%` : "—");

export function ScorecardTab({ onMessage }: Props) {
  const [data, setData] = useState<ManualScorecard | null>(null);
  const [failed, setFailed] = useState(false);
  const load = useCallback(async () => {
    try {
      setData(await api.manualScorecard());
      setFailed(false);
    } catch (error) {
      setFailed(true);
      onMessage(said(error, "Could not load the scorecard"));
    }
  }, [onMessage]);
  useEffect(() => {
    void load();
  }, [load]);
  usePolling(load, 300000);
  if (!data) return failed ? <Empty>The scorecard could not be loaded. It is asked for again every five minutes.</Empty> : <div className="skeleton h-40" aria-busy="true" />;
  const [current, ...earlier] = data.versions;
  return (
    <div className="space-y-5" data-testid="manual-scorecard">
      {current ? <Current version={current} /> : (
        <Panel title="The AI now"><Empty>No idea has been given yet.</Empty></Panel>
      )}
      <Panel title="Everyone, side by side" note={`R is the result over the money risked, after charges: +2R earned twice what the stop loss would have cost.${data.since ? ` Since ${day(data.since)}.` : ""}`} testId="manual-score-groups">
        <div className="table-scroll"><table className="terminal-table w-full">
          <thead><tr><th>Who</th><th>Finished</th><th>Won</th><th>Average</th><th>Total</th><th>Best</th><th>Worst</th><th>Paper money</th></tr></thead>
          <tbody>
            {GROUPS.map(([id, label, help]) => {
              const row = data.groups[id];
              return (
                <tr key={id}>
                  <td>{label}<br /><span className="text-xs text-slate-400">{help}</span></td>
                  <td>{row.count}</td><td>{won(row)}</td><td className={tone(row.average)}>{signed(row.average)}</td><td className={row.count ? tone(row.total) : ""}>{row.count ? signed(row.total) : "—"}</td><td>{signed(row.best)}</td><td>{signed(row.worst)}</td>
                  <td className={row.rupees ? tone(row.rupees) : ""}>{row.rupees === undefined || !row.count ? "—" : `${row.rupees < 0 ? "−" : ""}${rupees(Math.abs(row.rupees))}`}</td>
                </tr>
              );
            })}
          </tbody>
        </table></div>
        {data.refused || data.not_counted ? (
          <p className="mt-3 text-xs text-slate-400">
            {data.refused ? `${data.refused} ideas were refused by the desk's rules and are not counted. ` : ""}
            {data.not_counted ? `${data.not_counted} made from an earlier day's prices are not counted.` : ""}
          </p>
        ) : null}
      </Panel>
      {earlier.length ? (
        <Panel title="Earlier versions of the AI" note="Another model or other instructions count as another AI, so their results are never mixed." testId="manual-score-versions">
          <div className="table-scroll"><table className="terminal-table w-full">
            <thead><tr><th>Model</th><th>Instructions</th><th>From</th><th>To</th><th>Ideas</th><th>Finished</th><th>Won</th><th>Average</th></tr></thead>
            <tbody>
              {earlier.map((row) => (
                <tr key={`${row.model}${row.prompt}`}><td>{MODEL[row.model] ?? row.model}</td><td>{row.prompt}</td><td>{day(row.first)}</td><td>{day(row.last)}</td><td>{row.ideas}</td><td>{row.results.count}</td><td>{won(row.results)}</td><td className={tone(row.results.average)}>{signed(row.results.average)}</td></tr>
              ))}
            </tbody>
          </table></div>
        </Panel>
      ) : null}
    </div>
  );
}

/** What the figures allow one to say. Never more than that. */
function verdict({ progress, results, against }: ManualScoreVersion): { text: string; pill: string; label: string } {
  if (!progress.ready || !results.range) return { label: "Too early", pill: "status-muted", text: "Too few results to tell skill from luck. Do not use real money because of these figures." };
  const { ideas, yardstick } = against.others;
  if (results.range[0] <= 0) return { label: "Not proven", pill: "status-bad", text: "The results so far could be luck: the likely range includes zero." };
  if (ideas !== null && yardstick !== null && ideas <= yardstick) return { label: "Not proven", pill: "status-bad", text: "It made money, but the other shares on its list did as well with the same plan." };
  return { label: "Promising", pill: "status-good", text: "Better than luck and than the other shares on its list, on paper. Real fills are usually a little worse." };
}

function Bar({ label, value, enough }: { label: string; value: number; enough: number }) {
  return (
    <div>
      <p className="flex justify-between gap-2 text-xs text-slate-400"><span>{label}</span><span>{value} of {enough}</span></p>
      <div role="progressbar" aria-label={label} aria-valuemin={0} aria-valuemax={enough} aria-valuenow={Math.min(value, enough)} className="mt-1 h-2 overflow-hidden rounded-full" style={{ background: "color-mix(in srgb, var(--primary) 15%, transparent)" }}>
        <div className="h-full rounded-full" style={{ width: `${Math.min(100, (value / enough) * 100)}%`, background: "var(--primary)" }} />
      </div>
    </div>
  );
}

function Current({ version }: { version: ManualScoreVersion }) {
  const { results, ends, progress, against } = version;
  const said = verdict(version);
  return (
    <Panel title="The AI now" note={`${MODEL[version.model] ?? version.model}, instructions ${version.prompt}, since ${day(version.first)}. Changing either starts a new count.`} testId="manual-score-now">
      <p className="text-sm text-slate-300"><span className={`status-pill ${said.pill}`}>{said.label}</span> {said.text}</p>
      <div className="mt-4 grid gap-4 sm:grid-cols-2">
        <Bar label="Ideas bought and finished" value={progress.trades} enough={progress.enough_trades} />
        <Bar label="Days" value={progress.days} enough={progress.enough_days} />
      </div>
      <dl className="mt-4 grid grid-cols-2 gap-3 text-sm lg:grid-cols-4">
        <Tile label="Average result"><span className={tone(results.average)}>{signed(results.average)}</span>{results.range ? <><br /><span className="text-xs text-slate-400">likely {signed(results.range[0])} to {signed(results.range[1])}</span></> : null}</Tile>
        <Tile label="Won">{results.won} of {results.count}</Tile>
        <Tile label="How they ended">{ends.TARGET ?? 0} target, {ends.STOP ?? 0} stop, {ends.TIME ?? 0} time up</Tile>
        <Tile label="Not finished">{(ends.PENDING ?? 0) + (ends.ACTIVE ?? 0)} open, {ends.EXPIRED ?? 0} never bought</Tile>
      </dl>
      <div className="mt-4 table-scroll"><table className="terminal-table w-full" data-testid="manual-score-against">
        <thead><tr><th>Measured against</th><th>Ideas compared</th><th>The AI&apos;s ideas</th><th>The yardstick</th></tr></thead>
        <tbody>
          <tr><td>The other shares on its list, same plan<br /><span className="text-xs text-slate-400">What choosing among them without the AI would have given</span></td><td>{against.others.count}</td><td className={tone(against.others.ideas)}>{signed(against.others.ideas)}</td><td className={tone(against.others.yardstick)}>{signed(against.others.yardstick)}</td></tr>
          <tr><td>NIFTY over the same days<br /><span className="text-xs text-slate-400">Change on the money put in; the ideas after charges</span></td><td>{against.nifty.count}</td><td className={tone(against.nifty.ideas)}>{signed(against.nifty.ideas, "%")}</td><td className={tone(against.nifty.yardstick)}>{signed(against.nifty.yardstick, "%")}</td></tr>
        </tbody>
      </table></div>
      {results.count ? (
        <p className="mt-3 text-xs text-slate-400">
          By the AI&apos;s own confidence: {version.confidence.filter((row) => row.count).map((row) => `${LEVEL[row.level]} ${signed(row.average)} (${row.count})`).join(", ") || "not given"}.
        </p>
      ) : null}
    </Panel>
  );
}

function Tile({ label, children }: { label: string; children: React.ReactNode }) {
  return <div className="rounded-md border border-slate-800 p-3"><dt className="text-xs font-semibold text-slate-400">{label}</dt><dd className="mt-1 text-slate-200">{children}</dd></div>;
}
