"use client";

import { Check, X } from "lucide-react";
import { type ReactNode, useEffect, useState } from "react";

import { api, type ManualIdea, type ManualReview, type ManualShare, type ManualTicket } from "../../components/api";
import { Modal } from "../../components/modal";
import { formatPrice } from "../../lib/formatting";
import { day, type Props, rupees, said } from "./shared";

/** The paper ticket: fill in, see it against every limit, review, submit. The limits are the server's; none is worked out here. */

export const PaperBadge = () => <span className="status-pill status-good uppercase">Paper, no real money</span>;

export function Field({ label, children }: { label: string; children: ReactNode }) {
  return <label className="block"><span className="field-label mb-1">{label}</span>{children}</label>;
}

export function Money({ label, value, onChange, disabled }: { label: string; value: string; onChange: (value: string) => void; disabled?: boolean }) {
  return <Field label={label}><input className="field-input" type="number" inputMode="decimal" min="0" step="0.05" value={value} disabled={disabled} onChange={(event) => onChange(event.target.value)} /></Field>;
}

export function ShareInput({ value, onChange, disabled }: { value: string; onChange: (value: string) => void; disabled?: boolean }) {
  const [shares, setShares] = useState<ManualShare[]>([]);
  useEffect(() => {
    // Only a help for typing: without the list the server still says whether the share is known.
    api.manualShares().then(setShares).catch(() => setShares([]));
  }, []);
  return (
    <Field label="Share">
      <input className="field-input" list="manual-shares" autoComplete="off" value={value} disabled={disabled} onChange={(event) => onChange(event.target.value.toUpperCase())} />
      <datalist id="manual-shares">{shares.map((share) => <option key={share.symbol} value={share.symbol}>{share.name}</option>)}</datalist>
    </Field>
  );
}

const TYPES: { id: ManualTicket["order_type"]; label: string; help: string }[] = [
  { id: "MARKET", label: "Market: buy at the next open", help: "Bought at the next session's opening price." },
  { id: "TRIGGER", label: "Trigger: buy when it rises to a price", help: "Bought when the price rises to yours." },
  { id: "LIMIT", label: "Limit: buy when it falls to a price", help: "Bought when the price falls to yours." },
];

const text = (value: number | null | undefined) => (value === null || value === undefined ? "" : String(value));

export function TicketButton({ idea, onMessage, onPlaced, label = "Paper Ticket" }: { idea?: ManualIdea; label?: string; onPlaced?: () => void } & Pick<Props, "onMessage">) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <button className="primary-button" onClick={() => setOpen(true)}>{label}</button>
      {open ? <TicketForm idea={idea} onMessage={onMessage} onClose={() => setOpen(false)} onPlaced={onPlaced} /> : null}
    </>
  );
}

function TicketForm({ idea, onMessage, onClose, onPlaced }: { idea?: ManualIdea; onClose: () => void; onPlaced?: () => void } & Pick<Props, "onMessage">) {
  const [symbol, setSymbol] = useState(idea?.symbol ?? "");
  const [type, setType] = useState<ManualTicket["order_type"]>(idea?.entry_type ?? "MARKET");
  const [price, setPrice] = useState(idea?.entry_type === "MARKET" ? "" : text(idea?.entry));
  const [stop, setStop] = useState(text(idea?.stop));
  const [target, setTarget] = useState(text(idea?.target));
  const [quantity, setQuantity] = useState(text(idea?.detail.quantity || 1));
  const [answer, setAnswer] = useState<{ key: string; review?: ManualReview; error?: string } | null>(null);
  const [reviewing, setReviewing] = useState(false);
  const [sending, setSending] = useState(false);

  const complete = symbol.trim() && Number(stop) > 0 && Number.isInteger(Number(quantity)) && Number(quantity) > 0 && (type === "MARKET" || Number(price) > 0);
  const key = complete
    ? JSON.stringify({ symbol: symbol.trim(), order_type: type, price: type === "MARKET" ? null : price, stop, target: target || null, quantity: Number(quantity), idea_id: idea?.id ?? null } satisfies ManualTicket)
    : "";

  useEffect(() => {
    if (!key) return;
    let current = true;
    const timer = window.setTimeout(() => {
      api.reviewManualTicket(JSON.parse(key) as ManualTicket).then(
        (review) => current && setAnswer({ key, review }),
        (error) => current && setAnswer({ key, error: said(error, "Could not check the ticket") }),
      );
    }, 400);
    return () => {
      current = false;
      window.clearTimeout(timer);
    };
  }, [key]);

  // An answer for an earlier version of the form is never shown as this one's.
  const fresh = answer && answer.key === key ? answer : null;
  const review = fresh?.review;
  const ready = Boolean(review && !review.blocks.length);

  async function submit() {
    setSending(true);
    try {
      onMessage((await api.approveManualTicket(JSON.parse(key) as ManualTicket)).detail);
      onPlaced?.();
      onClose();
    } catch (error) {
      setAnswer({ key, error: said(error, "Could not place the paper order") });
      setReviewing(false);
      setSending(false);
    }
  }

  return (
    <Modal
      wide
      title={reviewing ? "Check and approve" : "Paper ticket"}
      eyebrow={<PaperBadge />}
      testId="manual-ticket"
      busy={sending}
      onClose={onClose}
      footer={
        reviewing ? (
          <>
            <button className="secondary-button" disabled={sending} onClick={() => setReviewing(false)}>Back</button>
            <button className="primary-button" disabled={sending || !ready} onClick={() => void submit()}>{sending ? "Submitting…" : "Submit & Approve"}</button>
          </>
        ) : (
          <>
            <button className="secondary-button" onClick={onClose}>Cancel</button>
            <button className="primary-button" disabled={!ready} onClick={() => setReviewing(true)}>Review</button>
          </>
        )
      }
    >
      <div className="space-y-4 text-sm">
        {reviewing && review ? (
          <p className="text-base text-slate-200" data-testid="ticket-sentence">
            Buy <b>{review.quantity} {review.share.symbol}</b> {type === "MARKET" ? `at the next open, near ${formatPrice(review.entry)}` : `when it ${type === "TRIGGER" ? "rises" : "falls"} to ${formatPrice(review.entry)}`}. Stop loss {formatPrice(Number(stop))}, {target ? `target ${formatPrice(Number(target))}` : "no target"}.
          </p>
        ) : (
          <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
            <ShareInput value={symbol} onChange={setSymbol} disabled={Boolean(idea)} />
            <Field label="Order">
              <select className="field-input" value={type} onChange={(event) => setType(event.target.value as ManualTicket["order_type"])}>
                {TYPES.map((row) => <option key={row.id} value={row.id}>{row.label}</option>)}
              </select>
            </Field>
            {type === "MARKET" ? null : <Money label="Entry price (₹)" value={price} onChange={setPrice} />}
            <Money label="Stop loss (₹)" value={stop} onChange={setStop} />
            <Money label="Target (₹), if any" value={target} onChange={setTarget} />
            <Field label="Quantity"><input className="field-input" type="number" inputMode="numeric" min="1" step="1" value={quantity} onChange={(event) => setQuantity(event.target.value)} /></Field>
          </div>
        )}
        {review && !reviewing && review.suggested !== review.quantity ? (
          <p className="text-slate-300">
            The limits allow up to <b>{review.suggested}</b> shares.{" "}
            {review.suggested > 0 ? <button className="underline" onClick={() => setQuantity(String(review.suggested))}>Use {review.suggested}</button> : null}
          </p>
        ) : null}
        {fresh?.error ? <p role="alert" className="text-rose-300">{fresh.error}</p> : null}
        {review ? <Numbers review={review} type={type} /> : fresh?.error ? null : <p className="text-slate-400" aria-live="polite">{key ? "Checking against the limits…" : "Fill in the share, the stop loss and the quantity."}</p>}
      </div>
    </Modal>
  );
}

