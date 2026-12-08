"use client";

import { Ban, CheckCircle2, Database, FlaskConical, Lock, Play, RefreshCw, ShieldAlert, XCircle } from "lucide-react";
import { useCallback, useEffect, useMemo, useState } from "react";

import {
  api,
  type ForwardDesk,
  type StudyRun,
  type NewDataset,
  type NewExperiment,
  type PaperStrategy,
  type ResearchDataset,
  type ResearchExperiment,
  type ResearchHypothesis,
  type ResearchJob,
  type ResearchStat,
  type ResearchStudy,
  type ResearchWorkerStatus,
} from "../../components/api";
import { formatIstTimestamp, statusTone, titleCase } from "../../lib/formatting";
import { BacktestingWorkspace } from "../backtesting/backtesting-workspace";

/**
 * The Research Lab: datasets, pre-registered experiments, and the jobs that run them.
 *
 * Read-mostly by design. Nothing on this screen can change a strategy or a
 * trading setting: a result here is a recommendation, and acting on it is a
 * separate, deliberate change in Strategies > Builder. The holdout can be
 * scored once, and the screen asks for that in place rather than in a dialog.
 */
type Props = { tab: string; isAdmin: boolean; onMessage: (message: string) => void };

function useLoad<T>(load: () => Promise<T>, onMessage: (message: string) => void) {
  const [data, setData] = useState<T | null>(null);
  const [loading, setLoading] = useState(true);
  const refresh = useCallback(() => {
    setLoading(true);
    void load()
      .then(setData)
      .catch((error: unknown) => onMessage(error instanceof Error ? error.message : "Could not load research data"))
      .finally(() => setLoading(false));
  }, [load, onMessage]);
  useEffect(refresh, [refresh]);
  return { data, loading, refresh };
}

type Costs = { x1: number | null; x1_5: number | null; x2: number | null };
type Deflated = { sharpe: number | null; threshold: number | null; dsr: number | null; trials: number };
type Fold = { train: [string, string]; test: [string, string]; chosen_index: number | null; out_of_sample: { trades: number; average_realized_r: number } };
type SelectionSummary = {
  selection_sessions?: number;
  variants_tested?: number;
  dataset?: { name: string };
  walk_forward?: { stitched?: ResearchStat; deflated_sharpe?: Deflated; cost_sensitivity?: Costs; regimes?: Record<string, ResearchStat>; folds?: Fold[] };
};
type HoldoutSummary = {
  verdict?: string;
  verdict_rule?: string;
  holdout?: [string, string];
  holdout_sessions?: number;
  summary?: ResearchStat;
  regimes?: Record<string, ResearchStat>;
  cost_sensitivity?: Costs;
};

const r = (value: number | null | undefined, digits = 3) => (value === null || value === undefined ? "—" : value.toFixed(digits));
const pct = (part: number, whole: number) => (whole ? `${((part / whole) * 100).toFixed(1)}%` : "—");

/**
 * Four tabs (Stage 3D): Studies (the lab overview, then every study), Forward
 * tests, Experiments (pre-registered experiments, with the backtesting lab as a
 * section), and Data & jobs (datasets, then the job queue). The old tab ids
 * still work: the shell maps them, and this component accepts them too.
 */
export function ResearchLab({ tab, isAdmin, onMessage }: Props) {
  if (tab === "forward") return <ForwardTests isAdmin={isAdmin} onMessage={onMessage} />;
  if (tab === "data" || tab === "datasets" || tab === "jobs") {
    return (
      <div className="space-y-8">
        <Datasets isAdmin={isAdmin} onMessage={onMessage} />
        <Jobs isAdmin={isAdmin} onMessage={onMessage} />
      </div>
    );
  }
  if (tab === "experiments" || tab === "backtesting") {
    return <ExperimentsTab initial={tab === "backtesting" ? "backtests" : "experiments"} isAdmin={isAdmin} onMessage={onMessage} />;
  }
  return (
    <div className="space-y-8">
      <Overview onMessage={onMessage} />
      <Studies isAdmin={isAdmin} onMessage={onMessage} />
    </div>
  );
}

function ExperimentsTab({ initial, isAdmin, onMessage }: { initial: "experiments" | "backtests"; isAdmin: boolean; onMessage: (m: string) => void }) {
  const [section, setSection] = useState<"experiments" | "backtests">(initial);
  return (
    <div>
      <div className="mt-4 flex flex-wrap gap-2" data-testid="research-sections">
        {(
          [
            ["experiments", "Pre-registered experiments"],
            ["backtests", "Backtests"],
          ] as const
        ).map(([id, label]) => (
          <button
            key={id}
            aria-pressed={section === id}
            onClick={() => setSection(id)}
            className={`secondary-button px-3 py-1.5 text-xs ${section === id ? "border-sky-400/60 text-sky-200" : ""}`}
          >
            {label}
          </button>
        ))}
      </div>
      {section === "backtests" ? <BacktestingWorkspace isAdmin={isAdmin} onMessage={onMessage} /> : <Experiments isAdmin={isAdmin} onMessage={onMessage} />}
    </div>
  );
}

function Header({ eyebrow, title, copy, onRefresh, loading }: { eyebrow: string; title: string; copy: string; onRefresh: () => void; loading: boolean }) {
  return (
    <div className="page-toolbar">
      <div>
        <p className="eyebrow">{eyebrow}</p>
        <h2 className="page-title">{title}</h2>
        <p className="page-copy">{copy}</p>
      </div>
      <button className="secondary-button" onClick={onRefresh} disabled={loading}>
        <RefreshCw className={`h-4 w-4 ${loading ? "animate-spin" : ""}`} />
        Refresh
      </button>
    </div>
  );
}

// --- studies ---------------------------------------------------------------------------

const VERDICT_STYLE: Record<ResearchStudy["verdict"], string> = {
  PASS: "status-good",
  CONSISTENT: "status-watch",
  PROMISING: "status-watch",
  FAIL: "status-bad",
  INCONCLUSIVE: "",
  FINDING: "",
  OPEN: "",
};
const VERDICT_WORDS: Record<ResearchStudy["verdict"], string> = {
  PASS: "Passed",
  CONSISTENT: "Consistent, paper only",
  PROMISING: "Promising, holdout not run",
  FAIL: "Failed",
  INCONCLUSIVE: "Inconclusive",
  FINDING: "Measurement",
  OPEN: "Open",
};
const HOLDOUT_WORDS: Record<ResearchStudy["holdout"], string> = {
  none: "No holdout in the design",
  sealed: "Holdout sealed (usable once)",
  spent: "Holdout spent",
};
const DESK_WORDS: Record<ResearchStudy["desk"], string> = { intraday: "Intraday", swing: "Swing", portfolio: "Portfolio", fo: "F&O" };

/**
 * Every research question asked so far, script or Lab experiment, newest first.
 *
 * The point is the question before a new idea: has this already been tested,
 * what did it find, and is its holdout still unopened? Read-only.
 */
