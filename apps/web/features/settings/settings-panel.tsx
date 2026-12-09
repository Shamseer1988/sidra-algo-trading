"use client";

import { useCallback, useEffect, useState } from "react";

import { api, type BrokerControls, type TelegramStatus, type UserSession } from "../../components/api";
import { AlertsPanel } from "../controls/control-panel";
import { settingsLocation, settingsSections } from "../../lib/navigation";
import { formatIstTimestamp } from "../../lib/formatting";
import type { DeskState } from "../../lib/desks";
import { ChargesForm } from "./charges-form";
import { ConnectionsForm } from "./connections-form";
import { DataHub, RevisionsPanel } from "./data-hub";
import { SwingSettingsForm } from "./swing-settings-form";
import { GeneralSettingsForm, TradingControlsForm } from "./trading-controls-form";
import { SetupChecklist, UsersPanel } from "./users-panel";

/**
 * Settings, one tab at a time.
 *
 * Everything below used to be one scroll: twenty-one trading controls, eight
 * indicator periods, the feed selector and the session list, stacked. Finding
 * the daily loss stop meant scrolling past the market-data buttons. The tabs
 * hold the same panels, addressed rather than hunted for.
 *
 * `tab` comes from the shell so the menu, the tab strip and the page cannot
 * disagree about which one is showing.
 */
/** What each tab is, in one line, so the page is never a heading-less form. */
const TAB_COPY: Record<string, { title: string; copy: string }> = {
  general: {
    title: "Desks & Trading",
    copy: "What both desks share: which desks trade, where live orders go, and a short read of each desk's own settings.",
  },
  intraday: {
    title: "Desks & Trading › Intraday",
    copy: "Capital, risk, daily limits, the trading window, order entry, signals and indicator periods. Hover the (i) beside any setting for what it does and when a change applies.",
  },
  swing: {
    title: "Desks & Trading › Swing",
    copy: "The swing desk's capital and limits.",
  },
  connections: {
    title: "Brokers & Data Hub › Connections",
    copy: "Your broker accounts and Telegram bot. Secrets are stored encrypted and never shown again once saved; leaving a box empty keeps what is there.",
  },
  data: {
    title: "Brokers & Data Hub › Market data feed",
    copy: "Which connector supplies completed candles to the scanner.",
  },
  hub: {
    title: "Brokers & Data Hub › Data Hub",
    copy: "Every data set the desks and the research lab read: candle coverage and backfills, corporate actions, NSE results, the NSE holiday calendar and the Parquet lake.",
  },
  charges: {
    title: "Charges & Rate Cards",
    copy: "What a trade costs: brokerage, taxes and fees, one rate card per desk. Paper fills, backtests and reports charge these figures; orders and live limits never read them. Check them against a contract note.",
  },
  alerts: {
    title: "Notifications & Approvals",
    copy: "Where this system tells you what it did. Alerts are outbound only; the inbound controls are what let you answer an approval request from your phone.",
  },
  security: {
    title: "Account, Access & Backups › My sessions",
    copy: "Every signed-in browser, and the ability to end any of them.",
  },
  users: {
    title: "Account, Access & Backups › Users",
    copy: "Who can open this app and what each person may do. Every change is recorded in the audit log.",
  },
  revisions: {
    title: "Account, Access & Backups › Backups & revisions",
    copy: "Every saved change to the trading settings, and a JSON export of the current values to keep alongside the database backup.",
  },
  setup: {
    title: "Setup & Status",
    copy: "What this app needs before it can trade, in order. Each step opens the screen that does it.",
  },
};

/** Sections inside a guided tab. Buttons, not tabs: the tab strip above is the only tablist. */
function SectionStrip({ tab, active, desks, onSelect }: { tab: string; active: string | null; desks: DeskState; onSelect: (id: string) => void }) {
  // A desk that is off has nothing to set. Its section stays while it is the one open.
  const sections = settingsSections[tab]?.filter((item) => item.id !== "swing" || desks.swing || active === "swing");
  if (!sections) return null;
  return (
    <div className="mt-4 flex flex-wrap gap-2" data-testid="settings-sections">
      {sections.map((item) => (
        <button
          key={item.id}
          aria-pressed={active === item.id}
          onClick={() => onSelect(item.id)}
          className={`secondary-button px-3 py-1.5 text-xs ${active === item.id ? "border-sky-400/60 text-sky-200" : ""}`}
        >
          {item.label}
        </button>
      ))}
    </div>
  );
}

