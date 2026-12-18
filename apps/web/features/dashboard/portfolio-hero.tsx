"use client";

import { ArrowRight, PieChart } from "lucide-react";
import { useEffect, useState } from "react";

import { api, planDayText, type PortfolioAnalytics, type PortfolioLive, type PortfolioSleevePlan } from "../../components/api";
import { ExecutionStepper, pctOf, planStep, rupees, STEPS } from "../portfolio/portfolio-pro";

/**
 * The first thing on the home screen: the Monthly portfolio desk, which is the
 * money that matters most. Book value, the rule's XIRR against the same SIP in
 * NIFTY, the rule (or sleeve split) in force, and what this month's rebalance
 * needs next. Reads only.
 *
 * `live` is the shell's copy of the desk, which it reads for the banner anyway:
 * undefined while loading, null when it could not be read.
 */
export function PortfolioHero({ live, onOpenPortfolio }: { live: PortfolioLive | null | undefined; onOpenPortfolio: () => void }) {
  const [analytics, setAnalytics] = useState<PortfolioAnalytics | null>(null);

  const [sleeves, setSleeves] = useState<PortfolioSleevePlan | null>(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    let gone = false;
    void (async () => {
      const [a, s] = await Promise.allSettled([api.portfolioAnalytics(), api.portfolioSleeves()]);
      if (gone) return;
      if (a.status === "fulfilled") setAnalytics(a.value);

      if (s.status === "fulfilled") setSleeves(s.value);
      setFailed(a.status === "rejected");
    })();
    return () => {
      gone = true;
    };
  }, []);

  if (failed || live === null) return null;
  if (!analytics || !live) {
    return <article className="panel mb-5 h-40 animate-pulse p-5" data-testid="portfolio-hero" aria-busy="true" />;
  }

  const manual = live.settings.mode === "MANUAL";
  const book = analytics.book;
  const curve = analytics.rule_curve;
  const excess = curve.xirr !== null && curve.benchmark_xirr !== null ? curve.xirr - curve.benchmark_xirr : null;
  const step = planStep(live.plan, manual);
  const split = sleeves && sleeves.sleeves.length > 1 ? sleeves.sleeves.map((s) => `${s.weight}% ${s.variant}`).join(" + ") : null;
  const next = !live.settings.enabled
    ? "The live desk is switched off. Turn it on in Monthly portfolio › Live."
    : step === null
      ? "This month was skipped. The next plan comes with the next month."
      : step >= 5
        ? `This month is booked. The next plan is made at 9:00 AM on ${planDayText(live.settings.plan_from_day)}, next month.`
        : `Next: ${STEPS[step]}${manual && step === 2 ? " on Kite" : ""}.`;

  return (
    <article className="panel mb-5 overflow-hidden" data-testid="portfolio-hero">
      <div className="flex flex-wrap items-start justify-between gap-3 border-b border-slate-800 px-5 py-4">
        <div>
          <p className="eyebrow flex items-center gap-1.5"><PieChart className="h-3.5 w-3.5" />Monthly portfolio · real money</p>
          <h2 className="mt-1 text-lg font-semibold text-white">
            {live.settings.variant}
            <span className="ml-2 text-xs font-normal text-slate-400">
              {manual ? "Manual (Zerodha Kite)" : "Approve & send"} · {rupees(live.settings.monthly_sip)} a month
            </span>
          </h2>
          {split ? <p className="mt-1 text-xs text-slate-500">Sleeve plan (planner only): {split}</p> : null}
        </div>
        <button className="secondary-button px-3 py-1.5 text-xs" onClick={onOpenPortfolio}>
          Open portfolio <ArrowRight className="h-3.5 w-3.5" />
        </button>
      </div>
      <div className="grid gap-4 p-5 lg:grid-cols-[1fr_1fr_1fr]">
        <div>
          <p className="text-[10px] font-bold uppercase tracking-[.16em] text-slate-500">Book value</p>
          <p className="mt-2 font-mono text-3xl font-semibold tabular-nums text-white" data-testid="hero-book-value">{rupees(book?.value)}</p>
          <p className="mt-1 text-xs text-slate-500">
            {book ? `in ${rupees(book.contributed)} · gain ${rupees(book.gain)}` : "No live book yet: the first plan creates it"}
          </p>
        </div>
        <div>
          <p className="text-[10px] font-bold uppercase tracking-[.16em] text-slate-500">XIRR vs NIFTY SIP</p>
          <p className="mt-2 font-mono text-3xl font-semibold tabular-nums text-white">{pctOf(curve.xirr)}</p>
          <p className="mt-1 text-xs text-slate-500">
            NIFTY SIP {pctOf(curve.benchmark_xirr)}
            {excess !== null ? ` · ${excess >= 0 ? "+" : ""}${(excess * 100).toFixed(1)}%/yr` : ""} · rule&apos;s paper book
          </p>
        </div>
        <div>
          <p className="text-[10px] font-bold uppercase tracking-[.16em] text-slate-500">This month</p>
          <p className="mt-2 text-sm text-slate-200" data-testid="hero-next-action">{next}</p>
        </div>
      </div>
      {live.settings.enabled ? (
        <div className="px-5 pb-5">
          <ExecutionStepper plan={live.plan} manual={manual} />
        </div>
      ) : null}
    </article>
  );
}
