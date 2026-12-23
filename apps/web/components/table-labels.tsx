"use client";

import { useEffect } from "react";

/**
 * Copies each column's heading onto the cells beneath it, as `data-label`.
 *
 * On a phone app/globals.css shows a table as one card per row, where the
 * heading row is gone and each value needs its name beside it. Doing it here,
 * once, covers every table in the app, including one added later.
 */
export function labelTables(root: ParentNode = document) {
  for (const table of root.querySelectorAll<HTMLTableElement>("table:not([data-grid])")) {
    const heading = table.tHead?.rows[table.tHead.rows.length - 1];
    if (!heading) continue;
    const names = Array.from(heading.cells).flatMap((cell) => Array<string>(cell.colSpan).fill(cell.textContent?.trim() ?? ""));
    for (const body of table.tBodies) {
      for (const row of body.rows) {
        let column = 0;
        for (const cell of row.cells) {
          const name = cell.colSpan === 1 ? names[column] : "";
          if (name) {
            if (cell.dataset.label !== name) cell.dataset.label = name;
          } else if (cell.dataset.label !== undefined) delete cell.dataset.label;
          column += cell.colSpan;
        }
      }
    }
  }
}

export function TableLabels() {
  useEffect(() => {
    const phone = window.matchMedia("(max-width: 639px)");
    let frame = 0;
    const run = () => {
      cancelAnimationFrame(frame);
      if (phone.matches) frame = requestAnimationFrame(() => labelTables());
    };
    const observer = new MutationObserver(run);
    observer.observe(document.body, { childList: true, subtree: true, characterData: true });
    phone.addEventListener("change", run);
    run();
    return () => {
      cancelAnimationFrame(frame);
      observer.disconnect();
      phone.removeEventListener("change", run);
    };
  }, []);
  return null;
}
