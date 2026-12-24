"use client";

import { AlertTriangle, ArrowRight, Save } from "lucide-react";
import { type ReactNode, useCallback, useEffect, useState } from "react";

import {
  api,
  type DeskChange,
  type DeskMode,
  type DeskSettings,
  type DesksView,
  type EffectiveLimits,
  type ExecutionApprovalMode,
  type SwingSettingsView,
} from "../../components/api";
import { DESK_MODES, allowsLive, deskOutcome, routeName, type Desk } from "../../lib/desks";
import { formatIstTimestamp } from "../../lib/formatting";
import { type Change, ChangesModal, SettingsSection, Tile } from "./settings-ui";

type Notify = (message: string, kind?: "success" | "error" | "info") => void;

const TITLES: Record<Desk, string> = { intraday: "Intraday desk", swing: "Swing desk" };
/** One choice for "where", so a broker and an account can never be picked apart. */
const ROUTES = ["NONE", "UPSTOX:1", "UPSTOX:2", "FIRSTOCK", "FYERS"];
const APPROVALS: Record<ExecutionApprovalMode, string> = {
  AUTOMATIC: "Send it without asking",
  TELEGRAM_APPROVAL: "Ask me on Telegram",
  DISABLED: "Send nothing",
};

const routeOf = (desk: Pick<DeskSettings, "broker" | "account">) =>
  desk.broker === "UPSTOX" ? `UPSTOX:${desk.account}` : desk.broker;

/**
 * Settings > Desks & Trading. One card for the market data, one per desk, each
 * saved on its own: a change to one never moves another. The server enforces
 * all of it; this screen says what it will do before it is saved.
 */
export function DesksForm({
  isAdmin,
  onMessage,
  onOpen,
}: {
  isAdmin: boolean;
  onMessage: Notify;
  onOpen?: (page: string, tab: string | null) => void;
}) {
  const [view, setView] = useState<DesksView | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  const [limits, setLimits] = useState<EffectiveLimits | null>(null);
  const [swing, setSwing] = useState<SwingSettingsView | null>(null);

  const load = useCallback(async () => {
    try {
      setView(await api.desks());
      setFailed(null);
    } catch (error) {
      setFailed(error instanceof Error ? error.message : "Could not load the desks");
    }
  }, []);

  useEffect(() => {
    void load();
    void api.settingsCatalog().then((catalog) => setLimits(catalog.effective)).catch(() => undefined);
    void api.swingSettings().then(setSwing).catch(() => undefined);
  }, [load]);

  async function save(desk: Desk, change: DeskChange): Promise<boolean> {
    try {
      setView(await api.saveDesk(desk, change));
      onMessage(`${TITLES[desk]} saved.`, "success");
      window.dispatchEvent(new Event("sidra:controls-saved"));
      return true;
    } catch (error) {
      onMessage(error instanceof Error ? error.message : "Could not save the desk", "error");
      return false;
    }
  }

  if (!view) {
    return (
      <div className="panel mt-6 max-w-6xl p-5">
        {failed ? (
          <p className="text-sm text-rose-300">
            {failed}{" "}
            <button type="button" className="secondary-button ml-2 py-1.5 text-xs" onClick={() => void load()}>
              Try again
            </button>
          </p>
        ) : (
          <div className="skeleton h-40" />
        )}
      </div>
    );
  }

  const shared =
    allowsLive(view.intraday.mode) && allowsLive(view.swing.mode) &&
    view.intraday.broker !== "NONE" && routeOf(view.intraday) === routeOf(view.swing);
  const rupees = (value: number | string) => `₹${Number(value).toLocaleString("en-IN")}`;

  return (
    <section className="mt-6 max-w-6xl space-y-5" data-testid="settings-general">
      {view.change_blocked && (
        <p className="glass-inset rounded-md p-3 text-xs leading-5 text-slate-300" data-testid="desk-routes-blocked">
          Accounts and brokers cannot change now: {view.change_blocked} Off and Paper only can be chosen at any time.
        </p>
      )}

      <MarketDataCard view={view} isAdmin={isAdmin} onMessage={onMessage} onChanged={load} />

      <div className="grid gap-5 lg:grid-cols-2">
        {(["intraday", "swing"] as const).map((desk) => (
          <DeskCard
            // A saved change redraws the card from what the server stored.
            key={`${desk}:${view[desk].mode}:${routeOf(view[desk])}:${view.approval_mode}`}
            desk={desk}
            view={view}
            isAdmin={isAdmin}
            shared={shared}
            onSave={(change) => save(desk, change)}
            onOpen={onOpen ? () => onOpen("settings", desk) : undefined}
            tiles={
              desk === "intraday"
                ? limits && [
                    ["Capital", rupees(limits.capital)],
                    ["Risk a trade", `₹${limits.planned_risk_per_trade}`],
                    ["Trades a day", `${limits.effective_trade_ceiling}`],
                    ["Daily loss stop", `₹${limits.daily_loss_limit}`],
                  ]
                : swing && [
                    ["Paper capital", rupees(Number(swing.settings.find((s) => s.key === "capital")?.value ?? 0))],
                    ["Risk a trade", rupees(swing.effective.risk_per_trade)],
                    ["Open positions", `${swing.settings.find((s) => s.key === "max_open_positions")?.value ?? "-"}`],
                    ["Open-risk cap", rupees(swing.effective.heat_cap)],
                  ]
            }
          />
        ))}
      </div>

      <SettingsSection
        testId="desk-portfolio"
        title="Monthly portfolio"
        actions={
          onOpen && (
            <button type="button" className="secondary-button py-1.5 text-xs" onClick={() => onOpen("portfolio", "live")}>
              Open portfolio settings
              <ArrowRight className="h-3.5 w-3.5" />
            </button>
          )
        }
      >
        <p className="text-sm leading-6 text-slate-300">
          Its switch and its broker are on its own page. Only if it is set there to send orders itself do they go where the swing desk&apos;s do.
        </p>
      </SettingsSection>
    </section>
  );
}