export function SettingsPanel({
  tab,
  isAdmin,
  onMessage,
  telegram,
  onTelegram,
  onRegisterWebhook,
  desks = { intraday: true, swing: false, portfolio: false },
  onOpen,
}: {
  tab: string;
  isAdmin: boolean;
  onMessage: (message: string) => void;
  telegram: TelegramStatus;
  onTelegram: () => void;
  onRegisterWebhook: () => void;
  desks?: DeskState;
  onOpen?: (workspace: string, tab: string | null) => void;
}) {
  // Old addresses (general, connections, users...) are sections now and still land on the same form.
  const location = settingsLocation(tab);
  const current = location.section ?? location.tab;
  const meta = TAB_COPY[current] ?? TAB_COPY.setup;
  return (
    <section>
      <div className="page-toolbar">
        <div>
          <p className="eyebrow">Configuration</p>
          <h2 className="page-title">{meta.title}</h2>
          <p className="page-copy">{meta.copy}</p>
        </div>
      </div>
      <SectionStrip tab={location.tab} active={location.section} desks={desks} onSelect={(id) => onOpen?.("settings", id)} />

      {current === "intraday" ? (
        <TradingControlsForm isAdmin={isAdmin} onMessage={onMessage} />
      ) : current === "swing" ? (
        <SwingSettingsForm isAdmin={isAdmin} onMessage={onMessage} />
      ) : current === "connections" ? (
        <ConnectionsForm isAdmin={isAdmin} onMessage={onMessage} />
      ) : current === "data" ? (
        <MarketDataFeedSelector isAdmin={isAdmin} onMessage={onMessage} onOpenConnections={onOpen ? () => onOpen("settings", "connections") : undefined} />
      ) : current === "hub" ? (
        <DataHub isAdmin={isAdmin} onMessage={onMessage} />
      ) : current === "charges" ? (
        <ChargesForm isAdmin={isAdmin} desks={desks} onMessage={onMessage} />
      ) : current === "alerts" ? (
        <AlertsPanel telegram={telegram} isAdmin={isAdmin} onTelegram={onTelegram} onRegisterWebhook={onRegisterWebhook} />
      ) : current === "users" ? (
        <UsersPanel isAdmin={isAdmin} onMessage={onMessage} />
      ) : current === "security" ? (
        <SecurityPanel isAdmin={isAdmin} onMessage={onMessage} />
      ) : current === "revisions" ? (
        <RevisionsPanel onMessage={onMessage} />
      ) : current === "setup" ? (
        <SetupChecklist onMessage={onMessage} onOpen={onOpen} />
      ) : (
        <GeneralSettingsForm isAdmin={isAdmin} onMessage={onMessage} onOpenTab={onOpen ? (next) => onOpen("settings", next) : undefined} />
      )}
    </section>
  );
}

