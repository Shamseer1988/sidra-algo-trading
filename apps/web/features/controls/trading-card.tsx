"use client";

import { Play, ShieldAlert, ShieldOff, XOctagon } from "lucide-react";
import { useCallback, useEffect, useState } from "react";

import { api, type CloseAllResult, type TradingStatus } from "../../components/api";
import { ConfirmDialog } from "../../components/confirm-dialog";
import { Modal } from "../../components/modal";
import { usePolling } from "../../lib/use-polling";

/**
 * Is it trading, and if not, what is in the way.
 *
 * Seven separate controls can stop this system: the runtime mode, the
 * emergency stop, the scanner's control state, the paper-tracking flag, the
 * administrator activation, the approval mode and the selected broker. Three
 * stop the scanner and four stop live orders. Each had its own card and each
 * described itself correctly, and together they produced a screen the operator
 * could not act on — asked to quieten some Telegram messages, he came one
 * click from pressing "Disable paper tracking", which halts candle evaluation,
 * signals and live orders alike.
 *
 * So: one card, three lines, two buttons.
 *
 *   headline   what is happening
 *   detail     why
 *   remedy     what to do about it
 *
 * The decision of WHICH blocker to name when several are failing is made on
 * the server, because it is a safety judgement and a judgement made in a React
 * component is one nobody can test or audit. This file renders an answer; it
 * does not compute one.
 *
 * Pause is Disarm. Disarming already stops new entries while leaving exits,
 * the journal and the scanner running, which is exactly what pause should
 * mean — so this calls it that rather than adding a second switch with the
 * same effect under a different name.
 */

const TONE: Record<TradingStatus["state"], { ring: string; dot: string; label: string }> = {
  TRADING: { ring: "border-emerald-500/30", dot: "bg-emerald-400", label: "text-emerald-300" },
  PAUSED: { ring: "border-amber-500/30", dot: "bg-amber-400", label: "text-amber-300" },
  BLOCKED: { ring: "border-rose-500/30", dot: "bg-rose-400", label: "text-rose-300" },
  STOPPED: { ring: "border-rose-500/40", dot: "bg-rose-500", label: "text-rose-300" },
  PAPER: { ring: "border-sky-500/30", dot: "bg-sky-400", label: "text-sky-300" },
};