function MarketDataCard({
  view,
  isAdmin,
  onMessage,
  onChanged,
}: {
  view: DesksView;
  isAdmin: boolean;
  onMessage: Notify;
  onChanged: () => Promise<void>;
}) {
  const [asking, setAsking] = useState(false);
  const current = view.market_data_account;
  const other = current === "1" ? "2" : "1";
  const account = view.accounts.find((item) => item.account === current);

  async function change(reason: string): Promise<boolean> {
    try {
      await api.switchUpstoxAccount(other, reason);
      onMessage(`Market data now comes from Upstox Account ${other}. Log in to it before the next session.`, "success");
      window.dispatchEvent(new Event("sidra:controls-saved"));
      await onChanged();
      return true;
    } catch (error) {
      onMessage(error instanceof Error ? error.message : "Could not change the market data account", "error");
      return false;
    }
  }

  return (
    <SettingsSection
      testId="desk-market-data"
      title="Market data"
      hint="Candles and live prices for both desks, paper and live. Only Upstox can supply them. Changing this moves no desk's orders."
      actions={
        isAdmin && (
          <button
            type="button"
            className="secondary-button py-1.5 text-xs"
            disabled={Boolean(view.change_blocked)}
            onClick={() => setAsking(true)}
          >
            Use Account {other}
          </button>
        )
      }
    >
      <p className="text-sm font-semibold text-white">Upstox Account {current}</p>
      <p className="mt-1 text-xs leading-5 text-slate-400">
        {account?.logged_in_until ? `Logged in until ${formatIstTimestamp(account.logged_in_until)}.` : "Not logged in now."}{" "}
        This account must log in every trading day, for paper trading too.
      </p>
      {!account?.auto_login_ready && (
        <Warning>Morning auto-login is not set for this account. Without a login there are no prices and no trades.</Warning>
      )}
      {asking && (
        <ChangesModal
          title={`Take market data from Account ${other}?`}
          changes={[{ key: "data", label: "Market data", from: `Upstox Account ${current}`, to: `Upstox Account ${other}` }]}
          warning={`Account ${other} must log in before the next session. Both desks keep the accounts their orders go to.`}
          requireReason
          onConfirm={change}
          onClose={() => setAsking(false)}
        />
      )}
    </SettingsSection>
  );
}