export function MarketDataFeedSelector({
  isAdmin,
  onMessage,
  onOpenConnections,
}: {
  isAdmin: boolean;
  onMessage: (message: string) => void;
  onOpenConnections?: () => void;
}) {
  const [controls, setControls] = useState<BrokerControls | null>(null);

  useEffect(() => {
    void api
      .brokerControls()
      .then(setControls)
      .catch((error: unknown) =>
        onMessage(error instanceof Error ? error.message : "Could not load market-data settings"),
      );
  }, [onMessage]);

  async function select(provider: "UPSTOX" | "FIRSTOCK" | "NONE") {
    if (!controls || !isAdmin) return;
    const next = {
      upstox_paper_enabled: provider === "UPSTOX",
      firstock_feed_enabled: provider === "FIRSTOCK",
    };
    try {
      setControls(await api.updateBrokerControls(next));
      onMessage(
        `Selected ${provider === "NONE" ? "no market-data connector" : `${provider} market data`}.`,
      );
    } catch (error) {
      onMessage(error instanceof Error ? error.message : "Could not save market-data settings");
    }
  }

  const active = !controls
    ? "Loading…"
    : controls.upstox_paper_enabled
    ? "Upstox PAPER"
    : controls.firstock_feed_enabled
    ? "Firstock feed"
    : "Disabled";

  return (
    <article className="panel mt-6 max-w-5xl p-5 sm:p-7">
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 border-b border-slate-200 dark:border-slate-800 pb-4">
        <div>
          <p className="eyebrow">Market Data Ingestion</p>
          <h3 className="text-base font-semibold text-slate-900 dark:text-white">
            Primary Feed Connector:{" "}
            <span className="text-emerald-500 dark:text-emerald-400">{active}</span>
          </h3>
          <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">
            Select the active market-data source for completed candles and scanner evaluations.
          </p>
        </div>
      </div>

      <div className="mt-5 grid gap-3 sm:grid-cols-3">
        <button
          disabled={!isAdmin || !controls}
          onClick={() => void select("UPSTOX")}
          className={`secondary-button justify-center ${
            controls?.upstox_paper_enabled
              ? "border-emerald-500 bg-emerald-500/10 text-emerald-600 dark:text-emerald-300 font-semibold"
              : ""
          }`}
        >
          {controls?.upstox_paper_enabled ? "✓ Upstox PAPER (Active)" : "Use Upstox PAPER"}
        </button>

        <button
          disabled={!isAdmin || !controls}
          onClick={() => void select("FIRSTOCK")}
          className={`secondary-button justify-center ${
            controls?.firstock_feed_enabled
              ? "border-emerald-500 bg-emerald-500/10 text-emerald-600 dark:text-emerald-300 font-semibold"
              : ""
          }`}
        >
          {controls?.firstock_feed_enabled ? "✓ Firstock Feed (Active)" : "Use Firstock feed"}
        </button>

        <button
          disabled={!isAdmin || !controls}
          onClick={() => void select("NONE")}
          className="secondary-button justify-center"
        >
          Disable both
        </button>
      </div>

      <div className="mt-5 flex flex-wrap items-center gap-3 pt-4 border-t border-slate-200 dark:border-slate-800 text-xs text-slate-500 dark:text-slate-400">
        <span>Manage credentials, OAuth tokens, and connection health:</span>
        {onOpenConnections && (
          <button
            onClick={onOpenConnections}
            className="text-emerald-600 dark:text-emerald-400 font-medium hover:underline inline-flex items-center gap-1"
          >
            Open Settings › Connections →
          </button>
        )}
      </div>
    </article>
  );
}

// Backward-compatibility alias
export const BrokerSettingsCard = MarketDataFeedSelector;

export function SecurityPanel({ onMessage }: { isAdmin?: boolean; onMessage: (message: string) => void; auditOnly?: boolean }) {
  const [sessions, setSessions] = useState<UserSession[]>([]);
  const load = useCallback(() => {
    void api.sessions().then(setSessions).catch((error: unknown) => onMessage(error instanceof Error ? error.message : "Could not load sessions"));
  }, [onMessage]);
  useEffect(() => {
    load();
  }, [load]);
  async function revoke(id: string) {
    try {
      await api.revokeSession(id);
      setSessions((current) => current.filter((item) => item.id !== id));
      onMessage("Session revoked.");
    } catch (error) {
      onMessage(error instanceof Error ? error.message : "Could not revoke session");
    }
  }
  return (
    <section className="mt-6 max-w-4xl">
      <article className="panel p-5 sm:p-7">
        <p className="eyebrow">Session management</p>
        <h3 className="mt-1 text-lg font-semibold text-white">Active sessions</h3>
        <div className="mt-5 space-y-3">
          {sessions.length ? (
            sessions.map((item) => (
              <div key={item.id} className="glass-inset rounded-md p-3 text-xs text-slate-400">
                <p className="truncate text-slate-200">{item.user_agent || "Unknown device"}</p>
                <p className="mt-1">
                  {item.ip_address || "Unknown IP"} · expires {formatIstTimestamp(item.expires_at)}
                </p>
                <button onClick={() => void revoke(item.id)} className="mt-3 text-rose-300 hover:text-rose-200">
                  Revoke session
                </button>
              </div>
            ))
          ) : (
            <p className="text-sm text-slate-500">No active sessions found.</p>
          )}
        </div>
      </article>
    </section>
  );
}
