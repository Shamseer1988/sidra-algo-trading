"use client";

import { type ReactNode, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import { Activity, BellRing, Database, Radio, RefreshCw, Wifi } from "lucide-react";

import { api, ApiError, type DataQuality, type DayType, type MarketRegime, type MarketSession, type Overview, type PaperSignal, type SafetyStatus, type ScannerStatus, type TelegramStatus, type TradingControls, type User } from "./api";
import { DeskBanner } from "./layout/desk-banner";
import { TerminalHeader } from "./layout/terminal-header";
import { TerminalSidebar } from "./layout/terminal-sidebar";
import { AuditPanel } from "../features/audit/audit-panel";
import { Dashboard } from "../features/dashboard/dashboard";
import { HistoryWorkspace } from "../features/history/history-workspace";
import { MarketPanel } from "../features/market/market-panel";
import { OrdersWorkspace } from "../features/orders/orders-workspace";
import { SourceToggle } from "../features/orders/source-controls";
import { useOrderSource } from "../features/orders/use-order-source";
import { ReportsWorkspace } from "../features/reports/reports-workspace";
import { RiskCenter } from "../features/risk/risk-center";
import { ScannerPanel } from "../features/scanner/scanner-panel";
import { UniverseWorkspace } from "../features/universe/universe-workspace";
import { SettingsPanel } from "../features/settings/settings-panel";
import { SetupBanner } from "../features/settings/users-panel";
import { SignalsPanel } from "../features/signals/signals-panel";
import { StrategiesPanel } from "../features/strategies/strategies-panel";
import { StrategyBuilder } from "../features/strategies/strategy-builder";
import { SubscriptionsPanel } from "../features/strategies/subscriptions";
import { SwingWorkspace } from "../features/swing/swing-workspace";
import { ResultsCalendarPanel } from "../features/scanner/results-calendar-panel";
import { PortfolioWorkspace } from "../features/portfolio/portfolio-workspace";
import { ResearchLab } from "../features/research/research-lab";
import { SystemHealthPanel } from "../features/system/system-health-panel";
import { WorkspaceTabs } from "./layout/workspace-tabs";
import { deskState, deskVisible } from "../lib/desks";
import { defaultTab, isSettingsAddress, navigationSections, settingsLocation, workspaceMeta, workspaceTabs, type WorkspaceId } from "../lib/navigation";
import { CheckCircle2, XCircle, Info, X } from "lucide-react";

type ToastKind = "success" | "error" | "info";
type Toast = { id: number; text: string; kind: ToastKind };

const ERROR_PATTERN =
  /\b(fail(?:ed|ure)?|error|could ?n[o']t|cannot|can[o']t|unable|unavailable|invalid|denied|rejected|not found|temporarily|no .{1,30} available)\b/i;

function classifyToast(text: string): ToastKind {
  return ERROR_PATTERN.test(text) ? "error" : "success";
}

export function AppShell() {
  const router = useRouter();
  const [active, setActive] = useState<WorkspaceId>("dashboard");
  // The tab within the active workspace. Held here rather than inside each
  // panel so that selecting a workspace from anywhere — the menu, the header,
  // a cross-link — lands on its first tab rather than on whatever was last
  // open in a screen the operator has since left.
  const [tab, setTab] = useState<string | null>(defaultTab("dashboard"));
  // Which records Orders & Positions is showing. Held here because the control
  // that sets it renders on the tab row, which this shell owns, while the panel
  // it controls renders below — one source of truth rather than two that can
  // disagree about whose book is on screen.
  const orderSource = useOrderSource(active === "orders");
  // Reports asks the same question of a different thing: not what is open now,
  // but what a month came to. Its own choice, its own memory.
  const reportSource = useOrderSource(active === "reports", "reports");
  const [menuOpen, setMenuOpen] = useState(false);
  const [collapsed, setCollapsed] = useState(false);
  const [loading, setLoading] = useState(true);
  const hashSyncedRef = useRef(false);
  useEffect(() => {
    const raw = window.location.hash.replace(/^#/, "");
    if (raw) {
      const [rawWs, rawTab] = raw.split("/");
      let wsPart: string | undefined = rawWs;
      let tabPart: string | undefined = rawTab;
      // Preserve deep-links from pre-consolidation navigation hashes.
      const legacyWorkspaceMap: Record<string, [string, string?]> = {
        oms: ["orders", "orders"],
        shadow: ["reports", "quality"],
        liveGates: ["risk"],
        upstox: ["settings", "connections"],
        firstock: ["settings", "connections"],
        scheduler: ["system"],
      };
      if (wsPart && wsPart in legacyWorkspaceMap) {
        const [mappedWs, mappedTab] = legacyWorkspaceMap[wsPart];
        wsPart = mappedWs;
        if (mappedTab && !tabPart) tabPart = mappedTab;
      } else if (wsPart === "reports" && tabPart === "pnl") {
        tabPart = "calendar";
      } else if (wsPart === "reports" && tabPart === "diagnostics") {
        wsPart = "system";
        tabPart = undefined;
      } else if (wsPart === "strategies" && tabPart === "subscriptions") {
        wsPart = "scanner";
        tabPart = "watchlist";
      } else if (wsPart === "research" && tabPart && ["overview", "datasets", "jobs", "backtesting"].includes(tabPart)) {
        // Stage 3D: seven Research Lab tabs became four.
        tabPart = tabPart === "overview" ? "studies" : tabPart === "backtesting" ? "experiments" : "data";
      } else if (wsPart === "history" && tabPart === "journal") {
        wsPart = "scanner";
        tabPart = "signals";
      }
      if (wsPart && wsPart in workspaceMeta) {
        const nextWs = wsPart as WorkspaceId;
        setActive(nextWs);
        const validTabs = workspaceTabs[nextWs];
        if (tabPart && (validTabs?.some((item) => item.id === tabPart) || (nextWs === "settings" && isSettingsAddress(tabPart)))) {
          setTab(tabPart);
        } else {
          setTab(defaultTab(nextWs));
        }
      }
    }
    hashSyncedRef.current = true;
  }, []);

  useEffect(() => {
    if (!hashSyncedRef.current) return;
    const hash = tab ? `#${active}/${tab}` : `#${active}`;
    if (window.location.hash !== hash) {
      window.history.replaceState(null, "", hash);
    }
  }, [active, tab]);
  const [toasts, setToasts] = useState<Toast[]>([]);

  const dismissToast = useCallback((id: number) => setToasts((current) => current.filter((item) => item.id !== id)), []);
  const setMessage = useCallback(
    (text: string, kind?: ToastKind) => {
      if (!text) return;
      const id = Date.now() + Math.random();
      setToasts((current) => [...current.slice(-3), { id, text, kind: kind ?? classifyToast(text) }]);
      window.setTimeout(() => dismissToast(id), 5000);
    },
    [dismissToast],
  );
  const [user, setUser] = useState<User | null>(null);
  const [overview, setOverview] = useState<Overview | null>(null);
  const [scanner, setScanner] = useState<ScannerStatus | null>(null);
  const [safety, setSafety] = useState<SafetyStatus | null>(null);
  const [telegram, setTelegram] = useState<TelegramStatus | null>(null);
  const [controls, setControls] = useState<TradingControls | null>(null);
  const [signals, setSignals] = useState<PaperSignal[]>([]);
  const [marketSession, setMarketSession] = useState<MarketSession | null>(null);
  const [dataQuality, setDataQuality] = useState<DataQuality[]>([]);
  const [regime, setRegime] = useState<MarketRegime | null>(null);
  const [dayType, setDayType] = useState<DayType | null>(null);
  const [scannerRevision, setScannerRevision] = useState(0);
  const [glanceRevision, setGlanceRevision] = useState(0);
  const lastEvalBumpRef = useRef(0);
  const signalReloadTimerRef = useRef<number | null>(null);

  const load = useCallback(async () => {
    try {
      const [nextUser, nextOverview, nextScanner, nextSafety, nextTelegram, nextControls, nextSignals] = await Promise.all([api.me(), api.overview(), api.scanner(), api.safety(), api.telegram(), api.controls(), api.signals()]);
      setUser(nextUser); setOverview(nextOverview); setScanner(nextScanner); setSafety(nextSafety); setTelegram(nextTelegram); setControls(nextControls); setSignals(nextSignals);
    } catch (error) {
      if (error instanceof ApiError && error.status === 401) router.replace("/login");
      else setMessage(error instanceof Error ? error.message : "Terminal data is temporarily unavailable");
    } finally { setLoading(false); }
  }, [router, setMessage]);

  const loadMarketState = useCallback(async () => {
    const [sessionResult, qualityResult, regimeResult, dayTypeResult] = await Promise.allSettled([api.marketSession(), api.dataQuality(), api.marketRegime(), api.dayType()]);
    if (sessionResult.status === "fulfilled") setMarketSession(sessionResult.value);
    if (qualityResult.status === "fulfilled") setDataQuality(qualityResult.value);
    if (regimeResult.status === "fulfilled") setRegime(regimeResult.value);
    if (dayTypeResult.status === "fulfilled") setDayType(dayTypeResult.value);
  }, []);

  useEffect(() => { void load(); const interval = window.setInterval(() => void load(), 15000); return () => window.clearInterval(interval); }, [load]);
  // A desk switch saved in Settings reloads the shell at once rather than at the
  // next 15-second poll, so the menu and the banner never contradict the switch.
  useEffect(() => { const reload = () => void load(); window.addEventListener("sidra:controls-saved", reload); return () => window.removeEventListener("sidra:controls-saved", reload); }, [load]);
  // The Monthly portfolio desk's own switch (Monthly portfolio > Live). Read once
  // per sign-in and after a settings save; unknown means off, which renders the
  // banner exactly as before the portfolio desk existed.
  const [portfolioOn, setPortfolioOn] = useState(false);
  const loadPortfolioDesk = useCallback(async () => {
    try { setPortfolioOn(Boolean((await api.portfolioLive()).settings.enabled)); } catch { setPortfolioOn(false); }
  }, []);
  useEffect(() => { if (user) void loadPortfolioDesk(); }, [loadPortfolioDesk, user]);
  useEffect(() => { const reload = () => void loadPortfolioDesk(); window.addEventListener("sidra:controls-saved", reload); return () => window.removeEventListener("sidra:controls-saved", reload); }, [loadPortfolioDesk]);
  const desks = useMemo(() => deskState(controls, portfolioOn), [controls, portfolioOn]);
  // A screen whose desk was just switched off is not left on display.
  useEffect(() => {
    const item = navigationSections.flatMap((section) => section.items).find((entry) => entry.id === active);
    if (item && !deskVisible(item.desk, desks)) { setActive("dashboard"); setTab(defaultTab("dashboard")); }
  }, [active, desks]);
  useEffect(() => { if (user) void loadMarketState(); }, [loadMarketState, user]);
  useEffect(() => {
    if (!user) return;
    const protocol = window.location.protocol === "https:" ? "wss" : "ws";
    const socket = new WebSocket(`${protocol}://${window.location.host}/api/v1/events/scanner`);
    socket.onmessage = (event) => {
      try {
        const payload = JSON.parse(event.data) as { type?: string };
        if (payload.type === "paper_signal") {
          setScannerRevision((value) => value + 1);
          // Debounce full shell reloads on burst signals so multiple stocks signalling in one minute collapse cleanly.
          if (signalReloadTimerRef.current !== null) window.clearTimeout(signalReloadTimerRef.current);
          signalReloadTimerRef.current = window.setTimeout(() => {
            signalReloadTimerRef.current = null;
            void load();
          }, 750);
        } else if (payload.type === "scanner_evaluation") {
          // Throttle evaluation table refresh to at most once every 5s and never trigger a 7-endpoint shell reload storm.
          const now = Date.now();
          if (now - lastEvalBumpRef.current >= 5000) {
            lastEvalBumpRef.current = now;
            setScannerRevision((value) => value + 1);
          }
        }
      } catch {
        /* polling remains the safe fallback */
      }
    };
    return () => {
      if (signalReloadTimerRef.current !== null) {
        window.clearTimeout(signalReloadTimerRef.current);
        signalReloadTimerRef.current = null;
      }
      socket.close();
    };
  }, [load, user]);

  const canOperate = user?.role === "ADMIN" || user?.role === "TRADER";
  const isAdmin = user?.role === "ADMIN";
  const services = useMemo(() => overview && scanner ? [
    ["Application API", overview.api, Wifi], ["PostgreSQL", overview.database, Database], ["Redis", overview.redis, Activity], ["Scanner", { status: scanner.status, detail: scanner.detail }, Radio], ["Market data", overview.market_data, Radio], ["Firstock", overview.firstock, Radio], ["Telegram", overview.telegram, BellRing],
  ] as const : [], [overview, scanner]);

  const selectWorkspace = (workspace: WorkspaceId) => {
    setActive(workspace);
    setTab(defaultTab(workspace));
    setMenuOpen(false);
    if (workspace === "scanner") void loadMarketState();
  };
  async function scannerAction(action: "start" | "stop") { try { setScanner(action === "start" ? await api.startScanner() : await api.stopScanner()); setMessage(`Scanner ${action === "start" ? "start requested" : "stopped"}.`); void load(); } catch (error) { setMessage(error instanceof Error ? error.message : "Scanner control failed"); } }
  // The emergency-stop and paper-tracking handlers lived here and were passed
  // down to three separate cards. TradingCard owns both actions now, next to
  // the status that says whether either is the thing in the way.
  async function telegramAction() { try { setTelegram(await api.testTelegram()); setMessage("Telegram test alert sent."); } catch (error) { setMessage(error instanceof Error ? error.message : "Telegram test failed"); } }
  // Registering tells Telegram both the URL and the secret it must send back. A
  // secret rotated in .env without re-registering leaves every inbound update
  // rejected with 401, which under TELEGRAM_APPROVAL blocks orders silently.
  async function registerTelegramWebhook() { try { setTelegram(await api.registerTelegramWebhook()); setMessage("Telegram webhook registered. Inbound approvals now use the current secret."); } catch (error) { setMessage(error instanceof Error ? error.message : "Telegram webhook registration failed"); } }
  async function signOut() { await api.logout(); router.replace("/login"); router.refresh(); }

  if (loading) return <main className="grid min-h-screen place-items-center bg-terminal-950 text-sm text-slate-400"><RefreshCw className="mr-2 h-4 w-4 animate-spin" />Loading protected terminal…</main>;
  if (!user || !overview || !scanner || !safety || !telegram || !controls) return null;

  const refreshAll = () => { void load(); void loadMarketState(); };
  const tabs = workspaceTabs[active];
  const showing = tab ?? defaultTab(active);
  // Settings sections are addressed by their old tab ids; the strip highlights the guided tab that holds them.
  const highlighted = (active === "settings" && showing ? settingsLocation(showing).tab : showing) ?? "";

  let content: ReactNode;
  switch (active) {
    case "dashboard":
      content = <Dashboard services={services} scanner={scanner} safety={safety} signals={signals} canOperate={Boolean(canOperate)} onStart={() => void scannerAction("start")} onStop={() => void scannerAction("stop")} onRefresh={() => { setGlanceRevision((value) => value + 1); refreshAll(); }} onOpenOrders={() => { orderSource.setSource("paper"); selectWorkspace("orders"); setTab("positions"); }} onOpenHistory={() => selectWorkspace("history")} onOpenReports={() => { selectWorkspace("reports"); setTab("strategies"); }} onOpenPortfolio={() => selectWorkspace("portfolio")} revision={glanceRevision} controls={controls} intraday={desks.intraday} />;
      break;
    case "strategies":
      content = showing === "builder" ? <StrategyBuilder isAdmin={Boolean(isAdmin)} onMessage={setMessage} onOpenControlCenter={() => setTab("control")} onOpenPortfolio={() => selectWorkspace("portfolio")} /> : <StrategiesPanel isAdmin={Boolean(isAdmin)} onMessage={setMessage} onOpenBuilder={() => setTab("builder")} onOpenPortfolio={() => selectWorkspace("portfolio")} />;
      break;
    case "scanner":
      content =
        showing === "watchlist" ? <SubscriptionsPanel isAdmin={Boolean(isAdmin)} onMessage={setMessage} />
        : showing === "universe" ? <UniverseWorkspace canOperate={Boolean(canOperate)} onMessage={setMessage} />
        : showing === "signals" ? <SignalsPanel signals={signals} />
        : showing === "results" ? <ResultsCalendarPanel isAdmin={Boolean(isAdmin)} onMessage={setMessage} />
        : showing === "market" ? <MarketPanel session={marketSession} quality={dataQuality} overview={overview} scanner={scanner} regime={regime} dayType={dayType} onRefresh={refreshAll} />
        : <ScannerPanel scanner={scanner} safety={safety} dataQuality={dataQuality} refreshKey={scannerRevision} canOperate={Boolean(canOperate)} onStart={() => void scannerAction("start")} onStop={() => void scannerAction("stop")} onRefresh={refreshAll} />;
      break;
    case "orders":
      content = <OrdersWorkspace view={showing === "positions" ? "positions" : "orders"} source={orderSource} onOpenHistory={() => selectWorkspace("history")} />;
      break;
    case "history":
      content = <HistoryWorkspace canOperate={Boolean(canOperate)} safety={safety} onMessage={setMessage} />;
      break;
    case "reports":
      content = <ReportsWorkspace tab={showing ?? "calendar"} onMessage={setMessage} source={reportSource} />;
      break;
    case "risk":
      content = <RiskCenter safety={safety} isAdmin={Boolean(isAdmin)} onMessage={setMessage} />;
      break;
    case "settings":
      content = <SettingsPanel tab={showing ?? "setup"} isAdmin={Boolean(isAdmin)} onMessage={setMessage} onNavigate={selectWorkspace} telegram={telegram} onTelegram={() => void telegramAction()} onRegisterWebhook={() => void registerTelegramWebhook()} desks={desks} onOpen={(workspace, next) => { selectWorkspace(workspace as WorkspaceId); if (next) setTab(next); }} />;
      break;
    case "swing":
      content = <SwingWorkspace tab={showing ?? "portfolio"} isAdmin={Boolean(isAdmin)} onMessage={setMessage} />;
      break;
    case "portfolio":
      content = <PortfolioWorkspace tab={showing ?? "overview"} isAdmin={Boolean(isAdmin)} onMessage={setMessage} />;
      break;
    case "research":
      content = <ResearchLab tab={showing ?? "studies"} isAdmin={Boolean(isAdmin)} onMessage={setMessage} />;
      break;
    case "system":
      content = <SystemHealthPanel overview={overview} scanner={scanner} onMessage={setMessage} />;
      break;
    case "audit":
      content = <AuditPanel isAdmin={Boolean(isAdmin)} onMessage={setMessage} />;
      break;
  }

  return <main className="min-h-screen bg-terminal-950 text-slate-200"><TerminalSidebar active={active} collapsed={collapsed} menuOpen={menuOpen} user={user} desks={desks} onSelect={selectWorkspace} onToggle={() => setCollapsed((value) => !value)} onSignOut={() => void signOut()} /><div className={`min-h-screen transition-[padding] duration-200 ${collapsed ? "lg:pl-[76px]" : "lg:pl-64"}`}><TerminalHeader active={active} overview={overview} scanner={scanner} safety={safety} user={user} onOpenNavigation={() => setMenuOpen((value) => !value)} onOpenControls={() => selectWorkspace("risk")} /><div className="mx-auto max-w-[1600px] p-4 sm:p-6"><DeskBanner state={desks} onOpenSettings={() => { setActive("settings"); setTab("general"); setMenuOpen(false); }} /><SetupBanner isAdmin={Boolean(isAdmin)} onOpen={() => { setActive("settings"); setTab("setup"); setMenuOpen(false); }} />{tabs && showing && <WorkspaceTabs tabs={tabs} active={highlighted} onSelect={setTab} actions={active === "orders" ? <SourceToggle source={orderSource.source} setSource={orderSource.setSource} /> : active === "reports" && showing !== "strategies" && showing !== "quality" ? <SourceToggle source={reportSource.source} setSource={reportSource.setSource} /> : null} />}{content}</div></div><Toaster toasts={toasts} onDismiss={dismissToast} /></main>;
}

function Toaster({ toasts, onDismiss }: { toasts: Toast[]; onDismiss: (id: number) => void }) {
  const icons = { success: CheckCircle2, error: XCircle, info: Info } as const;
  return (
    <div className="toast-stack" role="status" aria-live="polite">
      {toasts.map((toast) => {
        const Icon = icons[toast.kind];
        return (
          <div key={toast.id} className={`toast toast--${toast.kind}`}>
            <Icon className="h-4 w-4 shrink-0" />
            <span className="flex-1">{toast.text}</span>
            <button aria-label="Dismiss" onClick={() => onDismiss(toast.id)} className="shrink-0 opacity-70 hover:opacity-100">
              <X className="h-3.5 w-3.5" />
            </button>
          </div>
        );
      })}
    </div>
  );
}