function Numbers({ review, type }: { review: ManualReview; type: ManualTicket["order_type"] }) {
  const facts: [string, ReactNode][] = [
    ["Last price", <>{formatPrice(review.last.price)} <span className="text-xs text-slate-400">{day(review.last.day)}</span></>],
    ["Amount", <>{rupees(review.amount)} <span className="text-xs text-slate-400">{review.capital_percent.toFixed(1)}% of capital</span></>],
    ["Loss at the stop", <span key="risk" className="text-rose-300">{rupees(review.risk)}</span>],
    ["Charges, both ways", rupees(review.charges)],
    ["Target pays", review.reward === null ? "No target" : `${review.reward.toFixed(1)}× the risk`],
  ];
  return (
    <div className="space-y-4" data-testid="ticket-numbers">
      <dl className="grid grid-cols-2 gap-3 lg:grid-cols-5">
        {facts.map(([label, value]) => <div key={label} className="rounded-md border border-slate-800 p-3"><dt className="text-xs font-semibold text-slate-400">{label}</dt><dd className="mt-1 text-slate-200">{value}</dd></div>)}
      </dl>
      {review.edited?.length ? (
        <p className="rounded-md border border-amber-500/40 p-3 text-amber-300" role="status" data-testid="ticket-edited">
          <b>Edited from AI plan:</b> {review.edited.join(", ")}. The scorecard counts this trade apart from the AI&apos;s own.
        </p>
      ) : null}
      {review.blocks.length ? <ul role="alert" className="space-y-1 text-rose-300">{review.blocks.map((row) => <li key={row}>{row}</li>)}</ul> : null}
      {review.warnings.length ? <ul className="space-y-1 text-amber-300">{review.warnings.map((row) => <li key={row} className="break-words">{row}</li>)}</ul> : null}
      <ul className="grid gap-x-6 gap-y-2 sm:grid-cols-2" aria-label="Limits">
        {review.checks.map((row) => (
          <li key={row.id} className="flex items-start justify-between gap-3">
            <span className="inline-flex items-start gap-2 text-slate-300">
              {row.ok ? <Check aria-label="Inside the limit" className="mt-0.5 h-4 w-4 shrink-0 text-emerald-300" /> : <X aria-label="Over the limit" className="mt-0.5 h-4 w-4 shrink-0 text-rose-300" />}
              {row.label}
            </span>
            <span className={row.ok ? "text-right text-slate-400" : "text-right text-rose-300"}>{rupees(row.used)} of {rupees(row.limit)}</span>
          </li>
        ))}
      </ul>
      <p className="text-xs text-slate-400">
        {TYPES.find((row) => row.id === type)?.help} {review.first_session ? `First session: ${day(review.first_session)}. It ends on ${day(review.expires_on)} if not bought.` : ""} Filled each evening from the day&apos;s prices; the stop loss and the target are then watched for you.
      </p>
    </div>
  );
}
