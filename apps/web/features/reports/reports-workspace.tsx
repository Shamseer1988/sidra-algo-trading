"use client";

import type { OrderSource } from "../orders/use-order-source";
import { ExecutionQualityPanel } from "./execution-quality";
import { PnlCalendar } from "./pnl-calendar";
import { PnlSummary } from "./pnl-summary";
import { StrategyReport } from "./strategy-report";

/**
 * Reports: the two ways of looking back.
 *
 * Separate from History, which is the record itself — every trade, with its
 * entry, exit, stop and reconciliation status. Reports is what the record adds
 * up to: a month of days as a calendar, and the realised/unrealised split as
 * it stands now. Someone asking "how did October go" and someone asking "what
 * happened on that BHARTIARTL trade" want different screens, and giving them
 * one screen made both harder to read.
 */

export function ReportsWorkspace({
  tab,
  onMessage,
  source,
}: {
  tab: string;
  onMessage: (message: string) => void;
  source: OrderSource;
}) {
  if (tab === "strategies") return <StrategyReport onMessage={onMessage} />;
  if (tab === "quality") return <ExecutionQualityPanel onMessage={onMessage} source={source} />;
  return (
    <div className="space-y-8">
      <PnlSummary embedded onMessage={onMessage} source={source} />
      <PnlCalendar onMessage={onMessage} source={source} />
    </div>
  );
}
