import {
  Activity,
  BriefcaseBusiness,
  CalendarRange,
  DatabaseZap,
  FileBarChart,
  FlaskConical,
  Layers,
  PieChart,
  RadioTower,
  ScrollText,
  Settings2,
  ShieldAlert,
  SlidersHorizontal,
  Stethoscope,
  type LucideIcon,
} from "lucide-react";

import type { Desk } from "./desks";

/**
 * Clean workspace map (consolidated from 19 legacy workspaces down to 10+1).
 *
 * Removing redundant admin/duplicate consoles here only changes UI navigation:
 * server-side services, readiness gates, protective stops, and APScheduler
 * jobs keep enforcing independently.
 */
export type WorkspaceId =
  | "dashboard"
  | "portfolio"
  | "strategies"
  | "scanner"
  | "orders"
  | "history"
  | "reports"
  | "risk"
  | "research"
  | "swing"
  | "settings"
  | "diagnostics"
  | "system"
  | "audit";

export type NavigationItem = { id: WorkspaceId; label: string; icon: LucideIcon; desk?: Desk };
export type NavigationSection = { label: string; items: NavigationItem[]; collapsible?: boolean };

export const navigationSections: NavigationSection[] = [
  {
    label: "Trading & Portfolio",
    items: [
      { id: "dashboard", label: "Dashboard", icon: Activity },
      { id: "portfolio", label: "Monthly portfolio", icon: PieChart },
      { id: "strategies", label: "Strategies", icon: SlidersHorizontal },
      { id: "scanner", label: "Scanner & Universe", icon: RadioTower, desk: "intraday" },
      { id: "orders", label: "Orders & Positions", icon: BriefcaseBusiness },
      { id: "history", label: "History", icon: CalendarRange },
      { id: "reports", label: "Reports", icon: FileBarChart },
      { id: "risk", label: "Risk", icon: ShieldAlert },
    ],
  },
  {
    label: "Research & Desks",
    items: [
      { id: "research", label: "Research Lab", icon: FlaskConical },
      { id: "swing", label: "Swing desk", icon: Layers, desk: "swing" },
    ],
  },
  {
    label: "Configuration",
    items: [{ id: "settings", label: "Settings", icon: Settings2 }],
  },
  {
    label: "Admin & diagnostics",
    collapsible: true,
    items: [
      { id: "diagnostics", label: "Diagnostics", icon: Stethoscope },
      { id: "system", label: "System health", icon: DatabaseZap },
      { id: "audit", label: "Audit log", icon: ScrollText },
    ],
  },
];

export const workspaceMeta: Record<WorkspaceId, { eyebrow: string; title: string }> = {
  dashboard: { eyebrow: "Operations overview", title: "Dashboard" },
  portfolio: { eyebrow: "Monthly rules-based portfolio vs NIFTY", title: "Monthly portfolio" },
  strategies: { eyebrow: "Strategy control", title: "Strategies" },
  scanner: { eyebrow: "What we are watching today", title: "Scanner & Universe" },
  orders: { eyebrow: "Execution workspace", title: "Orders & Positions" },
  history: { eyebrow: "Trading record", title: "History" },
  reports: { eyebrow: "What the record adds up to", title: "Reports" },
  risk: { eyebrow: "Safety & live gates", title: "Risk" },
  research: { eyebrow: "Evidence before money", title: "Research Lab" },
  swing: { eyebrow: "Daily trades held 3-12 days — paper only, no real orders", title: "Swing desk" },
  settings: { eyebrow: "Configuration", title: "Settings" },
  diagnostics: { eyebrow: "Read-only checks", title: "Diagnostics" },
  system: { eyebrow: "Infrastructure & live jobs", title: "System health" },
  audit: { eyebrow: "Security & operations", title: "Audit log" },
};

export type WorkspaceTab = { id: string; label: string };

