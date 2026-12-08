"use client";

import {
  Activity,
  BatteryCharging,
  BellRing,
  CalendarClock,
  CalendarDays,
  Cpu,
  Database,
  FlaskConical,
  Gauge,
  GitCommit,
  Radio,
  RefreshCw,
  Server,
  ShieldCheck,
  Wifi,
} from "lucide-react";
import { useCallback, useEffect, useState } from "react";

import {
  api,
  type ExecutionParityReport,
  type OmsReconciliation,
  type Overview,
  type ResearchWorkerStatus,
  type ScannerStatus,
  type SchedulerStatus,
  type SystemInfrastructure,
} from "../../components/api";
import { formatIstTimestamp, statusTone, titleCase } from "../../lib/formatting";
import { DiagnosticsPanel } from "../reports/diagnostics-panel";

const serviceIcons = {
  api: Wifi,
  database: Database,
  redis: Activity,
  scanner: Radio,
  market: Radio,
  firstock: Radio,
  telegram: BellRing,
  calendar: CalendarDays,
  build: GitCommit,
  research: FlaskConical,
};

function buildCard(overview: Overview) {
  const build = overview.build;
  if (!build) return { status: "unknown", detail: "This API does not report its build." };
  const commit = build.commit === "unknown" ? "commit not stamped in this image" : `commit ${build.commit.slice(0, 12)}`;
  return { status: build.commit === "unknown" ? "degraded" : "healthy", detail: `${commit} · source ${build.source_fingerprint.slice(0, 12)}` };
}

function formatAge(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined) return "—";
  if (seconds < 60) return `${seconds}s ago`;
  if (seconds < 3600) return `${Math.floor(seconds / 60)}m ${seconds % 60}s ago`;
  const hrs = Math.floor(seconds / 3600);
  const mins = Math.floor((seconds % 3600) / 60);
  return `${hrs}h ${mins}m ago`;
}

function formatDuration(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined) return "—";
  const mins = Math.floor(seconds / 60);
  const secs = seconds % 60;
  return `${mins}m ${secs}s`;
}

