"use client";

import { type ReactNode, useCallback, useEffect, useState } from "react";

import { api, type ManualBook, type ManualHolding, type ManualOrder } from "../../components/api";
import { Modal } from "../../components/modal";
import { Paged } from "../../components/paged";
import { formatPrice } from "../../lib/formatting";
import { usePolling } from "../../lib/use-polling";
import { day, Empty, moment, Panel, type Props, rupees, said } from "./shared";
import { Field, Money, PaperBadge, ShareInput, TicketButton } from "./ticket";

const ADVICE = {
  HOLD: { label: "Hold", pill: "status-good" },
  BOOK: { label: "Book half", pill: "status-muted" },
  EXIT: { label: "Exit", pill: "status-bad" },
  REVIEW: { label: "Review", pill: "status-bad" },
};
const STANCE = { STRONG: "strong", RANGE: "sideways", WEAK: "weak" };
const PURPOSE = { ENTRY: "Buy", BOOK: "Book half", EXIT: "Sell", STOP: "Stop loss", TARGET: "Target" };
const STATUS = { PENDING: "Waiting", FILLED: "Done", CANCELLED: "Cancelled", EXPIRED: "Ended", HELD: "Held" };
const tone = (value: number) => (value >= 0 ? "text-emerald-300" : "text-rose-300");
const signed = (value: number) => `${value > 0 ? "+" : value < 0 ? "−" : ""}${rupees(Math.abs(value))}`;
const price = (value: number | null) => (value === null ? "—" : formatPrice(value));
const indiaToday = () => new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Kolkata" }).format(new Date());

type Work = (work: () => Promise<{ detail: string }>) => Promise<string | null>;

function useBook(onMessage: Props["onMessage"]) {
  const [data, setData] = useState<ManualBook | null>(null);
  const [failed, setFailed] = useState(false);
  const load = useCallback(async () => {
    try {
      setData(await api.manualBook());
      setFailed(false);
    } catch (error) {
      setFailed(true);
      onMessage(said(error, "Could not load the paper book"));
    }
  }, [onMessage]);
  useEffect(() => {
    void load();
  }, [load]);
  usePolling(load, 60000);
  /** Runs one change and reloads; returns why it was refused, if it was. */
  const act: Work = async (work) => {
    try {
      onMessage((await work()).detail);
      await load();
      return null;
    } catch (error) {
      return said(error, "It could not be done");
    }
  };
  return { data, load, act, waiting: failed ? <Empty>The paper book could not be loaded. It is asked for again every minute.</Empty> : <div className="skeleton h-40" aria-busy="true" /> };
}

function Tile({ label, children }: { label: string; children: ReactNode }) {
  return <div className="rounded-md border border-slate-800 p-3"><dt className="text-xs font-semibold text-slate-400">{label}</dt><dd className="mt-1 text-slate-200">{children}</dd></div>;
}

function Summary({ data }: { data: ManualBook }) {
  const { summary: s } = data;
  return (
    <Panel title="Money in use" action={<PaperBadge />} testId="manual-summary" note={`Paper holdings and waiting orders, against the desk's limits. The market is measured as ${STANCE[s.stance]}.`}>
      <dl className="grid grid-cols-2 gap-3 text-sm lg:grid-cols-4">
        <Tile label="Shares">{s.positions} of {s.max_positions}</Tile>
        <Tile label="Invested">{rupees(s.invested)} <span className="text-xs text-slate-400">of {rupees(s.invested_limit)}</span></Tile>
        <Tile label="Risk open">{rupees(s.open_risk)} <span className="text-xs text-slate-400">of {rupees(s.open_risk_limit)}</span></Tile>
        <Tile label="Sold this month"><span className={tone(s.month)}>{signed(s.month)}</span> <span className="text-xs text-slate-400">stops at −{rupees(s.month_limit)}</span></Tile>
      </dl>
    </Panel>
  );
}

// --- Holdings ----------------------------------------------------------------------------

type Asked = { kind: "BOOK" | "EXIT" | "LEVELS" | "REMOVE"; row: ManualHolding };

