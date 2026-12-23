"use client";

import { type ReactNode, useEffect, useRef } from "react";

import type { WorkspaceTab } from "../../lib/navigation";

/**
 * The tabs inside a workspace, and anything that belongs on the same line.
 *
 * Deliberately buttons in a `tablist` rather than styled links: each tab is a
 * view of the workspace already loaded, not a page, and making them links would
 * promise a back-button behaviour the shell does not implement.
 *
 * `actions` is for a control that chooses *what* the tabs are showing rather
 * than which view of it — the Paper/Broker source on Orders & Positions is the
 * one so far. It sits outside the `tablist` element on purpose: a button that
 * is not a tab inside a tablist is read out as one by a screen reader, and
 * announcing "Broker, tab 3 of 3" for a control that does not change tab would
 * be a lie told only to the people who cannot see the layout.
 */
export function WorkspaceTabs({
  tabs,
  active,
  onSelect,
  actions,
  label,
  small = false,
}: {
  tabs: WorkspaceTab[];
  active: string;
  onSelect: (tab: string) => void;
  actions?: ReactNode;
  /** What the strip chooses, for a screen reader: two strips can be on one page. */
  label?: string;
  /** The second strip: the views inside a tab. */
  small?: boolean;
}) {
  const strip = useRef<HTMLDivElement>(null);
  // On a narrow screen the row slides; the tab being shown is brought into it.
  // Only the row moves: scrollIntoView would move the page as well.
  useEffect(() => {
    const row = strip.current;
    const tab = row?.querySelector<HTMLElement>('[aria-selected="true"]');
    if (!row || !tab) return;
    const [box, own] = [row.getBoundingClientRect(), tab.getBoundingClientRect()];
    if (own.left < box.left || own.right > box.right) row.scrollLeft += own.left - box.left - (box.width - own.width) / 2;
  }, [active, tabs]);
  return (
    <div className={`workspace-tabs ${small ? "workspace-tabs-small" : ""}`}>
      <div ref={strip} role="tablist" aria-label={label}>
        {tabs.map((tab) => (
          <button
            key={tab.id}
            role="tab"
            aria-selected={active === tab.id}
            onClick={() => onSelect(tab.id)}
            className={`workspace-tab ${active === tab.id ? "workspace-tab-active" : ""}`}
          >
            {tab.label}
          </button>
        ))}
      </div>
      {actions && <div className="ml-auto flex items-center gap-2 pb-1.5">{actions}</div>}
    </div>
  );
}
