import { ChartPie, FlaskConical, Hand, House, Settings2, ShieldCheck, TrendingUp, Waves, type LucideIcon } from "lucide-react";

/**
 * The screens, and where each one sits.
 *
 * A screen is a workspace and a tab, and its address is `#workspace/tab`. The
 * menu is a separate map over those screens (`areas`, below): one area for each
 * desk, holding that desk's dashboard, reports and settings. Moving a screen in
 * the menu therefore never breaks a link to it.
 */
export type WorkspaceId =
  | "dashboard"
  | "intraday"
  | "portfolio"
  | "strategies"
  | "scanner"
  | "orders"
  | "history"
  | "reports"
  | "risk"
  | "research"
  | "swing"
  | "manual"
  | "settings"
  | "diagnostics"
  | "system"
  | "audit";

export type WorkspaceTab = { id: string; label: string };

/** Every workspace, for telling a real address from an old or mistyped one. */
const WORKSPACES: readonly WorkspaceId[] = [
  "dashboard", "intraday", "portfolio", "strategies", "scanner", "orders", "history", "reports",
  "risk", "research", "swing", "manual", "settings", "diagnostics", "system", "audit",
];

export const isWorkspace = (raw: string): raw is WorkspaceId => (WORKSPACES as readonly string[]).includes(raw);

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
    { id: "report", label: "Performance" },
    { id: "books", label: "Books" },
    { id: "preview", label: "If the month ended today" },
    { id: "history", label: "Months" },
    { id: "live", label: "Live (real money)" },
    { id: "sleeves", label: "Sleeve planner" },
    { id: "backtest", label: "Backtest" },
    { id: "settings", label: "Settings" },
  ],
  manual: [
    { id: "today", label: "Today" },
    { id: "ideas", label: "Ideas" },
    { id: "watchlist", label: "Watchlist" },
    { id: "holdings", label: "Holdings" },
    { id: "orders", label: "Orders" },
    { id: "scorecard", label: "Scorecard" },
    { id: "data", label: "Data" },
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

// --- The menu -----------------------------------------------------------------

export type AreaId = "home" | "intraday" | "swing" | "portfolio" | "manual" | "research" | "settings" | "admin";
/** One screen as the menu names it. */
export type AreaView = { label: string; workspace: WorkspaceId; tab: string | null };
/** A tab of an area. With more than one view it shows a second, smaller strip. */
export type AreaTab = { id: string; label: string; views: AreaView[] };
export type Area = { id: AreaId; label: string; icon: LucideIcon; tabs: AreaTab[] };

const one = (id: string, label: string, workspace: WorkspaceId, tab: string | null): AreaTab => ({ id, label, views: [{ label, workspace, tab }] });
const several = (id: string, label: string, ...views: [string, WorkspaceId, string | null][]): AreaTab => ({
  id,
  label,
  views: views.map(([name, workspace, tab]) => ({ label: name, workspace, tab })),
});

export const areas: Area[] = [
  { id: "home", label: "Home", icon: House, tabs: [one("today", "Today", "dashboard", null)] },
  {
    id: "intraday",
    label: "Intraday",
    icon: TrendingUp,
    tabs: [
      one("dashboard", "Dashboard", "intraday", null),
      several(
        "scanner",
        "Scanner",
        ["Live scan", "scanner", "scanner"],
        ["Watchlist", "scanner", "watchlist"],
        ["Universe", "scanner", "universe"],
        ["Signals", "scanner", "signals"],
        ["Market", "scanner", "market"],
        ["Results calendar", "scanner", "results"],
      ),
      several("strategies", "Strategies", ["Control center", "strategies", "control"], ["Builder", "strategies", "builder"]),
      several("orders", "Orders", ["Order book", "orders", "orders"], ["Positions", "orders", "positions"]),
      several(
        "reports",
        "Reports",
        ["Performance & calendar", "reports", "calendar"],
        ["All trades", "history", "trades"],
        ["By strategy", "reports", "strategies"],
        ["Execution quality", "reports", "quality"],
      ),
      one("risk", "Risk", "risk", null),
      one("settings", "Settings", "settings", "intraday"),
    ],
  },
  {
    id: "swing",
    label: "Swing",
    icon: Waves,
    tabs: [
      one("dashboard", "Dashboard", "swing", "portfolio"),
      one("plan", "Tomorrow's plan", "swing", "plan"),
      one("live", "Live desk", "swing", "live"),
      one("reports", "Reports", "swing", "history"),
      several("backtest", "Backtest", ["Run a backtest", "swing", "backtest"], ["Data & events", "swing", "data"]),
      one("settings", "Settings", "settings", "swing"),
    ],
  },
  {
    id: "portfolio",
    label: "Portfolio",
    icon: ChartPie,
    tabs: [
      one("dashboard", "Dashboard", "portfolio", "overview"),
      one("plan", "Month plan", "portfolio", "live"),
      one("books", "Books", "portfolio", "books"),
      several("reports", "Reports", ["Performance", "portfolio", "report"], ["Months", "portfolio", "history"], ["If the month ended today", "portfolio", "preview"]),
      several("research", "Research", ["Sleeve planner", "portfolio", "sleeves"], ["Backtest", "portfolio", "backtest"]),
      one("settings", "Settings", "portfolio", "settings"),
    ],
  },
  {
    id: "manual",
    label: "Manual",
    icon: Hand,
    tabs: (workspaceTabs.manual ?? []).map((tab) => one(tab.id, tab.label, "manual", tab.id)),
  },
  {
    id: "research",
    label: "Research",
    icon: FlaskConical,
    tabs: (workspaceTabs.research ?? []).map((tab) => one(tab.id, tab.label, "research", tab.id)),
  },
  {
    id: "settings",
    label: "Settings",
    icon: Settings2,
    tabs: (workspaceTabs.settings ?? []).map((tab) => one(tab.id, tab.label, "settings", tab.id)),
  },
  {
    id: "admin",
    label: "Admin",
    icon: ShieldCheck,
    tabs: [one("system", "System health", "system", null), one("diagnostics", "Diagnostics", "diagnostics", null), one("audit", "Audit log", "audit", null)],
  },
];

/** The five areas in daily use: the top of the sidebar, and the phone's footer. */
export const mainAreas = areas.slice(0, 5);
export const otherAreas = areas.slice(5);

export type Place = { area: Area; tab: AreaTab; view: AreaView };

/** Where in the menu a screen sits. */
export function placeOf(workspace: WorkspaceId, tab: string | null): Place {
  // A desk's own settings live with the desk; every other settings address is
  // one of the guided tabs, or a section inside one.
  const wanted = workspace === "settings" && tab !== "intraday" && tab !== "swing" ? settingsLocation(tab).tab : tab;
  for (const area of areas) {
    for (const entry of area.tabs) {
      const view = entry.views.find((item) => item.workspace === workspace && (item.tab === null || item.tab === wanted));
      if (view) return { area, tab: entry, view };
    }
  }
  return { area: areas[0], tab: areas[0].tabs[0], view: areas[0].tabs[0].views[0] };
}