export const workspaceTabs: Partial<Record<WorkspaceId, WorkspaceTab[]>> = {
  strategies: [
    { id: "control", label: "Control center" },
    { id: "builder", label: "Builder" },
  ],
  scanner: [
    { id: "scanner", label: "Scanner" },
    { id: "watchlist", label: "Watchlist" },
    { id: "universe", label: "Universe" },
    { id: "signals", label: "Signals" },
    { id: "market", label: "Market" },
    { id: "results", label: "Results calendar" },
  ],
  orders: [
    { id: "orders", label: "Orders" },
    { id: "positions", label: "Positions" },
  ],
  history: [{ id: "trades", label: "Trades" }],
  reports: [
    { id: "calendar", label: "Performance & calendar" },
    { id: "strategies", label: "By strategy" },
    { id: "quality", label: "Execution quality" },
  ],
  research: [
    { id: "studies", label: "Studies" },
    { id: "forward", label: "Forward tests" },
    { id: "experiments", label: "Experiments" },
    { id: "data", label: "Data & jobs" },
  ],
  swing: [
    { id: "portfolio", label: "Portfolio" },
    { id: "plan", label: "Tomorrow's plan" },
    { id: "live", label: "Live desk" },
    { id: "history", label: "History" },
    { id: "backtest", label: "Backtest" },
    { id: "data", label: "Data & events" },
  ],
  portfolio: [
    { id: "overview", label: "Overview" },
    { id: "books", label: "Books" },
    { id: "preview", label: "If the month ended today" },
    { id: "history", label: "Months" },
    { id: "live", label: "Live (real money)" },
    { id: "sleeves", label: "Sleeve planner" },
    { id: "backtest", label: "Backtest" },
    { id: "settings", label: "Settings" },
  ],
  settings: [
    { id: "setup", label: "Setup & Status" },
    { id: "desks", label: "Desks & Trading" },
    { id: "brokers", label: "Brokers & Data Hub" },
    { id: "alerts", label: "Notifications & Approvals" },
    { id: "charges", label: "Charges & Rate Cards" },
    { id: "account", label: "Account, Access & Backups" },
  ],
};

/**
 * Settings has six guided tabs; three of them hold sections. A section id is the
 * old tab id (``connections``, ``intraday``, ``users``...), so every deep link
 * and every ``setTab("general")`` written before the regrouping still lands on
 * the same form.
 */
export const settingsSections: Record<string, WorkspaceTab[]> = {
  desks: [
    { id: "general", label: "Desks" },
    { id: "intraday", label: "Intraday trading" },
    { id: "swing", label: "Swing trading" },
  ],
  brokers: [
    { id: "connections", label: "Connections" },
    { id: "data", label: "Market data feed" },
    { id: "hub", label: "Data Hub" },
  ],
  account: [
    { id: "users", label: "Users" },
    { id: "security", label: "My sessions" },
    { id: "revisions", label: "Backups & revisions" },
  ],
};

const SETTINGS_ALIASES: Record<string, string> = { trading: "general", indicators: "intraday" };

/** Where a settings address points: the tab to highlight and the section inside it. */
export function settingsLocation(raw: string | null | undefined): { tab: string; section: string | null } {
  const id = SETTINGS_ALIASES[raw ?? ""] ?? raw ?? "setup";
  if (workspaceTabs.settings?.some((item) => item.id === id)) {
    return { tab: id, section: settingsSections[id]?.[0]?.id ?? null };
  }
  for (const [tab, sections] of Object.entries(settingsSections)) {
    if (sections.some((item) => item.id === id)) return { tab, section: id };
  }
  return { tab: "setup", section: null };
}

/** True for any settings address the shell should accept: a tab, a section, or an old alias. */
export function isSettingsAddress(raw: string): boolean {
  return settingsLocation(raw).tab !== "setup" || raw === "setup";
}

export function defaultTab(workspace: WorkspaceId): string | null {
  return workspaceTabs[workspace]?.[0]?.id ?? null;
}