function Studies({ isAdmin, onMessage }: { isAdmin: boolean; onMessage: (message: string) => void }) {
  const load = useCallback(() => api.researchStudies(), []);
  const { data, loading, refresh } = useLoad(load, onMessage);
  const [query, setQuery] = useState("");
  const [verdict, setVerdict] = useState<string>("all");
  const [desk, setDesk] = useState<string>("all");
  const [open, setOpen] = useState<string | null>(null);
  const studies = useMemo(() => data ?? [], [data]);
  const shown = useMemo(() => {
    const words = query.trim().toLowerCase();
    return studies.filter(
      (study) =>
        (verdict === "all" || study.verdict === verdict) &&
        (desk === "all" || study.desk === desk) &&
        (!words || `${study.title} ${study.question} ${study.result} ${study.lesson}`.toLowerCase().includes(words)),
    );
  }, [studies, query, verdict, desk]);
  const count = (v: ResearchStudy["verdict"]) => studies.filter((study) => study.verdict === v).length;
  return (
    <section>
      <Header eyebrow="Has this been tested already?" title="Studies" copy="Every research question so far — scripts run on the research VM and the Lab's own experiments — with what it found and whether its holdout is spent. Check here before testing a new idea." onRefresh={refresh} loading={loading} />
      <StudyRuns isAdmin={isAdmin} onMessage={onMessage} />
      <div className="mt-6 grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
        <Stat label="Studies" value={String(studies.length)} detail={`${studies.filter((s) => s.source === "app").length} from Lab experiments`} />
        <Stat label="Passed" value={String(count("PASS"))} detail="Passed the pre-registered rule, holdout included" />
        <Stat label="Consistent, paper only" value={String(count("CONSISTENT") + count("PROMISING"))} detail="Not contradicted out of sample, but not proven" />
        <Stat label="Failed" value={String(count("FAIL"))} detail="Do not re-test these on the same data" />
      </div>
      <div className="mt-6 flex flex-wrap items-end gap-3">
        <label className="field-label">
          Search
          <input className="field-input mt-1" value={query} onChange={(event) => setQuery(event.target.value)} placeholder="ORB, gap, momentum…" data-testid="studies-search" />
        </label>
        <label className="field-label">
          Verdict
          <select className="field-input mt-1" value={verdict} onChange={(event) => setVerdict(event.target.value)}>
            <option value="all">All</option>
            {Object.entries(VERDICT_WORDS).map(([key, label]) => (
              <option key={key} value={key}>{label}</option>
            ))}
          </select>
        </label>
        <label className="field-label">
          Desk
          <select className="field-input mt-1" value={desk} onChange={(event) => setDesk(event.target.value)}>
            <option value="all">All</option>
            {Object.entries(DESK_WORDS).map(([key, label]) => (
              <option key={key} value={key}>{label}</option>
            ))}
          </select>
        </label>
        <span className="pb-2 text-xs text-slate-500">{shown.length} of {studies.length}</span>
      </div>
      <div className="mt-4 space-y-3" data-testid="studies-list">
        {!loading && shown.length === 0 && <p className="text-sm text-slate-400">No study matches.</p>}
        {shown.map((study) => (
          <article key={study.id} className="panel p-4" data-testid={`study-${study.id}`}>
            <button className="flex w-full flex-wrap items-center gap-3 text-left" onClick={() => setOpen(open === study.id ? null : study.id)} aria-expanded={open === study.id}>
              <span className={`status-pill ${VERDICT_STYLE[study.verdict]}`}>{VERDICT_WORDS[study.verdict]}</span>
              <span className="flex-1 font-semibold text-white">{study.title}</span>
              <span className="text-xs text-slate-400">{DESK_WORDS[study.desk]} · {study.decided_on} · {study.source === "app" ? "Lab experiment" : "Script"}</span>
            </button>
            <p className="mt-2 text-sm text-slate-300">{study.result}</p>
            {open === study.id && (
              <dl className="mt-3 grid gap-2 text-sm text-slate-300 sm:grid-cols-[10rem_1fr]">
                <dt className="text-slate-500">Question</dt><dd>{study.question}</dd>
                <dt className="text-slate-500">Data</dt><dd>{study.data}</dd>
                <dt className="text-slate-500">Holdout</dt><dd>{HOLDOUT_WORDS[study.holdout]}</dd>
                {study.lesson && (<><dt className="text-slate-500">Lesson</dt><dd>{study.lesson}</dd></>)}
                {study.docs.length > 0 && (
                  <>
                    <dt className="text-slate-500">Documents</dt>
                    <dd className="space-y-1">{study.docs.map((doc) => <div key={doc.path}>{doc.label}: <code className="text-xs">{doc.path}</code></div>)}</dd>
                  </>
                )}
              </dl>
            )}
          </article>
        ))}
      </div>
    </section>
  );
}

// --- overview --------------------------------------------------------------------------

function Overview({ onMessage }: { onMessage: (message: string) => void }) {
  const load = useCallback(
    () => Promise.all([api.researchWorker(), api.researchDatasets(), api.researchExperiments()]),
    [],
  );
  const { data, loading, refresh } = useLoad(load, onMessage);
  const [worker, datasets, experiments] = data ?? [null, [], []];
  const scored = (experiments as ResearchExperiment[]).filter((item) => item.verdict);
  return (
    <section>
      <Header eyebrow="Evidence before money" title="Research Lab" copy="Historical datasets, pre-registered experiments and the jobs that run them. Research runs in its own worker, outside market hours, and cannot trade." onRefresh={refresh} loading={loading} />
      <div className="mt-6 grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
        <WorkerCard worker={worker as ResearchWorkerStatus | null} />
        <Stat label="Datasets" value={String((datasets as ResearchDataset[]).length)} detail={`${(datasets as ResearchDataset[]).filter((item) => item.status === "COMPLETE").length} finalised`} />
        <Stat label="Experiments" value={String((experiments as ResearchExperiment[]).length)} detail={`${scored.length} with a holdout verdict`} />
        <Stat label="Passed holdout" value={String(scored.filter((item) => item.verdict === "PASSED").length)} detail="A pass is evidence for paper trading, not permission to trade" />
      </div>
      <article className="panel mt-6 p-5 text-sm leading-6 text-slate-300">
        <p className="font-semibold text-white">How an experiment decides</p>
        <ol className="mt-2 list-decimal space-y-1 pl-5">
          <li>A hypothesis is written down, then an experiment: dataset, strategy, parameter grid, a selection period, a sealed holdout after it, and the mean R that would count as success.</li>
          <li>Registering freezes all of that. The selection job searches the grid on the selection period only, with walk-forward folds, and never reads the holdout.</li>
          <li>The chosen parameters are scored on the holdout once. PASSED needs the registered mean R and a 95% interval above zero.</li>
          <li>Nothing here changes a strategy. Acting on a result is a separate decision in Strategies › Builder.</li>
        </ol>
      </article>
    </section>
  );
}