function DeskCard({
  desk,
  view,
  isAdmin,
  shared,
  tiles,
  onSave,
  onOpen,
}: {
  desk: Desk;
  view: DesksView;
  isAdmin: boolean;
  shared: boolean;
  tiles: string[][] | null;
  onSave: (change: DeskChange) => Promise<boolean>;
  onOpen?: () => void;
}) {
  const saved = view[desk];
  const [mode, setMode] = useState<DeskMode>(saved.mode);
  const [route, setRoute] = useState(routeOf(saved));
  const [approval, setApproval] = useState(view.approval_mode);
  const [reviewing, setReviewing] = useState(false);

  const [broker, account] = route.split(":") as [DeskSettings["broker"], ("1" | "2") | undefined];
  const next: DeskSettings = { ...saved, mode, broker, account: account ?? saved.account };
  const moved = route !== routeOf(saved);
  const approvalChanged = desk === "intraday" && approval !== view.approval_mode;
  const modeName = (value: DeskMode) => DESK_MODES.find((item) => item.mode === value)?.label ?? value;

  const changes: Change[] = [
    ...(mode !== saved.mode ? [{ key: "mode", label: "This desk may trade", from: modeName(saved.mode), to: modeName(mode) }] : []),
    ...(moved ? [{ key: "route", label: "Real orders go to", from: routeName(routeOf(saved)), to: routeName(route) }] : []),
    ...(approvalChanged
      ? [{ key: "approval", label: "Before each real order", from: APPROVALS[view.approval_mode], to: APPROVALS[approval] }]
      : []),
  ];
  // The same rule the server applies: ask when real orders become possible, go somewhere new, or need less asking.
  const opensRealMoney =
    allowsLive(mode) && broker !== "NONE" &&
    (!allowsLive(saved.mode) || moved || (approvalChanged && approval !== "DISABLED"));

  const change: DeskChange = {
    ...(mode !== saved.mode ? { mode } : {}),
    ...(moved ? { broker, ...(account ? { account } : {}) } : {}),
    ...(approvalChanged ? { approval_mode: approval } : {}),
    ...(opensRealMoney ? { confirm_live: true } : {}),
  };

  return (
    <SettingsSection
      testId={`desk-${desk}`}
      title={TITLES[desk]}
      actions={
        onOpen && (
          <button type="button" className="secondary-button py-1.5 text-xs" onClick={onOpen}>
            Capital and limits
            <ArrowRight className="h-3.5 w-3.5" />
          </button>
        )
      }
    >
      <div role="radiogroup" aria-label={`${TITLES[desk]} may trade`} className="grid grid-cols-2 gap-2 sm:grid-cols-4">
        {DESK_MODES.map((item) => (
          <button
            key={item.mode}
            type="button"
            role="radio"
            aria-checked={mode === item.mode}
            disabled={!isAdmin}
            onClick={() => setMode(item.mode)}
            className={`rounded-md border px-2 py-2 text-xs font-semibold transition ${
              mode === item.mode
                ? "border-[var(--primary)] bg-[var(--primary-soft)] text-[var(--primary)]"
                : "border-slate-700 text-slate-400 hover:border-slate-500 hover:text-slate-200"
            }`}
          >
            {item.label}
          </button>
        ))}
      </div>
      <p className="mt-3 text-sm leading-6 text-slate-300" data-testid={`desk-${desk}-outcome`}>
        {deskOutcome(desk, next, view.swing_live_on)}
      </p>

      <div className="mt-4 grid gap-3 sm:grid-cols-2">
        <label className="field-label">
          Real orders go to
          <select className="field-input mt-1" value={route} disabled={!isAdmin} onChange={(event) => setRoute(event.target.value)}>
            {ROUTES.map((value) => (
              // Stopping real orders is always allowed; sending them somewhere new is not.
              <option key={value} value={value} disabled={Boolean(view.change_blocked) && value !== "NONE" && value !== routeOf(saved)}>
                {routeName(value)}
              </option>
            ))}
          </select>
        </label>
        {desk === "intraday" ? (
          <label className="field-label">
            Before each real order
            <select
              className="field-input mt-1"
              value={approval}
              disabled={!isAdmin}
              onChange={(event) => setApproval(event.target.value as ExecutionApprovalMode)}
            >
              {Object.entries(APPROVALS).map(([value, label]) => (
                <option key={value} value={value}>
                  {label}
                </option>
              ))}
            </select>
          </label>
        ) : (
          <div className="field-label">
            Before each real order
            <p className="mt-1 py-2 text-sm font-normal normal-case tracking-normal text-slate-300">Always asks you, on Swing › Live</p>
          </div>
        )}
      </div>

      {!changes.length && saved.broker !== "NONE" && (
        <p className="mt-3 text-xs leading-5 text-slate-400" data-testid={`desk-${desk}-login`}>
          {saved.needs_login
            ? `${routeName(routeOf(saved))} must log in every trading day.`
            : `No login needed on ${routeName(routeOf(saved))} for this desk now.`}
        </p>
      )}
      {shared && !changes.length && (
        <Warning>Both desks send real orders to the same account, so they share its money.</Warning>
      )}
      {tiles && (
        <div className="mt-4 grid grid-cols-2 gap-3">
          {tiles.map(([label, value]) => (
            <Tile key={label} label={label} value={value} />
          ))}
        </div>
      )}

      {changes.length > 0 && (
        <div className="mt-4 flex justify-end gap-2">
          <button
            type="button"
            className="secondary-button py-2"
            onClick={() => {
              setMode(saved.mode);
              setRoute(routeOf(saved));
              setApproval(view.approval_mode);
            }}
          >
            Discard
          </button>
          <button type="button" className="primary-button py-2" onClick={() => setReviewing(true)}>
            <Save className="h-4 w-4" />
            Save {TITLES[desk].toLowerCase()}
          </button>
        </div>
      )}
      {reviewing && (
        <ChangesModal
          title={opensRealMoney ? "Allow real orders with real money?" : `Save the ${TITLES[desk].toLowerCase()}?`}
          changes={changes}
          tone={opensRealMoney ? "danger" : "warning"}
          confirmLabel={opensRealMoney ? "Yes, allow real orders" : "Save changes"}
          warning={
            <>
              {deskOutcome(desk, next, view.swing_live_on)}
              {!allowsLive(mode) && allowsLive(saved.mode) && " Real positions already open keep their stops and exits."}
            </>
          }
          onConfirm={() => onSave(change)}
          onClose={() => setReviewing(false)}
        />
      )}
    </SettingsSection>
  );
}

function Warning({ children }: { children: ReactNode }) {
  return (
    <p className="mt-3 flex gap-2 rounded-md border border-amber-500/30 bg-amber-950/20 p-3 text-xs leading-5 text-amber-100">
      <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-300" />
      <span>{children}</span>
    </p>
  );
}