export function HoldingsTab({ isAdmin, onMessage }: Props) {
  const { data, act, waiting } = useBook(onMessage);
  const [asked, setAsked] = useState<Asked | null>(null);
  const [adding, setAdding] = useState(false);
  if (!data) return waiting;
  return (
    <div className="space-y-5" data-testid="manual-holdings">
      <Summary data={data} />
      <Panel
        title="Holdings"
        note={`Checked each evening from the day's closing prices${data.played_through ? `, last on ${day(data.played_through)}` : ""}. The advice follows fixed rules; you decide.`}
        action={isAdmin ? <button className="secondary-button" onClick={() => setAdding(true)}>Add a share I own</button> : null}
      >
        {data.holdings.length ? (
          <div className="grid gap-4 xl:grid-cols-2">{data.holdings.map((row) => <HoldingCard key={row.id} row={row} isAdmin={isAdmin} onAsk={(kind) => setAsked({ kind, row })} />)}</div>
        ) : <Empty>Nothing is held. Open a Paper Ticket from an idea.</Empty>}
      </Panel>
      <Panel title="Closed" testId="manual-closed">
        {data.closed.length ? (
          <Paged rows={data.closed} label="closed holdings">
            {(rows) => (
              <div className="table-scroll"><table className="terminal-table w-full">
                <thead><tr><th>Share</th><th>Kind</th><th>Bought</th><th>Quantity</th><th>At</th><th>Closed</th><th>Result after charges</th><th>Why</th></tr></thead>
                <tbody>
                  {rows.map((row) => (
                    <tr key={row.id}><td>{row.symbol}</td><td>{row.source === "PAPER" ? "Paper" : "Own"}</td><td>{day(row.entry_date)}</td><td>{row.bought_quantity}</td><td>{formatPrice(row.entry)}</td><td>{day(row.exit_date)}</td><td className={tone(row.pnl)}>{signed(row.pnl)}</td><td>{row.exit_reason}</td></tr>
                  ))}
                </tbody>
              </table></div>
            )}
          </Paged>
        ) : <Empty>None yet.</Empty>}
      </Panel>
      {asked ? <HoldingForm key={`${asked.kind}${asked.row.id}`} {...asked} act={act} onClose={() => setAsked(null)} /> : null}
      {adding ? <OwnForm act={act} onClose={() => setAdding(false)} /> : null}
    </div>
  );
}

function HoldingCard({ row, isAdmin, onAsk }: { row: ManualHolding; isAdmin: boolean; onAsk: (kind: Asked["kind"]) => void }) {
  const advice = ADVICE[row.advice?.action ?? "HOLD"];
  const own = row.source === "OWN";
  return (
    <article className="rounded-md border border-slate-800 p-4 text-sm" data-testid={`holding-${row.symbol}`}>
      <header className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="font-semibold text-white">{row.symbol} <span className="text-xs font-normal text-slate-400">{row.sector}</span></h3>
        <span className="status-pill status-muted">{own ? "Own, at your broker" : "Paper"}</span>{row.edited ? <span className="status-pill status-muted">Edited from AI plan</span> : null}
      </header>
      <p className="mt-3 break-words text-slate-300"><span className={`status-pill ${advice.pill}`}>{advice.label}</span> {row.advice?.why}</p>
      <dl className="mt-3 grid grid-cols-2 gap-3 sm:grid-cols-4">
        <Tile label="Held">{row.quantity} at {formatPrice(row.entry)}<br /><span className="text-xs text-slate-400">since {day(row.entry_date)}</span></Tile>
        <Tile label="Last close">{row.last ? <>{formatPrice(row.last.close)}<br /><span className="text-xs text-slate-400">{day(row.last.day)}</span></> : "Not yet"}</Tile>
        <Tile label="Stop loss / target"><span className="text-rose-300">{price(row.stop)}</span> / <span className="text-emerald-300">{price(row.target)}</span></Tile>
        <Tile label="Result so far"><span className={tone(row.pnl)}>{signed(row.pnl)}</span><br /><span className="text-xs text-slate-400">after {rupees(row.charges)} charges</span></Tile>
      </dl>
      {own ? <p className="mt-3 text-xs text-amber-300">The app does not sell this. Keep the stop loss placed at your broker.</p> : null}
      {row.selling ? <p className="mt-3 text-amber-300">A sale is waiting for the next open. It can be cancelled in Orders.</p> : null}
      {row.news.length ? (
        <ul className="mt-3 space-y-1 text-xs text-slate-400" aria-label="Recent news">
          {row.news.map((item) => <li key={item.id} className="break-words">{day(item.day)}: {item.headline} {item.url ? <a className="underline" href={item.url} target="_blank" rel="noopener noreferrer">Filing</a> : null}</li>)}
        </ul>
      ) : null}
      {isAdmin ? (
        <div className="mt-4 flex flex-wrap gap-2">
          {row.quantity > 1 ? <button className="secondary-button" disabled={row.selling} onClick={() => onAsk("BOOK")}>{own ? "Record a part sale" : "Book half"}</button> : null}
          <button className="secondary-button" disabled={row.selling} onClick={() => onAsk("EXIT")}>{own ? "Record full sale" : "Exit"}</button>
          <button className="secondary-button" onClick={() => onAsk("LEVELS")}>Change stop / target</button>
          {own && !row.sales.length ? <button className="secondary-button" onClick={() => onAsk("REMOVE")}>Remove</button> : null}
        </div>
      ) : null}
    </article>
  );
}