function codeLine(worker: ResearchWorkerStatus): { text: string; tone: string } {
  const short = (commit: string | null | undefined) => (commit && commit !== "unknown" ? commit.slice(0, 7) : "unknown");
  if (worker.same_code === true) return { text: `Same code as the NAS (${short(worker.api_commit)}).`, tone: "text-emerald-300" };
  if (worker.same_code === false) return { text: `Different code: worker ${short(worker.worker_commit)}, NAS ${short(worker.api_commit)}. Fine when only the API or web changed; rebuild the worker when research code changed.`, tone: "text-amber-300" };
  return { text: `Worker version not reported yet; NAS ${short(worker.api_commit)}.`, tone: "text-slate-500" };
}

function WorkerCard({ worker }: { worker: ResearchWorkerStatus | null }) {
  const code = worker ? codeLine(worker) : null;
  return (
    <article className="panel p-5">
      <div className="flex items-center justify-between gap-3">
        <span className="text-sm font-semibold text-white">Research worker</span>
        <span className={`status-pill ${statusTone(worker?.status ?? "unknown")}`}>{titleCase(worker?.status ?? "unknown")}</span>
      </div>
      <p className="mt-3 text-sm text-slate-400">{worker ? `${worker.window_detail} Queued ${worker.queued}, running ${worker.running}.` : "Status unavailable."}</p>
      {code && <p className={`mt-2 text-xs ${code.tone}`} data-testid="worker-code">{code.text}</p>}
    </article>
  );
}

function Stat({ label, value, detail }: { label: string; value: string; detail: string }) {
  return (
    <article className="panel p-5">
      <p className="text-sm text-slate-400">{label}</p>
      <p className="mt-1 text-2xl font-semibold text-white tabular-nums">{value}</p>
      <p className="mt-2 text-xs text-slate-500">{detail}</p>
    </article>
  );
}

// --- datasets --------------------------------------------------------------------------

function yesterdayIst(): string {
  const now = new Date(Date.now() + 5.5 * 3600 * 1000 - 24 * 3600 * 1000);
  return now.toISOString().slice(0, 10);
}

function BuildState({ row }: { row: ResearchDataset }) {
  const build = row.build;
  if (!build || row.status === "COMPLETE") return null;
  const progress = build.files_expected ? ` · ${build.files.toLocaleString("en-IN")} of ${build.files_expected.toLocaleString("en-IN")} files` : ` · ${build.files} files`;
  const why = build.failure_detail ?? build.stopped_early;
  return (
    <span data-testid={`dataset-build-${row.name}`}>
      Build {titleCase(build.status.toLowerCase())}{progress}{why ? ` · ${why}` : ""}
    </span>
  );
}

function NewDatasetForm({ onQueued, onMessage }: { onQueued: () => void; onMessage: (message: string) => void }) {
  const [draft, setDraft] = useState<NewDataset>({ name: "", universe: "nifty200", timeframe: "5minute", start: "2022-01-01", end: yesterdayIst() });
  const [busy, setBusy] = useState(false);
  const set = (key: keyof NewDataset) => (event: { target: { value: string } }) => setDraft((current) => ({ ...current, [key]: event.target.value }));
  const submit = async () => {
    setBusy(true);
    try {
      await api.buildDataset({ ...draft, name: draft.name.trim() });
      onMessage(`${draft.name} queued. The research VM builds it after 3:40 PM; a long build pauses at 9:00 AM and needs Resume the next evening.`);
      setDraft((current) => ({ ...current, name: "" }));
      onQueued();
    } catch (error) {
      onMessage(error instanceof Error ? error.message : "Could not queue the build.");
    } finally {
      setBusy(false);
    }
  };
  return (
    <article className="panel mt-6 p-5" data-testid="new-dataset">
      <p className="eyebrow">Build a dataset</p>
      <p className="mt-1 text-sm text-slate-400">Fetched by the research VM from the public Upstox history (no login), never from the live tables. A finished dataset never changes; a new range needs a new name.</p>
      <div className="mt-4 grid gap-3 md:grid-cols-5">
        <label className="field-label">Name<input className="field-input mt-1" value={draft.name} onChange={set("name")} placeholder="nifty200-5m-2022" data-testid="dataset-name" /></label>
        <label className="field-label">Shares<select className="field-input mt-1" value={draft.universe} onChange={set("universe")}><option value="nifty200">NIFTY 200</option><option value="watchlist">Saved watchlist</option><option value="liquid_nse">Liquid NSE 2023-26 (1,182 shares)</option></select></label>
        <label className="field-label">Bars<select className="field-input mt-1" value={draft.timeframe} onChange={set("timeframe")}><option value="1minute">1 minute</option><option value="5minute">5 minute</option><option value="day">Daily</option></select></label>
        <label className="field-label">From<input type="date" className="field-input mt-1" value={draft.start} onChange={set("start")} /></label>
        <label className="field-label">To<input type="date" className="field-input mt-1" value={draft.end} onChange={set("end")} /></label>
      </div>
      <button className="primary-button mt-4" disabled={busy || draft.name.trim().length < 3} onClick={() => void submit()}><Play className="h-4 w-4" />Queue build</button>
    </article>
  );
}

