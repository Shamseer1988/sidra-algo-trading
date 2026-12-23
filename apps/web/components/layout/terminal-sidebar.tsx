"use client";

import { CircleUserRound, LogOut, PanelLeftClose, PanelLeftOpen } from "lucide-react";

import type { User } from "../api";
import { BrandIcon, BrandWordmark } from "../brand";
import { mainAreas, otherAreas, type Area, type AreaId } from "../../lib/navigation";

/** The menu on a wide screen. Below `lg` the footer (mobile-nav.tsx) takes its place. */
export function TerminalSidebar({
  active,
  collapsed,
  user,
  onSelect,
  onToggle,
  onSignOut,
}: {
  active: AreaId;
  collapsed: boolean;
  user: User;
  onSelect: (area: Area) => void;
  onToggle: () => void;
  onSignOut: () => void;
}) {
  const entry = (area: Area) => (
    <button
      key={area.id}
      title={collapsed ? area.label : undefined}
      aria-current={active === area.id ? "page" : undefined}
      data-area={area.id}
      onClick={() => onSelect(area)}
      className={`nav-item w-full ${collapsed ? "justify-center px-2" : ""} ${active === area.id ? "nav-active" : ""}`}
    >
      <area.icon className="h-5 w-5 shrink-0" />
      {!collapsed && <span className="min-w-0 flex-1 truncate text-left">{area.label}</span>}
    </button>
  );
  return (
    <aside className={`sidebar ${collapsed ? "sidebar-collapsed" : ""}`}>
      <div className={`flex items-center gap-3 py-5 ${collapsed ? "justify-center px-3" : "px-5"}`}>
        <BrandIcon size={36} />
        {!collapsed && <BrandWordmark compact />}
      </div>

      <nav aria-label="Main menu" className="terminal-nav flex flex-1 flex-col gap-1 overflow-y-auto px-3 pb-3">
        {mainAreas.map(entry)}
        <div className="min-h-6 flex-1" />
        {otherAreas.map(entry)}
      </nav>

      <div className="border-t border-slate-800 p-3">
        <button title={collapsed ? "Expand sidebar" : "Collapse sidebar"} className={`nav-item w-full ${collapsed ? "justify-center px-2" : ""}`} onClick={onToggle}>
          {collapsed ? <PanelLeftOpen className="h-5 w-5" /> : <PanelLeftClose className="h-5 w-5" />}
          {!collapsed && <span>Collapse</span>}
        </button>
        <button title="Sign out" data-testid="sign-out-btn" className={`nav-item w-full ${collapsed ? "justify-center px-2" : ""}`} onClick={onSignOut}>
          <LogOut className="h-5 w-5" />
          {!collapsed && <span>Sign out</span>}
        </button>
        <div className={`mt-1 flex items-center gap-3 px-3 py-2 ${collapsed ? "justify-center" : ""}`}>
          <CircleUserRound className="h-6 w-6 shrink-0 text-slate-500" />
          {!collapsed && (
            <div className="min-w-0">
              <p className="truncate text-xs font-semibold text-slate-200">{user.email}</p>
              <p className="text-xs text-slate-500">{user.role}</p>
            </div>
          )}
        </div>
      </div>
    </aside>
  );
}
