"use client";

import { ChevronDown, ChevronRight, RefreshCw, ScrollText, Search, ShieldAlert } from "lucide-react";
import { useCallback, useEffect, useState } from "react";

import { api, type AuditLog } from "../../components/api";
import { Paged } from "../../components/paged";
import { formatIstTimestamp } from "../../lib/formatting";

const CATEGORIES = [
  { prefix: "", label: "All events" },
  { prefix: "live.", label: "Live & safety" },
  { prefix: "settings.", label: "Settings" },
  { prefix: "telegram.", label: "Telegram" },
  { prefix: "broker.", label: "Brokers" },
  { prefix: "portfolio.", label: "Portfolio" },
  { prefix: "auth.", label: "Auth & sessions" },
] as const;

export function AuditPanel({
  isAdmin,
  onMessage,
}: {
  isAdmin: boolean;
  onMessage: (message: string) => void;
}) {
  const [rows, setRows] = useState<AuditLog[]>([]);
  const [loading, setLoading] = useState(true);
  const [typed, setTyped] = useState("");
  // What is searched for: the box's text once typing pauses, so a word is one request.
  const [search, setSearch] = useState("");
  useEffect(() => {
    const timer = window.setTimeout(() => setSearch(typed), 300);
    return () => window.clearTimeout(timer);
  }, [typed]);
  const [eventType, setEventType] = useState("");
  const [expanded, setExpanded] = useState<Record<string, boolean>>({});

  const load = useCallback(async () => {
    if (!isAdmin) {
      setLoading(false);
      return;
    }
    setLoading(true);
    try {
      setRows(await api.auditLogs({ limit: 250, search: search || undefined, event_type: eventType || undefined }));
    } catch (error) {
      onMessage(error instanceof Error ? error.message : "Could not load audit log.");
    } finally {
      setLoading(false);
    }
  }, [eventType, isAdmin, onMessage, search]);

  useEffect(() => {
    void load();
  }, [load]);

  if (!isAdmin) {
    return (
      <section className="panel mt-6 max-w-4xl p-6 text-sm text-slate-300" data-testid="audit-panel">
        <div className="flex items-start gap-3">
          <ShieldAlert className="mt-0.5 h-5 w-5 shrink-0 text-amber-400" />
          <div>
            <h2 className="font-semibold text-white">Administrator access required</h2>
            <p className="mt-1 text-slate-400">
              Security and operational audit logs contain user identifiers, IP addresses, and live arming records and are
              visible only to administrators.
            </p>
          </div>
        </div>
      </section>
    );
  }

  return (
    <section className="space-y-5" data-testid="audit-panel">
      <div className="page-toolbar">
        <div>
          <p className="eyebrow">Immutable trail</p>
          <h2 className="page-title">Audit log</h2>
          <p className="page-copy">
            Searchable operational record covering live activations, manual clears, settings changes, broker logins, and
            security events.
          </p>
        </div>
        <button className="secondary-button" onClick={() => void load()} disabled={loading}>
          <RefreshCw className={`h-4 w-4 ${loading ? "animate-spin" : ""}`} />
          Refresh
        </button>
      </div>

      <div className="flex flex-wrap items-center gap-3">
        <div className="flex flex-wrap gap-1.5" role="group" aria-label="Audit category">
          {CATEGORIES.map((item) => (
            <button
              key={item.label}
              type="button"
              onClick={() => setEventType(item.prefix)}
              className={`${eventType === item.prefix ? "primary-button" : "secondary-button"} px-3 py-1.5 text-xs`}
            >
              {item.label}
            </button>
          ))}
        </div>
        <label className="relative ml-auto min-w-[14rem] flex-1 sm:max-w-xs">
          <Search className="pointer-events-none absolute left-3 top-2.5 h-4 w-4 text-slate-500" />
          <input
            type="search"
            aria-label="Search audit events"
            placeholder="Search event, message or IP…"
            value={typed}
            onChange={(event) => setTyped(event.target.value)}
            className="field-input pl-9 py-2 text-xs"
          />
        </label>
      </div>

      <article className="panel overflow-hidden">
        <div className="flex items-center justify-between border-b border-slate-800 px-5 py-3 text-xs text-slate-400">
          <span className="inline-flex items-center gap-2 font-medium text-white">
            <ScrollText className="h-4 w-4 text-emerald-400" />
            {rows.length} event{rows.length === 1 ? "" : "s"} matched
          </span>
        </div>

        {loading ? (
          <div className="p-6 text-sm text-slate-500">Loading audit events…</div>
        ) : rows.length === 0 ? (
          <div className="empty-inset m-5 p-8 text-center text-sm text-slate-400">
            No audit events match the active filter.
          </div>
        ) : (
          <Paged rows={rows}>
            {(visible) => (
              <div className="divide-y divide-slate-800">
                {visible.map((item) => {
                  const hasMeta = item.metadata_json && Object.keys(item.metadata_json).length > 0;
                  const open = Boolean(expanded[item.id]);
                  return (
                    <div key={item.id} className="px-5 py-3.5 text-xs">
                      <div className="flex flex-wrap items-start justify-between gap-2">
                        <div className="space-y-1">
                          <div className="flex flex-wrap items-center gap-2">
                            <span className="font-mono font-semibold text-white">{item.event_type}</span>
                            {item.ip_address && <span className="status-pill status-muted">{item.ip_address}</span>}
                            {item.user_id && (
                              <span className="font-mono text-[11px] text-slate-500" title={item.user_id}>
                                user:{item.user_id.slice(0, 8)}
                              </span>
                            )}
                          </div>
                          {item.message && <p className="text-slate-300">{item.message}</p>}
                        </div>
                        <div className="flex items-center gap-3">
                          <span className="numeric text-slate-400">{formatIstTimestamp(item.created_at)}</span>
                          {hasMeta && (
                            <button
                              type="button"
                              onClick={() => setExpanded((prev) => ({ ...prev, [item.id]: !open }))}
                              className="secondary-button px-2 py-1 text-[11px]"
                            >
                              {open ? <ChevronDown className="h-3 w-3" /> : <ChevronRight className="h-3 w-3" />}
                              Details
                            </button>
                          )}
                        </div>
                      </div>
                      {hasMeta && open && (
                        <pre className="mt-2.5 overflow-x-auto rounded-md border border-slate-800 bg-black/25 p-3 font-mono text-[11px] text-slate-300">
                          {JSON.stringify(item.metadata_json, null, 2)}
                        </pre>
                      )}
                    </div>
                  );
                })}
              </div>
            )}
          </Paged>
        )}
      </article>
    </section>
  );
}