function Datasets({ isAdmin, onMessage }: { isAdmin: boolean; onMessage: (message: string) => void }) {
  const load = useCallback(() => api.researchDatasets(), []);
  const { data, loading, refresh } = useLoad(load, onMessage);
  const rows = data ?? [];
  const resume = async (row: ResearchDataset) => {
    try {
      await api.resumeDataset(row.id);
      onMessage(`${row.name}: resume queued. Months already fetched are kept.`);
      refresh();
    } catch (error) {
      onMessage(error instanceof Error ? error.message : "Could not resume.");
    }
  };
  const active = (row: ResearchDataset) => row.build?.status === "QUEUED" || row.build?.status === "RUNNING";
  return (
    <section>
      <Header eyebrow="Historical data" title="Datasets" copy="Each dataset is a fixed set of bars with a content hash. Coverage is measured against the benchmark's own sessions; missing bars are reported, never filled." onRefresh={refresh} loading={loading} />
      {isAdmin && <NewDatasetForm onQueued={refresh} onMessage={onMessage} />}
      <article className="panel mt-6 overflow-hidden">
        {rows.length ? (
          <div className="table-scroll">
            <table className="terminal-table">
              <thead><tr><th>Dataset</th><th>Period</th><th>Instruments</th><th>Bars</th><th>Sessions</th><th>Complete</th><th>Prices</th><th>Content hash</th></tr></thead>
              <tbody>
                {rows.map((row) => (
                  <tr key={row.id}>
                    <td>
                      <strong>{row.name}</strong><span className={`status-pill ${row.status === "COMPLETE" ? "status-good" : "status-watch"}`}>{titleCase(row.status)}</span>
                      <BuildState row={row} />
                      {isAdmin && row.status !== "COMPLETE" && !active(row) && <button className="secondary-button mt-2" onClick={() => void resume(row)} data-testid={`resume-${row.name}`}><RefreshCw className="h-4 w-4" />Resume build</button>}
                    </td>
                    <td>{row.start_date} → {row.end_date}<span>{row.timeframe} · {row.source}</span></td>
                    <td className="numeric">{row.instrument_count}</td>
                    <td className="numeric">{row.row_count.toLocaleString("en-IN")}</td>
                    <td className="numeric">{row.sessions}</td>
                    <td className="numeric">{pct(row.complete_instrument_sessions, row.instrument_sessions)}</td>
                    <td>{titleCase(row.price_adjustment.toLowerCase())}</td>
                    <td className="muted-cell font-mono text-xs">{row.content_sha256 ? row.content_sha256.slice(0, 16) : "not finalised"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <div className="empty-inset m-5 flex flex-col items-center gap-3 p-10 text-center">
            <Database className="h-7 w-7 text-slate-500" />
            <p className="text-sm text-slate-400">No datasets yet. Build one above; it runs on the research VM after 3:40 PM.</p>
          </div>
        )}
      </article>
    </section>
  );
}

// --- jobs --------------------------------------------------------------------------------

function Jobs({ isAdmin, onMessage }: { isAdmin: boolean; onMessage: (message: string) => void }) {
  const load = useCallback(() => api.researchJobs(), []);
  const { data, loading, refresh } = useLoad(load, onMessage);
  const cancel = async (job: ResearchJob) => {
    try {
      await api.cancelResearchJob(job.id);
      onMessage(job.status === "QUEUED" ? "Job cancelled." : "Cancellation requested; the worker stops the job at its next check.");
      refresh();
    } catch (error) {
      onMessage(error instanceof Error ? error.message : "Could not cancel the job");
    }
  };
  return (
    <section>
      <Header eyebrow="Research worker" title="Jobs" copy="Backtests, sweeps, dataset builds, experiment stages and forward tests, run by the research worker and never by the API." onRefresh={refresh} loading={loading} />
      <article className="panel mt-6 overflow-hidden">
        <div className="table-scroll">
          <table className="terminal-table">
            <thead><tr><th>Job</th><th>Status</th><th>Attempts</th><th>Asked</th><th>Finished</th><th>Detail</th><th /></tr></thead>
            <tbody>
              {(data ?? []).map((job) => (
                <tr key={job.id}>
                  <td><strong>{titleCase(job.job_type)}</strong><span className="font-mono text-xs">{job.id.slice(0, 8)}</span></td>
                  <td><span className={`status-pill ${statusTone(job.status === "SUCCEEDED" ? "healthy" : job.status === "FAILED" ? "failed" : "degraded")}`}>{titleCase(job.status.toLowerCase())}</span></td>
                  <td className="numeric">{job.attempts}/{job.max_attempts}</td>
                  <td className="muted-cell">{formatIstTimestamp(job.created_at)}</td>
                  <td className="muted-cell">{job.finished_at ? formatIstTimestamp(job.finished_at) : "—"}</td>
                  <td className="max-w-md text-xs text-slate-400">{job.failure_detail ?? (job.result ? JSON.stringify(job.result).slice(0, 140) : "")}</td>
                  <td>{isAdmin && (job.status === "QUEUED" || job.status === "RUNNING") && !job.cancel_requested && <button className="secondary-button" onClick={() => void cancel(job)}><Ban className="h-4 w-4" />Cancel</button>}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {!loading && !(data ?? []).length && <p className="p-5 text-sm text-slate-500">No research jobs yet.</p>}
      </article>
    </section>
  );
}

// --- experiments -----------------------------------------------------------------------------

function Experiments({ isAdmin, onMessage }: { isAdmin: boolean; onMessage: (message: string) => void }) {
  const load = useCallback(
    () => Promise.all([api.researchExperiments(), api.researchHypotheses(), api.researchDatasets(), api.strategies()]),
    [],
  );
  const { data, loading, refresh } = useLoad(load, onMessage);
  const [experiments, hypotheses, datasets, strategies] = data ?? [[], [], [], []];
  const [selected, setSelected] = useState<string | null>(null);
  const current = selected ?? (experiments as ResearchExperiment[])[0]?.id ?? null;
  return (
    <section>
      <Header eyebrow="Pre-registered" title="Experiments" copy="Written down before they run, frozen when registered, and scored on the holdout once." onRefresh={refresh} loading={loading} />
      {isAdmin && <NewExperimentForm hypotheses={hypotheses as ResearchHypothesis[]} datasets={datasets as ResearchDataset[]} strategies={strategies as PaperStrategy[]} onMessage={onMessage} onCreated={(id) => { setSelected(id); refresh(); }} onRefresh={refresh} />}
      <div className="mt-6 grid gap-4 xl:grid-cols-[minmax(0,320px)_minmax(0,1fr)]">
        <article className="panel p-3">
          {(experiments as ResearchExperiment[]).length ? (experiments as ResearchExperiment[]).map((item) => (
            <button key={item.id} onClick={() => setSelected(item.id)} className={`block w-full rounded-md px-3 py-2 text-left ${item.id === current ? "bg-slate-800" : "hover:bg-slate-800/50"}`}>
              <span className="block text-sm font-semibold text-white">{item.name}</span>
              <span className="mt-1 flex items-center gap-2 text-xs text-slate-400"><StatusPill experiment={item} />{item.variants} variants</span>
            </button>
          )) : <p className="p-3 text-sm text-slate-500">No experiments yet.</p>}
        </article>
        {current ? <ExperimentDetail id={current} isAdmin={isAdmin} onMessage={onMessage} onChanged={refresh} /> : <article className="empty-inset p-10 text-center text-sm text-slate-400">Select or create an experiment.</article>}
      </div>
    </section>
  );
}

function StatusPill({ experiment }: { experiment: ResearchExperiment }) {
  if (experiment.verdict === "PASSED") return <span className="status-pill status-good">Passed</span>;
  if (experiment.verdict === "FAILED") return <span className="status-pill status-bad">Failed</span>;
  return <span className={`status-pill ${experiment.status === "FAILED_TO_RUN" ? "status-bad" : "status-watch"}`}>{titleCase(experiment.status.toLowerCase())}</span>;
}

function ExperimentDetail({ id, isAdmin, onMessage, onChanged }: { id: string; isAdmin: boolean; onMessage: (m: string) => void; onChanged: () => void }) {
  const load = useCallback(() => api.researchExperiment(id), [id]);
  const { data, loading, refresh } = useLoad(load, onMessage);
  const [confirming, setConfirming] = useState(false);
  useEffect(() => setConfirming(false), [id]);
  if (!data) return <article className="panel p-5">{loading ? <div className="skeleton h-40" /> : null}</article>;
  const selection = data.results.find((item) => item.kind === "SELECTION");
  const holdout = data.results.find((item) => item.kind === "HOLDOUT");
  const act = async (action: () => Promise<unknown>, done: string) => {
    try {
      await action();
      onMessage(done);
      refresh();
      onChanged();
    } catch (error) {
      onMessage(error instanceof Error ? error.message : "The request was refused");
    }
  };
  return (
    <article className="panel p-5">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h3 className="text-lg font-semibold text-white">{data.name}</h3>
          <p className="mt-1 flex items-center gap-2 text-sm text-slate-400"><StatusPill experiment={data} />{data.registered_at ? <><Lock className="h-3.5 w-3.5" />Registered {formatIstTimestamp(data.registered_at)}</> : "Draft — not yet frozen"}</p>
        </div>
        {isAdmin && data.status === "DRAFT" && <button className="primary-button" onClick={() => void act(() => api.registerExperiment(id), "Registered and queued for selection.")}><Play className="h-4 w-4" />Register and run selection</button>}
        {isAdmin && data.status === "SELECTED" && !data.holdout_used && !confirming && <button className="primary-button" onClick={() => setConfirming(true)}><ShieldAlert className="h-4 w-4" />Score the holdout</button>}
      </div>
      {confirming && (
        <div className="mt-4 rounded-md border border-amber-500/40 bg-amber-500/10 p-4 text-sm text-amber-100">
          <p>The holdout ({data.holdout_start} → {data.holdout_end}) can be scored <strong>once</strong>, for the chosen parameters only. A second look is refused, because a second look is not a test.</p>
          <div className="mt-3 flex gap-2">
            <button className="primary-button" onClick={() => { setConfirming(false); void act(() => api.scoreHoldout(id), "Holdout scoring queued."); }}>Score it once</button>
            <button className="secondary-button" onClick={() => setConfirming(false)}>Not now</button>
          </div>
        </div>
      )}
      <dl className="mt-5 grid gap-x-6 gap-y-2 text-sm sm:grid-cols-2">
        <Row label="Strategy" value={`${String(data.strategy.name ?? data.strategy.id)} (${String(data.strategy.strategy_type)})`} />
        <Row label="Instruments" value={`${data.instruments.length}`} />
        <Row label="Selection" value={`${data.selection_start} → ${data.selection_end}`} />
        <Row label="Holdout (sealed)" value={`${data.holdout_start} → ${data.holdout_end}${data.holdout_used ? " · used" : ""}`} />
        <Row label="Walk-forward" value={`train ${data.train_sessions}, test ${data.test_sessions} sessions`} />
        <Row label="Success threshold" value={`mean R ≥ ${data.success_mean_r} and 95% CI above zero`} />
        <Row label="Grid" value={`${Object.entries(data.parameter_grid).map(([key, values]) => `${key}: ${values.join(", ")}`).join(" · ")} (${data.variants} variants)`} />
        {data.chosen_parameters && <Row label="Chosen in sample" value={Object.entries(data.chosen_parameters).map(([key, value]) => `${key}=${String(value)}`).join(", ")} />}
      </dl>
      {selection && <SelectionResult summary={selection.summary as SelectionSummary} fingerprint={selection.code_fingerprint} />}
      {holdout && <HoldoutResult summary={holdout.summary as HoldoutSummary} />}
    </article>
  );
}

function Row({ label, value }: { label: string; value: string }) {
  return <div className="flex min-w-0 flex-col"><dt className="text-xs uppercase tracking-wide text-slate-500">{label}</dt><dd className="break-words text-slate-200">{value}</dd></div>;
}

function StatLine({ title, stat }: { title: string; stat?: ResearchStat }) {
  if (!stat) return null;
  const ci = stat.ci95_mean_r;
  return (
    <tr>
      <td>{title}</td>
      <td className="numeric">{stat.trades}</td>
      <td className="numeric">{r(stat.mean_r)}</td>
      <td className="numeric">{ci ? `${r(ci[0])} … ${r(ci[1])}` : "n/a (<10 trades)"}</td>
      <td className="numeric">{r(stat.t_stat ?? null, 2)}</td>
      <td className="numeric">{stat.win_rate === null || stat.win_rate === undefined ? "—" : `${(stat.win_rate * 100).toFixed(1)}%`}</td>
    </tr>
  );
}

function StatTable({ rows }: { rows: [string, ResearchStat | undefined][] }) {
  return (
    <div className="table-scroll mt-3">
      <table className="terminal-table">
        <thead><tr><th /><th>Trades</th><th>Mean R</th><th>95% CI of mean R</th><th>t</th><th>Win rate</th></tr></thead>
        <tbody>{rows.map(([title, stat]) => <StatLine key={title} title={title} stat={stat} />)}</tbody>
      </table>
    </div>
  );
}

function SelectionResult({ summary, fingerprint }: { summary: SelectionSummary; fingerprint: string }) {
  const walk = summary.walk_forward ?? {};
  const dsr: Partial<Deflated> = walk.deflated_sharpe ?? {};
  const costs: Partial<Costs> = walk.cost_sensitivity ?? {};
  const regimes = walk.regimes ?? {};
  return (
    <section className="mt-6 border-t border-slate-800 pt-5">
      <h4 className="font-semibold text-white">Selection: walk-forward, out of sample</h4>
      <p className="mt-1 text-xs text-slate-500">{summary.selection_sessions} sessions · {summary.variants_tested} variants tried · code {fingerprint.slice(0, 12)} · dataset {summary.dataset?.name}</p>
      <StatTable rows={[["Stitched out-of-sample", walk.stitched], ...Object.entries(regimes).map(([name, stat]) => [`Benchmark ${name.toLowerCase()} days`, stat] as [string, ResearchStat])]} />
      <p className="mt-3 text-sm text-slate-300">
        Deflated Sharpe: observed {r(dsr.sharpe)} per trade against {r(dsr.threshold)} expected from the best of {dsr.trials} by luck.
        Probability it is real: <strong className={(dsr.dsr ?? 0) >= 0.95 ? "text-emerald-300" : "text-rose-300"}>{dsr.dsr === null || dsr.dsr === undefined ? "n/a" : `${(dsr.dsr * 100).toFixed(1)}%`}</strong> (0.95 or more counts).
      </p>
      <p className="mt-1 text-sm text-slate-300">Mean R at 1× / 1.5× / 2× charges: {r(costs.x1)} / {r(costs.x1_5)} / {r(costs.x2)}</p>
      <Folds folds={walk.folds ?? []} />
    </section>
  );
}

function Folds({ folds }: { folds: Fold[] }) {
  if (!folds.length) return <p className="mt-3 text-sm text-slate-500">Too few sessions for a walk-forward fold.</p>;
  return (
    <div className="table-scroll mt-3">
      <table className="terminal-table">
        <thead><tr><th>Train</th><th>Test</th><th>Chose</th><th>Out trades</th><th>Out avg R</th></tr></thead>
        <tbody>{folds.map((fold, index) => (
          <tr key={index}><td>{fold.train[0]} → {fold.train[1]}</td><td>{fold.test[0]} → {fold.test[1]}</td><td className="numeric">#{fold.chosen_index}</td><td className="numeric">{fold.out_of_sample.trades}</td><td className="numeric">{r(fold.out_of_sample.average_realized_r)}</td></tr>
        ))}</tbody>
      </table>
    </div>
  );
}

function HoldoutResult({ summary }: { summary: HoldoutSummary }) {
  const passed = summary.verdict === "PASSED";
  return (
    <section className="mt-6 border-t border-slate-800 pt-5">
      <h4 className="flex items-center gap-2 font-semibold text-white">
        {passed ? <CheckCircle2 className="h-5 w-5 text-emerald-300" /> : <XCircle className="h-5 w-5 text-rose-300" />}
        Holdout: {passed ? "passed" : "failed"}
      </h4>
      <p className="mt-1 text-xs text-slate-500">{summary.holdout?.[0]} → {summary.holdout?.[1]} · {summary.holdout_sessions} sessions · rule: {summary.verdict_rule}</p>
      <StatTable rows={[["Holdout", summary.summary], ...Object.entries(summary.regimes ?? {}).map(([name, stat]) => [`Benchmark ${name.toLowerCase()} days`, stat] as [string, ResearchStat])]} />
      <p className="mt-3 text-sm text-slate-300">Mean R at 1× / 1.5× / 2× charges: {r(summary.cost_sensitivity?.x1)} / {r(summary.cost_sensitivity?.x1_5)} / {r(summary.cost_sensitivity?.x2)}</p>
      <p className="mt-3 text-xs text-slate-500">A pass is evidence for forward paper trading. It changes nothing by itself; any strategy change is made in Strategies › Builder.</p>
    </section>
  );
}

// --- creating ---------------------------------------------------------------------------------

function NewExperimentForm({ hypotheses, datasets, strategies, onMessage, onCreated, onRefresh }: { hypotheses: ResearchHypothesis[]; datasets: ResearchDataset[]; strategies: PaperStrategy[]; onMessage: (m: string) => void; onCreated: (id: string) => void; onRefresh: () => void }) {
  const [open, setOpen] = useState(false);
  const [title, setTitle] = useState("");
  const [statement, setStatement] = useState("");
  const complete = useMemo(() => datasets.filter((item) => item.status === "COMPLETE"), [datasets]);
  const [draft, setDraft] = useState({ hypothesis_id: "", name: "", dataset_id: "", strategy_id: "", instruments: "", grid: '{"minimum_score": [65, 71, 77]}', selection_start: "", selection_end: "", holdout_start: "", holdout_end: "", train_sessions: "60", test_sessions: "20", success_mean_r: "0.1" });
  const set = (key: keyof typeof draft) => (event: { target: { value: string } }) => setDraft((current) => ({ ...current, [key]: event.target.value }));

  const addHypothesis = async () => {
    try {
      const created = await api.createHypothesis({ title, statement });
      setDraft((current) => ({ ...current, hypothesis_id: created.id }));
      onMessage("Hypothesis recorded.");
      setTitle("");
      setStatement("");
      onRefresh();
    } catch (error) {
      onMessage(error instanceof Error ? error.message : "Could not record the hypothesis");
    }
  };
  const create = async () => {
    let grid: Record<string, unknown[]>;
    try {
      grid = JSON.parse(draft.grid);
    } catch {
      onMessage("The parameter grid is not valid JSON, for example {\"minimum_score\": [65, 71]}.");
      return;
    }
    const body: NewExperiment = {
      hypothesis_id: draft.hypothesis_id,
      name: draft.name,
      dataset_id: draft.dataset_id,
      strategy_id: draft.strategy_id,
      instruments: draft.instruments.split(/[\s,]+/).map((item) => item.trim()).filter(Boolean),
      parameter_grid: grid,
      selection_start: draft.selection_start,
      selection_end: draft.selection_end,
      holdout_start: draft.holdout_start,
      holdout_end: draft.holdout_end,
      train_sessions: Number(draft.train_sessions),
      test_sessions: Number(draft.test_sessions),
      success_mean_r: Number(draft.success_mean_r),
    };
    try {
      const created = await api.createExperiment(body);
      onMessage("Experiment saved as a draft. Register it to freeze it and run selection.");
      setOpen(false);
      onCreated(created.id);
    } catch (error) {
      onMessage(error instanceof Error ? error.message : "The experiment was refused");
    }
  };

  if (!open) return <div className="mt-5"><button className="secondary-button" onClick={() => setOpen(true)}><FlaskConical className="h-4 w-4" />New experiment</button></div>;
  return (
    <article className="panel mt-5 p-5">
      <p className="font-semibold text-white">1. Hypothesis</p>
      <div className="mt-3 grid gap-3 sm:grid-cols-2">
        <label className="field-label">Existing<select id="exp-hypothesis" className="field-input mt-2" value={draft.hypothesis_id} onChange={set("hypothesis_id")}><option value="">Choose…</option>{hypotheses.map((item) => <option key={item.id} value={item.id}>{item.title}</option>)}</select></label>
        <div className="grid gap-2">
          <input id="hyp-title" className="field-input" placeholder="Or a new one: title" value={title} onChange={(event) => setTitle(event.target.value)} />
          <textarea id="hyp-statement" className="field-input" rows={2} placeholder="The claim, in one or two sentences" value={statement} onChange={(event) => setStatement(event.target.value)} />
          <button className="secondary-button" onClick={() => void addHypothesis()} disabled={title.length < 3 || statement.length < 10}>Record hypothesis</button>
        </div>
      </div>
      <p className="mt-6 font-semibold text-white">2. Experiment (frozen when registered)</p>
      <div className="mt-3 grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
        <label className="field-label">Name<input id="exp-name" className="field-input mt-2" value={draft.name} onChange={set("name")} /></label>
        <label className="field-label">Dataset<select id="exp-dataset" className="field-input mt-2" value={draft.dataset_id} onChange={set("dataset_id")}><option value="">Choose a finalised dataset…</option>{complete.map((item) => <option key={item.id} value={item.id}>{item.name} ({item.start_date} → {item.end_date})</option>)}</select></label>
        <label className="field-label">Strategy<select id="exp-strategy" className="field-input mt-2" value={draft.strategy_id} onChange={set("strategy_id")}><option value="">Choose…</option>{strategies.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}</select></label>
        <label className="field-label">Success: mean R ≥<input id="exp-threshold" className="field-input mt-2" type="number" step="0.01" value={draft.success_mean_r} onChange={set("success_mean_r")} /></label>
        <label className="field-label xl:col-span-4">Instruments (keys, comma or space separated)<textarea id="exp-instruments" className="field-input mt-2" rows={2} value={draft.instruments} onChange={set("instruments")} /></label>
        <label className="field-label xl:col-span-2">Parameter grid (JSON)<textarea id="exp-grid" className="field-input mt-2 font-mono text-xs" rows={3} value={draft.grid} onChange={set("grid")} /></label>
        <label className="field-label">Train sessions<input id="exp-train" className="field-input mt-2" type="number" value={draft.train_sessions} onChange={set("train_sessions")} /></label>
        <label className="field-label">Test sessions<input id="exp-test" className="field-input mt-2" type="number" value={draft.test_sessions} onChange={set("test_sessions")} /></label>
        <label className="field-label">Selection from<input id="exp-sel-start" className="field-input mt-2" type="date" value={draft.selection_start} onChange={set("selection_start")} /></label>
        <label className="field-label">Selection to<input id="exp-sel-end" className="field-input mt-2" type="date" value={draft.selection_end} onChange={set("selection_end")} /></label>
        <label className="field-label">Holdout from<input id="exp-hold-start" className="field-input mt-2" type="date" value={draft.holdout_start} onChange={set("holdout_start")} /></label>
        <label className="field-label">Holdout to<input id="exp-hold-end" className="field-input mt-2" type="date" value={draft.holdout_end} onChange={set("holdout_end")} /></label>
      </div>
      <div className="mt-4 flex gap-2">
        <button className="primary-button" onClick={() => void create()} disabled={!draft.hypothesis_id || !draft.dataset_id || !draft.strategy_id || draft.name.length < 3}>Save draft</button>
        <button className="secondary-button" onClick={() => setOpen(false)}>Close</button>
      </div>
    </article>
  );
}

// --- forward tests ---------------------------------------------------------------------------

const signedR = (value: number | null | undefined) => (value === null || value === undefined ? "—" : `${value >= 0 ? "+" : ""}${value.toFixed(3)}R`);

function ForwardTests({ isAdmin, onMessage }: { isAdmin: boolean; onMessage: (message: string) => void }) {
  const load = useCallback(() => api.researchForward(), []);
  const { data, loading, refresh } = useLoad(load, onMessage);
  const run = async () => {
    try {
      await api.runForwardGapFade();
      onMessage("Queued. The research worker runs it outside market hours; follow it in Jobs.");
      refresh();
    } catch (error) {
      onMessage(error instanceof Error ? error.message : "Could not queue the run");
    }
  };
  return (
    <section>
      <Header eyebrow="Backtest said one thing; what does the market say now?" title="Forward tests" copy="Rules applied every evening to the session just traded, on paper, by the research worker. A forward ledger is the only evidence that was not available when the rule was chosen. Nothing here trades." onRefresh={refresh} loading={loading} />
      <div className="mt-6 space-y-6">
        {(data ?? []).map((desk) => <ForwardCard key={desk.desk} desk={desk} isAdmin={isAdmin} onRun={() => void run()} />)}
        {!loading && !(data ?? []).length && <p className="text-sm text-slate-500">No forward desks.</p>}
      </div>
    </section>
  );
}

function ForwardCard({ desk, isAdmin, onRun }: { desk: ForwardDesk; isAdmin: boolean; onRun: () => void }) {
  const result = desk.result;
  const job = desk.latest_job;
  const busy = job !== null && (job.status === "QUEUED" || job.status === "RUNNING");
  const trades = result ? [...result.trades].reverse() : [];
  return (
    <article className="panel p-5" data-testid={`forward-${desk.desk}`}>
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="max-w-3xl">
          <p className="eyebrow">Forward test</p>
          <h3 className="text-lg font-semibold text-white">{desk.title}</h3>
          <p className="mt-1 text-sm text-slate-400">{desk.rule}</p>
          {result && <p className="mt-1 text-sm text-slate-400">{result.decision_rule}</p>}
        </div>
        {isAdmin && <button className="secondary-button" onClick={onRun} disabled={busy}><Play className="h-4 w-4" />{busy ? "Run queued" : "Run now"}</button>}
      </div>
      <div className="mt-4 grid gap-3 text-sm sm:grid-cols-3">
        <div><span className="field-label">Schedule</span><p className="text-slate-300">{desk.schedule}</p></div>
        <div data-testid="forward-last-job"><span className="field-label">Latest job</span><p className="text-slate-300">{job ? `${titleCase(job.status.toLowerCase())} · ${formatIstTimestamp(job.finished_at ?? job.created_at)}` : "None yet"}</p>{job?.failure_detail && <p className="text-xs text-rose-300">{job.failure_detail}</p>}</div>
        <div><span className="field-label">Sessions processed</span><p className="text-slate-300">{result ? `${result.sessions} since ${result.forward_start}${result.last_session ? `, last ${result.last_session}` : ""}` : "—"}</p></div>
      </div>
      {result && (
        <>
          <div className="table-scroll mt-5">
            <table className="terminal-table" data-testid="forward-summary">
              <thead><tr><th>Variant</th><th className="numeric">Trades</th><th className="numeric">Days</th><th className="numeric">Mean net R</th><th className="numeric">Mean − 2 SE</th><th className="numeric">Win</th><th className="numeric">₹</th><th>Decision</th></tr></thead>
              <tbody>
                {Object.entries(result.summary).map(([name, v]) => (
                  <tr key={name}>
                    <td><strong>{name}</strong>{name === result.primary && <span className="text-xs text-slate-400"> primary · decides after {result.decision_trades}</span>}</td>
                    <td className="numeric">{v.trades}</td>
                    <td className="numeric">{v.days}</td>
                    <td className="numeric">{signedR(v.mean_net_r)}</td>
                    <td className="numeric">{signedR(v.mean_minus_2se)}</td>
                    <td className="numeric">{v.win_rate === null ? "—" : `${(v.win_rate * 100).toFixed(0)}%`}</td>
                    <td className="numeric">{v.rupees.toLocaleString("en-IN", { maximumFractionDigits: 0 })}</td>
                    <td>{v.decision}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <details className="mt-4">
            <summary className="cursor-pointer text-sm text-slate-300">Trades ({result.trades.length}{result.trades.length >= 300 ? ", latest 300" : ""})</summary>
            {trades.length ? (
              <div className="table-scroll mt-2">
                <table className="terminal-table">
                  <thead><tr><th>Day</th><th>Variant</th><th>Share</th><th>Entry</th><th className="numeric">Entry ₹</th><th className="numeric">Exit ₹</th><th>Exit</th><th className="numeric">Net R</th><th className="numeric">₹</th></tr></thead>
                  <tbody>
                    {trades.map((t, i) => (
                      <tr key={`${t.day}-${t.variant}-${t.symbol}-${i}`}>
                        <td>{t.day}</td><td>{t.variant}</td><td><strong>{t.symbol}</strong></td><td>{t.entry_time}</td>
                        <td className="numeric">{t.entry}</td><td className="numeric">{t.exit}</td><td>{t.reason}</td>
                        <td className="numeric">{t.net_r}</td><td className="numeric">{t.pnl_rs}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : <p className="mt-2 text-sm text-slate-500">No trades yet.</p>}
          </details>
          {result.log.length > 0 && (
            <details className="mt-3">
              <summary className="cursor-pointer text-sm text-slate-300">Log of the last run</summary>
              <pre className="mt-2 whitespace-pre-wrap text-xs text-slate-400">{result.log.join("\n")}</pre>
            </details>
          )}
        </>
      )}
    </article>
  );
}

// --- study runs ------------------------------------------------------------------------------

type StudyStat = { trades: number; mean: number | null; se: number | null; t: number | null; win: number | null };
type StudyVariant = StudyStat & { gross: number | null; mean_cost_r: number | null; at_1_5x: number | null; at_2x: number | null; long: StudyStat; short: StudyStat; by_year: Record<string, StudyStat>; exits: Record<string, number> };
type StudyResult = {
  phase?: string;
  period?: [string, string];
  sessions?: number;
  candidates?: number;
  stopped_early?: string;
  progress?: { stage: string; done: number; total: number; at: string };
  prediction?: { picks: number; in_top10: number; hit_rate: number | null; chance_rate: number | null; direction_right: number | null };
  summary?: Record<string, StudyVariant>;
  choice?: { variant: string | null; qualifies: boolean; reasons: string[] };
  verdict?: { verdict: string; reasons: string[] };
  trades_total?: number;
};
const share = (value: number | null | undefined) => (value === null || value === undefined ? "—" : `${(value * 100).toFixed(1)}%`);

function StudyRuns({ isAdmin, onMessage }: { isAdmin: boolean; onMessage: (message: string) => void }) {
  const load = useCallback(() => api.studyRuns(), []);
  const { data, loading, refresh } = useLoad(load, onMessage);
  const runs = useMemo(() => data ?? [], [data]);
  const active = runs.some((run) => run.job.status === "QUEUED" || run.job.status === "RUNNING");
  useEffect(() => {
    if (!active) return undefined;
    const timer = window.setInterval(refresh, 15000);
    return () => window.clearInterval(timer);
  }, [active, refresh]);
  const queue = async (phase: "selection" | "holdout") => {
    try {
      await api.queueStudyRun("top_movers", phase);
      onMessage(phase === "holdout" ? "Holdout queued. It can be scored only once." : "Selection run queued. It runs outside market hours.");
      refresh();
    } catch (error) {
      onMessage(error instanceof Error ? error.message : "Could not queue the study");
    }
  };
  return (
    <article className="panel mt-6 p-5" data-testid="study-runs">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="max-w-3xl">
          <p className="eyebrow">Pre-registered, run by the research worker</p>
          <h3 className="text-lg font-semibold text-white">Study runs</h3>
          <p className="mt-1 text-sm text-slate-400">Top movers at 9:30 (docs/research/top-movers-prereg-2026-12-07.md): selection on 2023-25, a sealed 2026 holdout scored once, only if selection qualifies.</p>
        </div>
        {isAdmin && (
          <div className="flex gap-2">
            <button className="secondary-button" disabled={active} onClick={() => void queue("selection")}><Play className="h-4 w-4" />Run selection</button>
            <button className="secondary-button" disabled={active} onClick={() => void queue("holdout")}><Lock className="h-4 w-4" />Score holdout</button>
          </div>
        )}
      </div>
      {!loading && !runs.length && <p className="mt-4 text-sm text-slate-500">No runs yet. The study runs once its dataset (liquid-nse-1m-2023) is complete.</p>}
      <div className="mt-4 space-y-4">
        {runs.map((run) => <StudyRunCard key={run.job.id} run={run} />)}
      </div>
    </article>
  );
}

function StudyRunCard({ run }: { run: StudyRun }) {
  const result = (run.job.result ?? {}) as StudyResult;
  const phase = String((run.job.result as StudyResult | null)?.phase ?? "");
  const progress = result.progress;
  return (
    <div className="rounded-lg border border-slate-700 p-4" data-testid={`study-run-${run.job.id}`}>
      <p className="text-sm text-slate-300"><strong>{run.title}</strong> · {phase || "run"} · <span className={`status-pill ${statusTone(run.job.status === "SUCCEEDED" ? "healthy" : run.job.status === "FAILED" ? "failed" : "degraded")}`}>{titleCase(run.job.status.toLowerCase())}</span> · {formatIstTimestamp(run.job.finished_at ?? run.job.created_at)}</p>
      {progress && run.job.status === "RUNNING" && (
        <div className="mt-2" data-testid="study-progress">
          <p className="text-xs text-slate-400">{progress.stage}: {progress.done} of {progress.total}</p>
          <div className="mt-1 h-2 rounded bg-slate-800"><div className="h-2 rounded bg-emerald-500" style={{ width: `${progress.total ? Math.round((progress.done / progress.total) * 100) : 0}%` }} /></div>
        </div>
      )}
      {run.job.failure_detail && <p className="mt-2 text-xs text-rose-300">{run.job.failure_detail}</p>}
      {result.stopped_early && <p className="mt-2 text-xs text-amber-300">{result.stopped_early}</p>}
      {result.choice && <p className="mt-2 text-sm text-slate-200" data-testid="study-choice">Selection: best {result.choice.variant ?? "—"} — {result.choice.qualifies ? "qualifies for the holdout" : `does not qualify (${result.choice.reasons.join("; ")}); the holdout stays sealed`}</p>}
      {result.verdict && <p className="mt-2 text-sm text-slate-200" data-testid="study-verdict">Holdout: {result.verdict.verdict}{result.verdict.reasons.length ? ` (${result.verdict.reasons.join("; ")})` : ""}</p>}
      {result.prediction && <p className="mt-2 text-xs text-slate-400">9:30 picks among the day&apos;s actual top 10 movers: {share(result.prediction.hit_rate)} (chance {share(result.prediction.chance_rate)}); direction right {share(result.prediction.direction_right)}. {result.sessions} sessions, {result.candidates} candidates.</p>}
      {result.summary && (
        <div className="table-scroll mt-3">
          <table className="terminal-table">
            <thead><tr><th>Variant</th><th className="numeric">Trades</th><th className="numeric">Gross R</th><th className="numeric">Net R</th><th className="numeric">t</th><th className="numeric">Win</th><th className="numeric">At 1.5× cost</th><th className="numeric">At 2× cost</th><th>By year (net R)</th></tr></thead>
            <tbody>
              {Object.entries(result.summary).map(([name, v]) => (
                <tr key={name}>
                  <td><strong>{name}</strong></td>
                  <td className="numeric">{v.trades}</td>
                  <td className="numeric">{signedR(v.gross)}</td>
                  <td className="numeric">{signedR(v.mean)}</td>
                  <td className="numeric">{v.t === null ? "—" : v.t.toFixed(2)}</td>
                  <td className="numeric">{share(v.win)}</td>
                  <td className="numeric">{signedR(v.at_1_5x)}</td>
                  <td className="numeric">{signedR(v.at_2x)}</td>
                  <td className="text-xs">{Object.entries(v.by_year).map(([year, s]) => `${year} ${signedR(s.mean)} (${s.trades})`).join(" · ")}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
