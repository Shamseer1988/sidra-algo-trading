"use client";

import { Ellipsis, LogOut, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import type { User } from "../api";
import { mainAreas, otherAreas, type Area, type AreaId } from "../../lib/navigation";
import { ThemeSwitcher } from "../theme-switcher";

/**
 * The menu on a phone or tablet: the four areas in daily use along the bottom,
 * within reach of a thumb, and everything else behind More.
 */
export function MobileNav({
  active,
  user,
  onSelect,
  onSignOut,
}: {
  active: AreaId;
  user: User;
  onSelect: (area: Area) => void;
  onSignOut: () => void;
}) {
  const [open, setOpen] = useState(false);
  const sheet = useRef<HTMLDivElement>(null);
  const inMore = otherAreas.some((area) => area.id === active);

  useEffect(() => {
    if (!open) return;
    const back = document.activeElement as HTMLElement | null;
    sheet.current?.focus();
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") setOpen(false);
    };
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("keydown", onKey);
      back?.focus?.();
    };
  }, [open]);

  const choose = (area: Area) => {
    setOpen(false);
    onSelect(area);
  };

  return (
    <div className="lg:hidden">
      {open && (
        <div className="fixed inset-0 z-40 bg-black/50" onClick={() => setOpen(false)}>
          <div
            ref={sheet}
            role="dialog"
            aria-modal="true"
            aria-label="More"
            tabIndex={-1}
            className="more-sheet"
            onClick={(event) => event.stopPropagation()}
          >
            <div className="flex items-center justify-between pb-2">
              <p className="text-lg font-extrabold text-white">More</p>
              <button className="icon-button" aria-label="Close" onClick={() => setOpen(false)}>
                <X className="h-5 w-5" />
              </button>
            </div>
            {otherAreas.map((area) => (
              <button key={area.id} data-area={area.id} className={`nav-item w-full py-3 text-base ${active === area.id ? "nav-active" : ""}`} onClick={() => choose(area)}>
                <area.icon className="h-5 w-5 shrink-0" />
                {area.label}
              </button>
            ))}
            <div className="mt-2 flex flex-wrap items-center justify-between gap-3 border-t border-slate-800 px-3 pt-4">
              <p className="min-w-0 truncate text-sm text-slate-400">{user.email}</p>
              <ThemeSwitcher />
            </div>
            <button className="nav-item mt-2 w-full py-3 text-base" onClick={onSignOut}>
              <LogOut className="h-5 w-5" />
              Sign out
            </button>
          </div>
        </div>
      )}
      <nav aria-label="Main menu" className="mobile-nav" data-testid="mobile-nav">
        {mainAreas.map((area) => (
          <button key={area.id} data-area={area.id} aria-current={active === area.id ? "page" : undefined} className={active === area.id ? "mobile-nav-active" : ""} onClick={() => choose(area)}>
            <area.icon className="h-[22px] w-[22px]" />
            {area.label}
          </button>
        ))}
        <button aria-haspopup="dialog" aria-expanded={open} className={inMore ? "mobile-nav-active" : ""} onClick={() => setOpen(true)}>
          <Ellipsis className="h-[22px] w-[22px]" />
          More
        </button>
      </nav>
    </div>
  );
}
