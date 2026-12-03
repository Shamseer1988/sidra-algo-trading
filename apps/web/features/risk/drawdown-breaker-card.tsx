"use client";

import { useEffect, useState } from "react";

import { api, type DrawdownBreaker } from "../../components/api";
import { formatPrice } from "../../lib/formatting";

const LEVEL_TEXT: Record<string, string> = {
  OK: "Inside every limit",
  REDUCED: "Half size: 5% below peak",
  HALTED: "Live entries stopped: 10% below peak",
  WEEK_HALTED: "Live entries stopped until Monday",
};

const LEVEL_TONE: Record<string, string> = {
  OK: "text-emerald-300",
  REDUCED: "text-amber-300",
  HALTED: "text-rose-300",
  WEEK_HALTED: "text-rose-300",
};

/**
 * The intraday desk's drawdown breaker: -5% from the peak halves risk, -10%
 * stops new live entries, -3% in a week stops them until Monday. It never
 * sells. A halt is cleared only here, by an administrator, with a reason that
 * goes to the audit log.
 */
export function DrawdownBreakerCard({ isAdmin, onMessage }: { isAdmin: boolean; onMessage: (message: string) => void }) {
  const [state, setState] = useState<DrawdownBreaker | null>(null);
  const [failed, setFailed] = useState(false);
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    void api
      .drawdownBreaker()
      .then((value) => {
        setState(value);
        setFailed(false);
      })
      .catch(() => setFailed(true));
  }, []);

  async function reset() {
    setBusy(true);
    try {
      setState(await api.resetDrawdownBreaker(reason.trim()));
      setReason("");
      onMessage("Drawdown breaker reset: counting from today.");
    } catch (error) {
      onMessage(error instanceof Error ? error.message : "Reset failed");
    } finally {
      setBusy(false);
    }
  }

  return (
    <article className="glass-inset mt-6 rounded-md p-4" data-testid="drawdown-breaker">
      <p className="eyebrow">Drawdown breaker (intraday live)</p>
      {failed && (
        <p className="mt-2 text-sm text-rose-300">
          The breaker&rsquo;s state could not be read. Live entries are refused until it can be.
        </p>
      )}
      {state && (
        <>
          <p className={`mt-2 text-lg font-semibold ${LEVEL_TONE[state.level] ?? "text-white"}`}>
            {LEVEL_TEXT[state.level] ?? state.level}
          </p>
          <p className="mt-1 text-sm text-slate-400">{state.detail}</p>
          <dl className="mt-3 grid gap-2 text-sm sm:grid-cols-4">
            <Item label="Below peak" value={`₹${formatPrice(Number(state.drawdown_rs))}`} />
            <Item
              label="Limits"
              value={`₹${formatPrice(Number(state.reduce_at_rs))} / ₹${formatPrice(Number(state.halt_at_rs))}`}
            />
            <Item
              label="This week"
              value={`₹${formatPrice(Number(state.week_net))} (limit -₹${formatPrice(Number(state.week_halt_at_rs))})`}
            />
            <Item label="Counting since" value={state.baseline_date} />
          </dl>
          {state.last_reset_reason && (
            <p className="mt-2 text-xs text-slate-500">Last reset: {state.last_reset_reason}</p>
          )}
          {isAdmin && (
            <div className="mt-3 flex flex-col gap-2 sm:flex-row">
              <input
                className="field-input flex-1"
                placeholder="Reason for the reset (at least 10 characters)"
                value={reason}
                onChange={(event) => setReason(event.target.value)}
                aria-label="Reset reason"
              />
              <button
                className="secondary-button"
                disabled={busy || reason.trim().length < 10}
                onClick={() => void reset()}
              >
                Reset baseline to today
              </button>
            </div>
          )}
        </>
      )}
    </article>
  );
}

function Item({ label, value }: { label: string; value: string }) {
  return (
    <div>
      <dt className="text-xs text-slate-500">{label}</dt>
      <dd className="numeric text-white">{value}</dd>
    </div>
  );
}