export function SystemHealthPanel({
  overview,
  scanner,
  onMessage,
}: {
  overview: Overview;
  scanner: ScannerStatus;
  onMessage?: (message: string) => void;
}) {
  const [reconciliation, setReconciliation] = useState<OmsReconciliation | null>(null);
  const [reconciliationLoading, setReconciliationLoading] = useState(true);
  const [research, setResearch] = useState<ResearchWorkerStatus | null>(null);
  const [infra, setInfra] = useState<SystemInfrastructure | null>(null);
  const [scheduler, setScheduler] = useState<SchedulerStatus | null>(null);
  const [parity, setParity] = useState<ExecutionParityReport | null>(null);

  const loadChecks = useCallback(() => {
    setReconciliationLoading(true);
    void api.researchWorker().then(setResearch).catch(() => setResearch(null));
    void api.infrastructure().then(setInfra).catch(() => setInfra(null));
    void api.systemScheduler().then(setScheduler).catch(() => setScheduler(null));
    void api.executionParity().then(setParity).catch(() => setParity(null));
    void api
      .omsReconciliations()
      .then((checks) => setReconciliation(checks[0] ?? null))
      .finally(() => setReconciliationLoading(false));
  }, []);

  useEffect(loadChecks, [loadChecks]);

  const liveDisabled = overview.mode !== "LIVE" || !overview.live_trading_enabled;
  const services = [
    ["Application API", overview.api, "api"],
    ["PostgreSQL", overview.database, "database"],
    ["Redis", overview.redis, "redis"],
    ["Scanner worker", { status: scanner.status, detail: scanner.detail }, "scanner"],
    ["Market data", overview.market_data, "market"],
    ...(overview.firstock && overview.firstock.status !== "not_configured"
      ? ([["Firstock", overview.firstock, "firstock"]] as const)
      : []),
    ["Telegram", overview.telegram, "telegram"],
    [
      "Startup reconciliation",
      {
        status: reconciliation?.status.toLowerCase() ?? "not_run",
        detail: reconciliation?.detail ?? "No reconciliation checkpoint has been recorded yet.",
      },
      "api",
    ],
    ["NSE calendar", overview.calendar ?? { status: "unknown", detail: "This API does not report calendar coverage." }, "calendar"],
    ["API build", buildCard(overview), "build"],
    [
      "Research worker",
      research
        ? {
            status: research.status,
            detail: `${research.detail} ${research.window_detail} Queued ${research.queued}, running ${research.running}.`,
          }
        : { status: "unknown", detail: "Research worker status is unavailable." },
      "research",
    ],
  ] as const;

  return (
    <section className="space-y-6">
      <div className="page-toolbar">
        <div>
          <p className="eyebrow">Infrastructure</p>
          <div className="flex flex-wrap items-center gap-3">
            <h2 className="page-title">System health</h2>
            <span className={`status-pill ${liveDisabled ? "status-watch" : "status-bad"}`}>
              {liveDisabled ? "LIVE DISABLED" : "LIVE ENABLED"}
            </span>
          </div>
          <p className="page-copy">
            Backend-checked service state, host resources, UPS protection, and OMS reconciliation for the active{" "}
            <strong>{overview.mode}</strong> environment.
          </p>
        </div>
        <button className="secondary-button" onClick={loadChecks} disabled={reconciliationLoading}>
          <RefreshCw className={`h-4 w-4 ${reconciliationLoading ? "animate-spin" : ""}`} />
          Refresh checks
        </button>
      </div>

      {/* Core Services Grid */}
      <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
        {services.map(([name, item, icon]) => {
          const Icon = serviceIcons[icon];
          return (
            <article key={name} className="panel p-5">
              <div className="flex items-center justify-between gap-3">
                <span className="flex items-center gap-2 text-sm font-semibold text-white">
                  <Icon className="h-4 w-4 text-slate-500" />
                  {name}
                </span>
                <span className={`status-pill ${statusTone(item.status)}`}>{titleCase(item.status)}</span>
              </div>
              <p className="mt-4 min-h-10 text-sm leading-5 text-slate-400">{item.detail}</p>
            </article>
          );
        })}
      </div>

      {/* Part 13 Live Infrastructure, Scanner Latency & UPS Protection */}
      {infra && (
        <>
          <div className="grid gap-4 lg:grid-cols-2">
            {/* Scanner Latency & WebSocket Connectivity */}
            <article className="panel p-5" data-testid="infra-scanner-latency">
              <div className="flex items-center justify-between gap-3">
                <span className="flex items-center gap-2 text-sm font-semibold text-white">
                  <Gauge className="h-4 w-4 text-emerald-400" />
                  Scanner engine &amp; WebSocket feed
                </span>
                <span className={`status-pill ${statusTone(infra.websocket_feed.status)}`}>
                  {titleCase(infra.websocket_feed.status)}
                </span>
              </div>
              <p className="mt-2 text-xs text-slate-400">{infra.websocket_feed.detail}</p>
              <div className="mt-4 grid gap-3 sm:grid-cols-3">
                <StatBox
                  label="Avg compute / bar"
                  value={
                    infra.scanner_telemetry.available && infra.scanner_telemetry.avg_compute_ms !== undefined
                      ? `${infra.scanner_telemetry.avg_compute_ms.toFixed(2)} ms`
                      : "Idle"
                  }
                />
                <StatBox
                  label="Max compute / bar"
                  value={
                    infra.scanner_telemetry.available && infra.scanner_telemetry.max_compute_ms !== undefined
                      ? `${infra.scanner_telemetry.max_compute_ms.toFixed(2)} ms`
                      : "Idle"
                  }
                />
                <StatBox
                  label="Last tick age"
                  value={formatAge(infra.websocket_feed.last_tick_age_seconds)}
                />
              </div>
              <div className="mt-3 flex flex-wrap gap-x-5 gap-y-1 text-xs text-slate-400">
                <span>
                  Tracked: <strong className="text-slate-200">{infra.scanner_telemetry.tracked_instruments ?? 0}</strong>
                </span>
                <span>
                  Bars processed:{" "}
                  <strong className="text-slate-200">
                    {(infra.scanner_telemetry.candles_processed ?? 0).toLocaleString("en-IN")}
                  </strong>
                </span>
                <span>
                  Synthetic bars:{" "}
                  <strong className="text-slate-200">{infra.scanner_telemetry.synthetic_updates ?? 0}</strong>
                </span>
                <span>
                  DB size:{" "}
                  <strong className="text-slate-200">
                    {infra.database_size_mb !== null ? `${infra.database_size_mb.toLocaleString("en-IN")} MB` : "—"}
                  </strong>
                </span>
                <span>
                  Redis RAM:{" "}
                  <strong className="text-slate-200">
                    {infra.redis_memory.used_memory_mb !== null ? `${infra.redis_memory.used_memory_mb} MB` : "—"}
                    {infra.redis_memory.maxmemory_mb ? ` / ${infra.redis_memory.maxmemory_mb} MB` : ""}
                  </strong>
                </span>
              </div>
            </article>

            {/* UPS & Auto-Recovery */}
            <article className="panel p-5" data-testid="infra-ups-card">
              <div className="flex items-center justify-between gap-3">
                <span className="flex items-center gap-2 text-sm font-semibold text-white">
                  <BatteryCharging className="h-4 w-4 text-emerald-400" />
                  UPS &amp; shutdown coordination
                </span>
                <span
                  className={`status-pill ${
                    !infra.ups.available
                      ? "status-muted"
                      : infra.ups.status?.includes("OB")
                      ? "status-bad"
                      : infra.ups.fresh
                      ? "status-good"
                      : "status-watch"
                  }`}
                >
                  {!infra.ups.available ? "Unavailable" : infra.ups.status ?? "Unknown"}
                </span>
              </div>
              {infra.ups.available ? (
                <>
                  <p className="mt-2 text-xs text-slate-400">
                    {infra.ups.model ?? "APC Back-UPS"} · Updated {formatAge(infra.ups.age_seconds)}
                  </p>
                  <div className="mt-4 grid gap-3 sm:grid-cols-3">
                    <StatBox
                      label="Battery"
                      value={infra.ups.battery_charge != null ? `${infra.ups.battery_charge}%` : "—"}
                    />
                    <StatBox
                      label="UPS load"
                      value={infra.ups.ups_load != null ? `${infra.ups.ups_load}%` : "—"}
                    />
                    <StatBox
                      label="Est. runtime"
                      value={formatDuration(infra.ups.battery_runtime_seconds)}
                    />
                  </div>
                  <div className="mt-3 flex flex-wrap gap-x-5 gap-y-1 text-xs text-slate-400">
                    <span className="inline-flex items-center gap-1">
                      <ShieldCheck className="h-3.5 w-3.5 text-emerald-400" />
                      Proxmox NUT:{" "}
                      <strong className="text-slate-200">
                        {infra.ups.proxmox_nut_connected
                          ? `Armed (${infra.ups.proxmox_shutdown_delay_seconds ?? 90}s OB)`
                          : "Monitor only"}
                      </strong>
                    </span>
                    <span>
                      NAS WoL watchdog:{" "}
                      <strong className="text-slate-200">
                        {infra.ups.wake_pending ? "Wake pending" : infra.ups.wol_target_online ? "Active (Z2 online)" : "Active"}
                      </strong>
                    </span>
                  </div>
                </>
              ) : (
                <p className="mt-4 text-xs text-slate-400">
                  Live UPS telemetry is not published to Redis in this environment.
                </p>
              )}
            </article>
          </div>

          {/* Hosts & Worker Resources */}
          <article className="panel overflow-hidden" data-testid="infra-hosts-table">
            <div className="flex items-center gap-2 border-b border-slate-800 px-5 py-4">
              <Server className="h-4 w-4 text-emerald-400" />
              <div>
                <p className="eyebrow">NAS + Proxmox Compute &amp; Research</p>
                <h3 className="text-sm font-semibold text-white">Host &amp; worker resources</h3>
              </div>
            </div>
            <div className="table-scroll">
              <table className="terminal-table w-full text-left text-xs">
                <thead>
                  <tr>
                    <th className="py-3 pl-5 pr-4">Node</th>
                    <th className="py-3 px-4">Status</th>
                    <th className="py-3 px-4 text-right">CPUs / Load (1m)</th>
                    <th className="py-3 px-4 text-right">Memory</th>
                    <th className="py-3 px-4 text-right">Disk</th>
                    <th className="py-3 px-4">Build</th>
                    <th className="py-3 pl-4 pr-5 text-right">Seen</th>
                  </tr>
                </thead>
                <tbody>
                  {infra.hosts.map((host) => (
                    <tr key={host.role}>
                      <td className="py-3 pl-5 pr-4">
                        <strong className="block text-slate-100">{host.label}</strong>
                        <span className="font-mono text-[11px] text-slate-500">{host.hostname}</span>
                      </td>
                      <td className="py-3 px-4">
                        <span className={`status-pill ${statusTone(host.status)}`}>{titleCase(host.status)}</span>
                      </td>
                      <td className="py-3 px-4 text-right font-mono">
                        <span className="inline-flex items-center gap-1">
                          <Cpu className="h-3 w-3 text-slate-500" />
                          {host.cpu_count}c · {host.load_1m !== null ? host.load_1m.toFixed(2) : "—"}
                        </span>
                      </td>
                      <td className="py-3 px-4 text-right font-mono">
                        {host.mem_used_mb !== null && host.mem_total_mb !== null
                          ? `${(host.mem_used_mb / 1024).toFixed(1)} / ${(host.mem_total_mb / 1024).toFixed(1)} GiB (${host.mem_used_percent ?? 0}%)`
                          : "—"}
                      </td>
                      <td className="py-3 px-4 text-right font-mono">
                        {host.disk_used_gb !== null && host.disk_total_gb !== null
                          ? `${host.disk_used_gb} / ${host.disk_total_gb} GB (${host.disk_used_percent ?? 0}%)`
                          : "—"}
                      </td>
                      <td className="py-3 px-4 font-mono text-[11px] text-slate-400">
                        {host.commit ? host.commit.slice(0, 8) : "—"}
                      </td>
                      <td className="py-3 pl-4 pr-5 text-right font-mono text-slate-400">
                        {formatAge(host.age_seconds)}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </article>
        </>
      )}

      {parity && (
        <article className="panel p-5" data-testid="portfolio-streamer-card">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="flex items-center gap-2 text-sm font-semibold text-white">
              <Radio className="h-4 w-4 text-emerald-400" />
              Upstox Portfolio Streamer
            </span>
            <span className={`status-pill ${statusTone(parity.portfolio_streamer.status)}`}>
              {titleCase(parity.portfolio_streamer.status)}
            </span>
          </div>
          <p className="mt-2 text-xs text-slate-400">{parity.portfolio_streamer.detail}</p>
          <div className="mt-4 grid gap-3 sm:grid-cols-3 text-xs">
            <StatBox label="Persisted events" value={String(parity.portfolio_streamer.metrics.persisted ?? 0)} />
            <StatBox label="Duplicates dropped" value={String(parity.portfolio_streamer.metrics.duplicates_dropped ?? 0)} />
            <StatBox label="Out-of-order dropped" value={String(parity.portfolio_streamer.metrics.out_of_order_dropped ?? 0)} />
          </div>
        </article>
      )}

      <article className="panel overflow-hidden" data-testid="scheduler-jobs-table">
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-800 px-5 py-4">
          <div className="flex items-center gap-2">
            <CalendarClock className="h-4 w-4 text-emerald-400" />
            <div>
              <p className="eyebrow">Live APScheduler runtime ({scheduler?.timezone ?? "Asia/Kolkata"})</p>
              <h3 className="text-sm font-semibold text-white">Scheduled background jobs</h3>
            </div>
          </div>
          <span className={`status-pill ${scheduler?.running ? "status-good" : "status-watch"}`}>
            {scheduler?.running ? `${scheduler.jobs.length} active` : "Scheduler idle"}
          </span>
        </div>
        {scheduler?.jobs.length ? (
          <div className="table-scroll">
            <table className="terminal-table w-full text-left text-xs">
              <thead>
                <tr>
                  <th className="py-3 pl-5 pr-4">Job</th>
                  <th className="py-3 px-4">Schedule trigger</th>
                  <th className="py-3 px-4">Next run (IST)</th>
                  <th className="py-3 pl-4 pr-5 text-right">Misfire grace</th>
                </tr>
              </thead>
              <tbody>
                {scheduler.jobs.map((job) => (
                  <tr key={job.id}>
                    <td className="py-3 pl-5 pr-4">
                      <strong className="block text-slate-100">{job.name}</strong>
                      <span className="font-mono text-[11px] text-slate-500">{job.id}</span>
                    </td>
                    <td className="py-3 px-4 font-mono text-slate-300">{job.trigger}</td>
                    <td className="py-3 px-4 font-mono text-slate-300">
                      {job.next_run_at ? formatIstTimestamp(job.next_run_at) : "Paused / external"}
                    </td>
                    <td className="py-3 pl-4 pr-5 text-right font-mono text-slate-400">
                      {job.misfire_grace_time !== null ? `${job.misfire_grace_time}s` : "—"}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <p className="p-5 text-xs text-slate-500">No active APScheduler jobs reported by this API process.</p>
        )}
      </article>

      <DiagnosticsPanel onMessage={onMessage ?? (() => {})} />
    </section>
  );
}

function StatBox({ label, value }: { label: string; value: string }) {
  return (
    <div className="glass-inset rounded-md p-3">
      <p className="text-[10px] font-bold uppercase tracking-[.12em] text-slate-500">{label}</p>
      <p className="mt-1.5 font-mono text-sm font-semibold text-white">{value}</p>
    </div>
  );
}
