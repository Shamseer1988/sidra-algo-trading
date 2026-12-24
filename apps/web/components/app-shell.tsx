"use client";

import { type ReactNode, useCallback, useEffect, useMemo, useRef, useState } from "react";
import dynamic from "next/dynamic";
import { useRouter } from "next/navigation";
import { Activity, BellRing, Database, Radio, RefreshCw, Wifi } from "lucide-react";

import { api, ApiError, type DataQuality, type DayType, type MarketRegime, type MarketSession, type Overview, type PaperSignal, type PortfolioLive, type SafetyStatus, type ScannerStatus, type TelegramStatus, type TradingControls, type User } from "./api";
import { DeskBanner } from "./layout/desk-banner";
import { IntradayDashboard } from "../features/intraday/intraday-dashboard";
import { MobileNav } from "./layout/mobile-nav";
import { TerminalHeader } from "./layout/terminal-header";
import { TerminalSidebar } from "./layout/terminal-sidebar";
import { AuditPanel } from "../features/audit/audit-panel";
import { Dashboard } from "../features/dashboard/dashboard";
import { MarketPanel } from "../features/market/market-panel";
import { OrdersWorkspace } from "../features/orders/orders-workspace";
import { SourceToggle } from "../features/orders/source-controls";
import { useOrderSource } from "../features/orders/use-order-source";
import { RiskCenter } from "../features/risk/risk-center";
import { ScannerPanel } from "../features/scanner/scanner-panel";
import { UniverseWorkspace } from "../features/universe/universe-workspace";
import { SetupBanner } from "../features/settings/users-panel";
import { SignalsPanel } from "../features/signals/signals-panel";
import { SubscriptionsPanel } from "../features/strategies/subscriptions";
import { ResultsCalendarPanel } from "../features/scanner/results-calendar-panel";
import { DiagnosticsPanel } from "../features/reports/diagnostics-panel";
import { TodayChecksPanel } from "../features/reports/today-checks-panel";
import { SystemHealthPanel } from "../features/system/system-health-panel";
import { WorkspaceTabs } from "./layout/workspace-tabs";
import { TableLabels } from "./table-labels";
import { deskState } from "../lib/desks";
import { defaultTab, isSettingsAddress, isWorkspace, placeOf, workspaceTabs, type Area, type AreaView, type WorkspaceId } from "../lib/navigation";
import { usePolling } from "../lib/use-polling";
import { CheckCircle2, XCircle, Info, X } from "lucide-react";

// Screens opened less often load when they are opened. The dashboard, orders,
// risk (the emergency stop) and scanner stay in the first download, so they open
// even when the server cannot be reached.
function Opening() {
  return <div className="skeleton h-40" aria-busy="true" />;
}
const HistoryWorkspace = dynamic(() => import("../features/history/history-workspace").then((m) => m.HistoryWorkspace).catch(notLoaded), { loading: Opening });
const ReportsWorkspace = dynamic(() => import("../features/reports/reports-workspace").then((m) => m.ReportsWorkspace).catch(notLoaded), { loading: Opening });
const SettingsPanel = dynamic(() => import("../features/settings/settings-panel").then((m) => m.SettingsPanel).catch(notLoaded), { loading: Opening });
const StrategiesPanel = dynamic(() => import("../features/strategies/strategies-panel").then((m) => m.StrategiesPanel).catch(notLoaded), { loading: Opening });
const StrategyBuilder = dynamic(() => import("../features/strategies/strategy-builder").then((m) => m.StrategyBuilder).catch(notLoaded), { loading: Opening });
const SwingWorkspace = dynamic(() => import("../features/swing/swing-workspace").then((m) => m.SwingWorkspace).catch(notLoaded), { loading: Opening });
const PortfolioWorkspace = dynamic(() => import("../features/portfolio/portfolio-workspace").then((m) => m.PortfolioWorkspace).catch(notLoaded), { loading: Opening });
const ManualWorkspace = dynamic(() => import("../features/manual/manual-workspace").then((m) => m.ManualWorkspace).catch(notLoaded), { loading: Opening });
const ResearchLab = dynamic(() => import("../features/research/research-lab").then((m) => m.ResearchLab).catch(notLoaded), { loading: Opening });

/** A tab left open across a deploy asks for files the new build no longer has. */
function notLoaded() {
  return function ScreenNotLoaded() {
    return (
      <div className="panel p-5 text-sm text-slate-300">
        <p>This screen could not be loaded. The app may have been updated since this page was opened.</p>
        <button className="secondary-button mt-3" onClick={() => window.location.reload()}>Reload the page</button>
      </div>
    );
  };
}

