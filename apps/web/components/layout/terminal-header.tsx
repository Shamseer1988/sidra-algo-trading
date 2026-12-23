"use client";

import { LockKeyhole, OctagonX, Radio, ShieldAlert, ShieldCheck, Wifi } from "lucide-react";

import type { Overview, SafetyStatus, ScannerStatus, User } from "../api";
import { statusTone, titleCase } from "../../lib/formatting";
import type { Area } from "../../lib/navigation";
import { MarketClock, ThemeSwitcher } from "../theme-switcher";

export function TerminalHeader({
  area,
  deskOn,
  overview,
  scanner,
  safety,
  user,
  onOpenControls,
}: {
  area: Area;
  /** Whether this area's desk is switched on; undefined for an area that is not a desk. */
  deskOn: boolean | undefined;
  overview: Overview;
  scanner: ScannerStatus;
  safety: SafetyStatus;
  user: User;
  onOpenControls: () => void;
}) {
  const broker = overview.market_data.detail.toLowerCase().includes("upstox") ? "Upstox" : overview.firstock.status === "configured" ? "Firstock" : "No feed";
  const brokerTone = broker !== "No feed" && overview.market_data.status.toLowerCase() !== "disconnected" ? statusTone(overview.market_data.status) : "status-bad";
  const modeLabel = safety.live_execution_available
    ? "LIVE ARMED"
    : safety.application_mode === "LIVE" && safety.live_trading_enabled
      ? "LIVE LOCKED"
      : "PAPER";
  const modeTone = safety.live_execution_available
    ? "status-bad"
    : modeLabel === "LIVE LOCKED"
      ? "status-watch"
      : "status-good";
  const modeTitle = safety.live_execution_available
    ? "Live orders armed and active"
    : modeLabel === "LIVE LOCKED"
      ? "Runtime is LIVE; readiness gates or activation hold submission shut"
      : "Runtime is PAPER; no order can reach a broker";
  const ModeIcon = safety.live_execution_available
    ? ShieldAlert
    : modeLabel === "LIVE LOCKED"
      ? LockKeyhole
      : ShieldCheck;
  return (
    <header className="sticky top-0 z-10 flex min-h-16 items-center justify-between gap-3 border-b px-4 py-2 sm:px-6">
      <div className="flex min-w-0 items-center gap-2.5">
        <h1 className="truncate text-xl font-extrabold text-white">{area.label}</h1>
        {deskOn !== undefined && (
          <span className={`status-pill ${deskOn ? "status-accent" : "status-muted"}`} data-testid="desk-state" title={deskOn ? "This desk is switched on" : "This desk is switched off: it opens nothing new"}>
            {deskOn ? "On" : "Off"}
          </span>
        )}
      </div>
      <div className="flex items-center justify-end gap-2">
        <MarketClock />
        <span className={`status-pill hidden xl:inline-flex ${brokerTone}`} title={`Selected market-data connector: ${broker} (${titleCase(overview.market_data.status)})`}><Wifi className="h-3 w-3" />{broker}</span>
        <span className={`status-pill hidden xl:inline-flex ${statusTone(overview.market_data.status)}`} title={overview.market_data.detail}><Wifi className="h-3 w-3" />{titleCase(overview.market_data.status)}</span>
        <span className={`status-pill hidden md:inline-flex ${statusTone(scanner.status)}`} title={scanner.detail}><Radio className="h-3 w-3" />{titleCase(scanner.status)}</span>
        <span className={`status-pill ${modeTone}`} title={modeTitle}><ModeIcon className="h-3.5 w-3.5" />{modeLabel}</span>
        <button className="stop-button" title="Open emergency controls" onClick={onOpenControls}>
          {safety.emergency_stop_active ? <ShieldAlert className="h-4 w-4" /> : <OctagonX className="h-4 w-4" />}
          {safety.emergency_stop_active ? "Stopped" : <span>Stop<span className="hidden sm:inline"> trading</span></span>}
        </button>
        <details className="hidden lg:block"><summary className="user-menu cursor-pointer list-none"><span>{user.email.slice(0, 1).toUpperCase()}</span></summary><div className="user-menu-popover"><p className="truncate text-xs font-medium text-white">{user.email}</p><p className="mt-1 text-[10px] uppercase tracking-wide text-slate-500">Account menu</p></div></details>
        <span className="hidden lg:block"><ThemeSwitcher /></span>
      </div>
    </header>
  );
}