function Ask({ title, button, own, ready = true, work, act, onClose, children }: { title: string; button: string; own: boolean; ready?: boolean; work: () => Promise<{ detail: string }>; act: Work; onClose: () => void; children: ReactNode }) {
  const [busy, setBusy] = useState(false);
  const [refused, setRefused] = useState<string | null>(null);
  async function go() {
    setBusy(true);
    const why = await act(work);
    if (why === null) return onClose();
    setRefused(why);
    setBusy(false);
  }
  return (
    <Modal
      title={title}
      eyebrow={own ? "Your own record, nothing is sent to a broker" : <PaperBadge />}
      busy={busy}
      testId="manual-ask"
      onClose={onClose}
      footer={<><button className="secondary-button" disabled={busy} onClick={onClose}>Cancel</button><button className="primary-button" disabled={busy || !ready} onClick={() => void go()}>{button}</button></>}
    >
      <div className="space-y-4 text-sm text-slate-300">{children}{refused ? <p role="alert" className="text-rose-300">{refused}</p> : null}</div>
    </Modal>
  );
}

function HoldingForm({ kind, row, act, onClose }: Asked & { act: Work; onClose: () => void }) {
  const own = row.source === "OWN";
  const half = Math.floor(row.quantity / 2);
  const [quantity, setQuantity] = useState(String(half));
  const [sold, setSold] = useState("");
  const [soldOn, setSoldOn] = useState(indiaToday);
  const [stop, setStop] = useState(row.stop === null ? "" : String(row.stop));
  const [target, setTarget] = useState(row.target === null ? "" : String(row.target));
  const shared = { own, act, onClose };
  if (kind === "REMOVE") return <Ask {...shared} title={`Remove ${row.symbol}`} button="Remove" work={() => api.removeManualHolding(row.id)}><p>Use this only for a holding entered by mistake. If you sold it, record the sale instead.</p></Ask>;
  if (kind === "LEVELS") {
    return (
      <Ask {...shared} title={`Stop loss and target, ${row.symbol}`} button="Save" work={() => api.changeManualLevels(row.id, { stop: stop || null, target: target || null })}>
        <div className="grid gap-4 sm:grid-cols-2"><Money label="Stop loss (₹)" value={stop} onChange={setStop} /><Money label="Target (₹), if any" value={target} onChange={setTarget} /></div>
        <p>The stop loss can be moved up, never down. A change counts from the next session.{own ? " Change it at your broker too." : ""}</p>
      </Ask>
    );
  }
  const book = kind === "BOOK";
  if (!own) {
    return (
      <Ask {...shared} title={book ? `Book half of ${row.symbol}` : `Exit ${row.symbol}`} button={book ? `Sell ${half}` : `Sell all ${row.quantity}`} work={() => api.sellManualHolding(row.id, { purpose: kind })}>
        <p>{book ? half : row.quantity} shares will be sold at the next session&apos;s opening price.{book && row.stop !== null && row.stop < row.entry ? ` The stop loss of the rest moves up to your entry price, ${formatPrice(row.entry)}.` : ""}</p>
      </Ask>
    );
  }
  const count = book ? Number(quantity) : row.quantity;
  return (
    <Ask {...shared} title={`Record a sale of ${row.symbol}`} button="Save the sale" ready={Number(sold) > 0 && Boolean(soldOn) && Number.isInteger(count) && count > 0 && count <= row.quantity} work={() => api.sellManualHolding(row.id, { purpose: kind, quantity: count, price: sold, sold_on: soldOn })}>
      <div className="grid gap-4 sm:grid-cols-3">
        <Field label="Quantity"><input className="field-input" type="number" min="1" step="1" max={row.quantity} value={book ? quantity : String(row.quantity)} disabled={!book} onChange={(event) => setQuantity(event.target.value)} /></Field>
        <Money label="Sold at (₹)" value={sold} onChange={setSold} />
        <Field label="Day sold"><input className="field-input" type="date" min={row.entry_date} max={indiaToday()} value={soldOn} onChange={(event) => setSoldOn(event.target.value)} /></Field>
      </div>
      <p>Sell it at your broker first. This only keeps the record.</p>
    </Ask>
  );
}