export function TradingCard({
  isAdmin,
  onMessage,
  refreshKey,
}: {
  isAdmin: boolean;
  onMessage: (message: string) => void;
  refreshKey?: number;
}) {
  const [status, setStatus] = useState<TradingStatus | null>(null);
  const [busy, setBusy] = useState(false);
  const [stopOpen, setStopOpen] = useState(false);
  const [stopReason, setStopReason] = useState("");
  const [asking, setAsking] = useState<"resume" | "clear" | null>(null);
  const [closeOpen, setCloseOpen] = useState(false);
  const [closeReason, setCloseReason] = useState("");
  const [closeConfirm, setCloseConfirm] = useState("");
  const [closeResult, setCloseResult] = useState<CloseAllResult | null>(null);

  const load = useCallback(async () => {
    try {
      setStatus(await api.tradingStatus());
    } catch {
      // Deliberately not surfaced as a message and deliberately not left as
      // null: this card owns the emergency stop, and a card that renders
      // nothing when a *reporting* endpoint fails takes the emergency stop off
      // the screen with it. The status is unknown; the button is not.
      setStatus(null);
    }
  }, []);

  useEffect(() => {
    void load();
    const onSync = () => void load();
    window.addEventListener("sidra:controls-saved", onSync);
    return () => window.removeEventListener("sidra:controls-saved", onSync);
  }, [load, refreshKey]);
  // Polled because the things that change it — a lapsed activation, a
  // reconciliation going stale, the scanner dying — all happen without
  // anybody pressing anything on this screen.
  usePolling(load, 20000);

  // Rendered even with no status. An operator who cannot be told what is
  // happening is exactly the operator most likely to want to stop everything.
  const tone = status ? (TONE[status.state] ?? TONE.BLOCKED) : TONE.BLOCKED;

  async function act(run: () => Promise<unknown>, done: string) {
    setBusy(true);
    try {
      await run();
      onMessage(done);
      await load();
      window.dispatchEvent(new Event("sidra:controls-saved"));
    } catch (error) {
      onMessage(error instanceof Error ? error.message : "That did not work");
    } finally {
      setBusy(false);
    }
  }

  return (
    <article className={`panel mt-6 border p-6 sm:p-7 ${tone.ring}`}>
      <div className="flex items-center gap-2">
        <span className={`h-2 w-2 rounded-full ${tone.dot}`} />
        <p className={`eyebrow ${tone.label}`}>{status ? status.state : "UNKNOWN"}</p>
      </div>

      <h3 className="mt-2 text-xl font-semibold text-white">
        {status ? status.headline : "Trading status is unavailable"}
      </h3>
      <p className="mt-3 max-w-3xl text-sm leading-6 text-slate-300">
        {status
          ? status.detail
          : "This screen cannot reach the status endpoint, so it cannot say whether anything is trading. The gates themselves are unaffected and still enforce on every order."}
      </p>
      <p className="mt-2 max-w-3xl text-sm leading-6 text-slate-500">
        {status ? status.remedy : "Emergency stop still works. Check the API container if this persists."}
      </p>

      {isAdmin && (
        <div className="mt-6 flex flex-wrap gap-3">
          {status?.can_pause && (
            <button
              disabled={busy}
              onClick={() => void act(() => api.disarmLive(), "Paused. Open positions are still managed.")}
              className="secondary-button"
            >
              <ShieldOff className="h-4 w-4" />
              Pause live orders
            </button>
          )}
          {status?.can_resume && (
            <button
              disabled={busy}
              onClick={() => setAsking("resume")}
              className="primary-button"
            >
              <Play className="h-4 w-4" />
              Resume live orders
            </button>
          )}
          {status?.emergency_stop_active ? (
            <button disabled={busy} onClick={() => setAsking("clear")} className="secondary-button">
              Clear emergency stop
            </button>
          ) : (
            <button
              disabled={busy}
              onClick={() => {
                setStopReason("");
                setStopOpen(true);
              }}
              className="danger-button"
            >
              <ShieldAlert className="h-4 w-4" />
              Emergency stop
            </button>
          )}
          <button
            data-testid="close-all-open"
            disabled={busy}
            onClick={() => {
              setCloseReason("");
              setCloseConfirm("");
              setCloseResult(null);
              setCloseOpen(true);
            }}
            className="danger-button"
          >
            <XOctagon className="h-4 w-4" />
            Close all positions
          </button>
        </div>
      )}

      {closeOpen && (
        <Modal
          tone="danger"
          eyebrow="Real orders"
          title="Close all intraday positions"
          busy={busy}
          onClose={() => setCloseOpen(false)}
          footer={
            <>
              <button type="button" className="secondary-button" disabled={busy} onClick={() => setCloseOpen(false)}>
                {closeResult ? "Done" : "Cancel"}
              </button>
              {!closeResult && (
                <button
                  type="button"
                  data-testid="close-all-confirm"
                  className="danger-button"
                  disabled={busy || closeReason.trim().length < 3 || closeConfirm.trim().toUpperCase() !== "CLOSE ALL"}
                  onClick={() =>
                    void act(async () => {
                      setCloseResult(await api.closeAll(closeReason.trim(), closeConfirm.trim()));
                    }, "Close all finished. Check the result and your broker app.")
                  }
                >
                  {busy ? "Closing…" : "Close everything now"}
                </button>
              )}
            </>
          }
        >
          {closeResult ? (
            <div className="space-y-3 text-sm text-slate-300" data-testid="close-all-result">
              <p className={closeResult.complete ? "text-emerald-300" : "text-rose-300"}>{closeResult.detail}</p>
              <ul className="space-y-1">
                {closeResult.lines.map((line) => (
                  <li key={`${line.symbol}-${line.action}`}>
                    <b>{line.symbol}</b>: {line.action} — {line.detail}
                  </li>
                ))}
                {closeResult.cancel_problems.map((problem) => (
                  <li key={problem} className="text-rose-300">
                    Cancel failed: {problem}
                  </li>
                ))}
              </ul>
              <p className="text-slate-500">Always confirm in the broker app that the account is flat.</p>
            </div>
          ) : (
            <div className="space-y-4 text-sm text-slate-300">
              <p>
                This engages the emergency stop, cancels every working intraday order, and sends a <b>MARKET</b> order
                to close every open intraday position at the broker. Delivery and swing holdings are not touched. A
                market order fills at whatever price is there.
              </p>
              <label className="field-label">
                Reason (at least 3 characters)
                <input className="field-input mt-1" value={closeReason} onChange={(event) => setCloseReason(event.target.value)} />
              </label>
              <label className="field-label">
                Type CLOSE ALL to confirm
                <input
                  data-testid="close-all-typed"
                  className="field-input mt-1"
                  value={closeConfirm}
                  onChange={(event) => setCloseConfirm(event.target.value)}
                />
              </label>
            </div>
          )}
        </Modal>
      )}

      {stopOpen && (
        <Modal
          tone="danger"
          eyebrow="Immediate halt"
          title="Engage emergency stop"
          busy={busy}
          onClose={() => setStopOpen(false)}
          footer={
            <>
              <button type="button" className="secondary-button" disabled={busy} onClick={() => setStopOpen(false)}>
                Cancel
              </button>
              <button
                type="button"
                className="danger-button"
                disabled={busy || stopReason.trim().length < 3}
                onClick={() => {
                  const clean = stopReason.trim();
                  if (clean.length < 3) return;
                  void act(async () => {
                    await api.emergencyStop(clean);
                    setStopOpen(false);
                  }, "Emergency stop engaged.");
                }}
              >
                {busy ? "Stopping…" : "Confirm emergency stop"}
              </button>
            </>
          }
        >
          <div className="space-y-4 text-sm text-slate-300">
            <p>
              This immediately stops the scanner, blocks all new automated or manual live submissions, and revokes any
              active live arming window. Existing broker positions must still be verified in your broker app.
            </p>
            <label className="field-label">
              Reason for stopping (at least 3 characters)
              <input
                className="field-input mt-1"
                placeholder="e.g. Unexpected slippage / broker outage"
                value={stopReason}
                onChange={(event) => setStopReason(event.target.value)}
              />
            </label>
          </div>
        </Modal>
      )}

      {asking === "resume" && (
        <ConfirmDialog
          title="Resume live orders?"
          action="Resume live orders"
          busy={busy}
          onClose={() => setAsking(null)}
          onConfirm={() => void act(() => api.armLive("Resumed from the trading card"), "Resumed.")}
        >
          Every strategy set to LIVE can send real orders to your broker again, without asking for each one.
        </ConfirmDialog>
      )}
      {asking === "clear" && (
        <ConfirmDialog
          title="Clear the emergency stop?"
          action="Clear emergency stop"
          busy={busy}
          onClose={() => setAsking(null)}
          onConfirm={() => void act(() => api.clearEmergencyStop(), "Emergency stop cleared.")}
        >
          The block on new live orders is lifted. Check the broker app first, and be sure the reason for the stop is gone.
        </ConfirmDialog>
      )}

      <p className="mt-4 text-xs leading-5 text-slate-600">
        Pause and emergency stop stay inside this application. Close all positions is the one control here that sends
        orders to your broker.
      </p>
    </article>
  );
}