const SOCKET_RETRY_MS = 2000;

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
  const [collapsed, setCollapsed] = useState(false);
  const [loading, setLoading] = useState(true);
  // State, not a ref: the writer below must not run until the address read here
  // has been applied, or it writes the default screen over a deep link.
  const [hashSynced, setHashSynced] = useState(false);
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
        wsPart = "diagnostics";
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
      if (wsPart && isWorkspace(wsPart)) {
        const nextWs = wsPart;
        setActive(nextWs);
        const validTabs = workspaceTabs[nextWs];
        if (tabPart && (validTabs?.some((item) => item.id === tabPart) || (nextWs === "settings" && isSettingsAddress(tabPart)))) {
          setTab(tabPart);
        } else {
          setTab(defaultTab(nextWs));
        }
      }
    }
    setHashSynced(true);
  }, []);

  useEffect(() => {
    if (!hashSynced) return;
    const hash = tab ? `#${active}/${tab}` : `#${active}`;
    if (window.location.hash !== hash) {
      window.history.replaceState(null, "", hash);
    }
  }, [hashSynced, active, tab]);
  const [toasts, setToasts] = useState<Toast[]>([]);

  const dismissToast = useCallback((id: number) => setToasts((current) => current.filter((item) => item.id !== id)), []);
  const setMessage = useCallback(
    (text: string, kind?: ToastKind) => {
      if (!text) return;
      const id = Date.now() + Math.random();
      // One card per message: a server that is down fails every read with the same words.
      setToasts((current) => [...current.filter((item) => item.text !== text).slice(-3), { id, text, kind: kind ?? classifyToast(text) }]);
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

  useEffect(() => { void load(); }, [load]);
  usePolling(load, 15000);
  // Who is signed in, as a value. `user` is a new object after every poll, and an
  // effect that depends on it runs again every fifteen seconds.
  const signedIn = user?.email;
  // A desk switch saved in Settings reloads the shell at once rather than at the
  // next 15-second poll, so the menu and the banner never contradict the switch.
  useEffect(() => { const reload = () => void load(); window.addEventListener("sidra:controls-saved", reload); return () => window.removeEventListener("sidra:controls-saved", reload); }, [load]);
  // The Monthly portfolio desk (Monthly portfolio > Live), for the banner and the
  // dashboard. Read at sign-in, after a settings save, and once a minute for a
  // change made elsewhere. Undefined until read; null when it never could be, which
  // counts as off and renders the banner as before the portfolio desk existed.
  const [portfolio, setPortfolio] = useState<PortfolioLive | null | undefined>(undefined);
  const portfolioOn = Boolean(portfolio?.settings.enabled);
  const loadPortfolioDesk = useCallback(async () => {
    try { setPortfolio(await api.portfolioLive()); } catch { setPortfolio((known) => known ?? null); }
  }, []);
  useEffect(() => { if (signedIn) void loadPortfolioDesk(); }, [loadPortfolioDesk, signedIn]);
  usePolling(loadPortfolioDesk, 60000, Boolean(signedIn));
  useEffect(() => { const reload = () => void loadPortfolioDesk(); window.addEventListener("sidra:controls-saved", reload); return () => window.removeEventListener("sidra:controls-saved", reload); }, [loadPortfolioDesk]);
  const desks = useMemo(() => deskState(controls, portfolioOn), [controls, portfolioOn]);
  const place = placeOf(active, tab);
  // The accent colour belongs to the area. On the root element, not on <main>,
  // because popups are drawn outside it.
  const areaId = place.area.id;
  useEffect(() => { document.documentElement.dataset.area = areaId; return () => { delete document.documentElement.dataset.area; }; }, [areaId]);
  // The Manual Desk's switch, for the On/Off beside its name. Unknown until read.
  const [manualOn, setManualOn] = useState<boolean | undefined>(undefined);
  const manualShown = Boolean(signedIn) && active === "manual";
  useEffect(() => {
    if (!manualShown) return undefined;
    const read = () => void api.manualDeskSettings().then((view) => setManualOn(view.settings.enabled)).catch(() => setManualOn(undefined));
    read();
    window.addEventListener("sidra:controls-saved", read);
    return () => window.removeEventListener("sidra:controls-saved", read);
  }, [manualShown]);
  // Session, data quality, regime and day type are shown on the Scanner screens only.
  const marketShown = Boolean(signedIn) && active === "scanner";
  useEffect(() => { if (marketShown) void loadMarketState(); }, [loadMarketState, marketShown]);
  usePolling(loadMarketState, 15000, marketShown);
  useEffect(() => {
    if (!signedIn) return;
    const protocol = window.location.protocol === "https:" ? "wss" : "ws";
    let socket: WebSocket;
    let retry: number | undefined;
    let wait = SOCKET_RETRY_MS;
    const connect = () => {
      socket = new WebSocket(`${protocol}://${window.location.host}/api/v1/events/scanner`);
      socket.onmessage = onMessage;
      // One socket for the visit. A dropped one (an API restart, a sleeping laptop)
      // is opened again, waiting longer each time up to a minute.
      socket.onclose = () => {
        retry = window.setTimeout(connect, wait);
        wait = Math.min(wait * 2, 60000);
      };
    };
    const onMessage = (event: MessageEvent) => {
      wait = SOCKET_RETRY_MS;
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
    connect();
    return () => {
      if (signalReloadTimerRef.current !== null) {
        window.clearTimeout(signalReloadTimerRef.current);
        signalReloadTimerRef.current = null;
      }
      window.clearTimeout(retry);
      socket.onclose = null;
      socket.close();
    };
  }, [load, signedIn]);

  const canOperate = user?.role === "ADMIN" || user?.role === "TRADER";
  const isAdmin = user?.role === "ADMIN";
  const services = useMemo(() => overview && scanner ? [
    ["Application API", overview.api, Wifi], ["PostgreSQL", overview.database, Database], ["Redis", overview.redis, Activity], ["Scanner", { status: scanner.status, detail: scanner.detail }, Radio], ["Market data", overview.market_data, Radio], ...(overview.firstock.status === "not_configured" ? [] : [["Firstock", overview.firstock, Radio] as const]), ["Telegram", overview.telegram, BellRing],
  ] as const : [], [overview, scanner]);

  const selectWorkspace = (workspace: WorkspaceId) => {
    setActive(workspace);
    setTab(defaultTab(workspace));
  };
  const openView = (view: AreaView) => { setActive(view.workspace); setTab(view.tab); window.scrollTo({ top: 0 }); };
  const openArea = (area: Area) => openView(area.tabs[0].views[0]);
  async function scannerAction(action: "start" | "stop") { try { setScanner(action === "start" ? await api.startScanner() : await api.stopScanner()); setMessage(`Scanner ${action === "start" ? "start requested" : "stopped"}.`); void load(); } catch (error) { setMessage(error instanceof Error ? error.message : "Scanner control failed"); } }
  // The emergency-stop and paper-tracking handlers lived here and were passed
  // down to three separate cards. TradingCard owns both actions now, next to
  // the status that says whether either is the thing in the way.
  async function telegramAction() { try { setTelegram(await api.testTelegram()); setMessage("Telegram test alert sent."); } catch (error) { setMessage(error instanceof Error ? error.message : "Telegram test failed"); } }
  // Registering tells Telegram both the URL and the secret it must send back. A
  // secret rotated in .env without re-registering leaves every inbound update
  // rejected with 401, which under TELEGRAM_APPROVAL blocks orders silently.
  async function registerTelegramWebhook() { try { setTelegram(await api.registerTelegramWebhook()); setMessage("Telegram webhook registered. Inbound approvals now use the current secret."); } catch (error) { setMessage(error instanceof Error ? error.message : "Telegram webhook registration failed"); } }
  // A 401 or 403 here means the session cookies are already gone (signed out in
  // another tab, or expired), so there is nothing left to end: leave the page.
  // A full page load, so no signed-in screen stays behind if the router stalls.
  async function signOut() {
    try { await api.logout(); }
    catch (error) {
      if (!(error instanceof ApiError && (error.status === 401 || error.status === 403))) {
        setMessage(error instanceof Error ? error.message : "Sign out failed");
        return;
      }
    }
    window.location.replace("/login");
  }

  if (loading) return <main className="grid min-h-screen place-items-center bg-terminal-950 text-sm text-slate-400"><RefreshCw className="mr-2 h-4 w-4 animate-spin" />Loading protected terminal…</main>;
  if (!user || !overview || !scanner || !safety || !telegram || !controls) return null;

  const refreshAll = () => { void load(); void loadMarketState(); };
  const showing = tab ?? defaultTab(active);
  const deskOn = { intraday: desks.intraday, swing: desks.swing, portfolio: desks.portfolio, manual: manualOn }[areaId as string];

  let content: ReactNode;
  switch (active) {
    case "dashboard":
      content = <Dashboard services={services} scanner={scanner} safety={safety} signals={signals} canOperate={Boolean(canOperate)} onStart={() => void scannerAction("start")} onStop={() => void scannerAction("stop")} onOpenDesk={(workspace, next) => { selectWorkspace(workspace); if (next) setTab(next); }} revision={glanceRevision} desks={desks} portfolio={portfolio} />;
      break;
    case "intraday":
      content = <IntradayDashboard scanner={scanner} safety={safety} signals={signals} controls={controls} canOperate={Boolean(canOperate)} revision={glanceRevision} onStart={() => void scannerAction("start")} onStop={() => void scannerAction("stop")} onRefresh={() => { setGlanceRevision((value) => value + 1); refreshAll(); }} onOpenPositions={() => { orderSource.setSource("paper"); selectWorkspace("orders"); setTab("positions"); }} onOpenHistory={() => selectWorkspace("history")} onOpenStrategies={() => { selectWorkspace("reports"); setTab("strategies"); }} onOpenReports={() => selectWorkspace("reports")} onOpenSignals={() => { selectWorkspace("scanner"); setTab("signals"); }} />;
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
      content = <SettingsPanel tab={showing ?? "setup"} isAdmin={Boolean(isAdmin)} onMessage={setMessage} telegram={telegram} onTelegram={() => void telegramAction()} onRegisterWebhook={() => void registerTelegramWebhook()} desks={desks} onOpen={(workspace, next) => { selectWorkspace(workspace as WorkspaceId); if (next) setTab(next); }} />;
      break;
    case "swing":
      content = <SwingWorkspace tab={showing ?? "portfolio"} isAdmin={Boolean(isAdmin)} onMessage={setMessage} onOpen={setTab} />;
      break;
    case "portfolio":
      content = <PortfolioWorkspace tab={showing ?? "overview"} isAdmin={Boolean(isAdmin)} onMessage={setMessage} onOpen={setTab} />;
      break;
    case "manual":
      content = <ManualWorkspace tab={showing ?? "today"} isAdmin={Boolean(isAdmin)} onMessage={setMessage} />;
      break;
    case "research":
      content = <ResearchLab tab={showing ?? "studies"} isAdmin={Boolean(isAdmin)} onMessage={setMessage} />;
      break;
    case "diagnostics":
      content = (
        <>
          <TodayChecksPanel onMessage={setMessage} />
          <DiagnosticsPanel onMessage={setMessage} />
        </>
      );
      break;
    case "system":
      content = <SystemHealthPanel overview={overview} scanner={scanner} onMessage={setMessage} />;
      break;
    case "audit":
      content = <AuditPanel isAdmin={Boolean(isAdmin)} onMessage={setMessage} />;
      break;
  }

  const sourceToggle = active === "orders" ? <SourceToggle source={orderSource.source} setSource={orderSource.setSource} /> : active === "reports" && showing !== "strategies" && showing !== "quality" ? <SourceToggle source={reportSource.source} setSource={reportSource.setSource} /> : null;
  const views = place.tab.views;

  return (
    <main className="min-h-screen bg-terminal-950 text-slate-200">
      <TableLabels />
      <TerminalSidebar active={areaId} collapsed={collapsed} user={user} onSelect={openArea} onToggle={() => setCollapsed((value) => !value)} onSignOut={() => void signOut()} />
      <div className={`min-h-screen transition-[padding] duration-200 ${collapsed ? "lg:pl-[76px]" : "lg:pl-60"}`}>
        <TerminalHeader area={place.area} deskOn={deskOn} overview={overview} scanner={scanner} safety={safety} user={user} onOpenControls={() => selectWorkspace("risk")} />
        <div className="page-body">
          {/* The swing screens say "paper only" themselves; the same line twice is noise. */}
          {!(areaId === "swing" && desks.swing && desks.intraday) && <DeskBanner state={desks} onOpenSettings={() => { setActive("settings"); setTab("general"); }} />}
          <SetupBanner isAdmin={Boolean(isAdmin)} onOpen={() => { setActive("settings"); setTab("setup"); }} />
          {place.area.tabs.length > 1 && (
            <WorkspaceTabs
              label={place.area.label}
              tabs={place.area.tabs}
              active={place.tab.id}
              onSelect={(id) => { const next = place.area.tabs.find((item) => item.id === id); if (next) openView(next.views[0]); }}
              actions={views.length > 1 ? null : sourceToggle}
            />
          )}
          {views.length > 1 && (
            <WorkspaceTabs
              small
              label={place.tab.label}
              tabs={views.map((view) => ({ id: `${view.workspace}/${view.tab}`, label: view.label }))}
              active={`${place.view.workspace}/${place.view.tab}`}
              onSelect={(id) => { const next = views.find((view) => `${view.workspace}/${view.tab}` === id); if (next) openView(next); }}
              actions={sourceToggle}
            />
          )}
          {content}
        </div>
      </div>
      <MobileNav active={areaId} user={user} onSelect={openArea} onSignOut={() => void signOut()} />
      <Toaster toasts={toasts} onDismiss={dismissToast} />
    </main>
  );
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