function OwnForm({ act, onClose }: { act: Work; onClose: () => void }) {
  const [symbol, setSymbol] = useState("");
  const [quantity, setQuantity] = useState("");
  const [paid, setPaid] = useState("");
  const [bought, setBought] = useState(indiaToday);
  const [stop, setStop] = useState("");
  const [target, setTarget] = useState("");
  const ready = Boolean(symbol.trim() && bought) && Number(paid) > 0 && Number.isInteger(Number(quantity)) && Number(quantity) > 0;
  return (
    <Ask title="Add a share I own" button="Add" own ready={ready} act={act} onClose={onClose} work={() => api.addManualHolding({ symbol: symbol.trim(), quantity: Number(quantity), price: paid, bought_on: bought, stop: stop || null, target: target || null })}>
      <div className="grid gap-4 sm:grid-cols-2">
        <ShareInput value={symbol} onChange={setSymbol} />
        <Field label="Quantity"><input className="field-input" type="number" min="1" step="1" value={quantity} onChange={(event) => setQuantity(event.target.value)} /></Field>
        <Money label="Bought at (₹)" value={paid} onChange={setPaid} />
        <Field label="Day bought"><input className="field-input" type="date" max={indiaToday()} value={bought} onChange={(event) => setBought(event.target.value)} /></Field>
        <Money label="Stop loss (₹), if any" value={stop} onChange={setStop} />
        <Money label="Target (₹), if any" value={target} onChange={setTarget} />
      </div>
      <p>The app checks it once a day and advises. It never sells it, and it does not count in the paper limits. Place the stop loss at your broker.</p>
    </Ask>
  );
}

// --- Orders ------------------------------------------------------------------------------

export function OrdersTab({ isAdmin, onMessage }: Props) {
  const { data, load, act, waiting } = useBook(onMessage);
  if (!data) return waiting;
  const cancel = async (order: ManualOrder) => {
    const refused = await act(() => api.cancelManualOrder(order.id));
    if (refused) onMessage(refused);
  };
  return (
    <div className="space-y-5" data-testid="manual-orders">
      <Summary data={data} />
      <Panel
        title="Waiting orders"
        testId="manual-waiting"
        note="Played each evening on the day's prices. An order counts only for sessions that open after you place it."
        action={isAdmin ? <TicketButton label="New paper ticket" onMessage={onMessage} onPlaced={() => void load()} /> : null}
      >
        {data.orders.length ? (
          <div className="table-scroll"><table className="terminal-table w-full">
            <thead><tr><th>Share</th><th>Order</th><th>Quantity</th><th>Price</th><th>Stop loss</th><th>Target</th><th>Placed</th><th>Ends</th><th>Action</th></tr></thead>
            <tbody>
              {data.orders.map((row) => (
                <tr key={row.id}>
                  <td>{row.symbol}</td><td>{PURPOSE[row.purpose]}</td><td>{row.quantity}</td><td>{row.price === null ? "Next open" : `${row.order_type === "TRIGGER" ? "Rises to" : "Falls to"} ${formatPrice(row.price)}`}</td>
                  <td>{price(row.stop)}</td><td>{price(row.target)}</td><td>{moment(row.submitted_at)}</td><td>{day(row.expires_on)}</td>
                  <td>{row.cancelling ? "Ends with that day" : isAdmin ? <button className="secondary-button" aria-label={`Cancel the order for ${row.symbol}`} onClick={() => void cancel(row)}>Cancel</button> : "—"}</td>
                </tr>
              ))}
            </tbody>
          </table></div>
        ) : <Empty>No order is waiting.</Empty>}
      </Panel>
      <Panel title="Earlier orders" testId="manual-order-history">
        {data.order_history.length ? (
          <Paged rows={data.order_history} label="orders">
            {(rows) => (
              <div className="table-scroll"><table className="terminal-table w-full">
                <thead><tr><th>Share</th><th>Order</th><th>Result</th><th>Quantity</th><th>Price</th><th>Day</th><th>Charges</th><th>Why</th></tr></thead>
                <tbody>
                  {rows.map((row) => (
                    <tr key={row.id}><td>{row.symbol}{row.edited ? <><br /><span className="text-xs text-amber-300">Edited from AI plan</span></> : null}</td><td>{PURPOSE[row.purpose]}</td><td>{STATUS[row.status]}</td><td>{row.quantity}</td><td>{price(row.filled_price)}</td><td>{day(row.filled_on)}</td><td>{row.charges === null ? "—" : rupees(row.charges)}</td><td>{row.reason ?? "You approved it."}</td></tr>
                  ))}
                </tbody>
              </table></div>
            )}
          </Paged>
        ) : <Empty>None yet.</Empty>}
      </Panel>
    </div>
  );
}
