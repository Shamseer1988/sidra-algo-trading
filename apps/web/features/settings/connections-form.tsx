"use client";

import { ArrowLeftRight, CheckCircle2, KeyRound, LogIn, RefreshCw, Save, ShieldCheck, TimerReset, XCircle } from "lucide-react";
import { useEffect, useState } from "react";

import { api, type BrokerAccount, type ConnectionCheck, type ConnectionsView, type CredentialField } from "../../components/api";
import { Hint } from "../../components/hint";
import { BrokerGuide } from "./broker-guides";
import { Modal } from "../../components/modal";
import { formatIstTimestamp } from "../../lib/formatting";
import { ProviderCard, SettingsSection } from "./settings-ui";

/**
 * Settings > Connections: the broker account and the Telegram bot, set up from the screen.
 *
 * Secrets go one way. A saved secret is shown as "Set", an identifier by its
 * last characters, and the boxes always start empty: typing replaces, leaving
 * a box empty keeps what is there. Each field says where its value comes from
 * -- this screen, or the server's file -- so nobody wonders which one is used.
 */

export function ConnectionsForm({ isAdmin, onMessage }: { isAdmin: boolean; onMessage: (message: string) => void }) {
  const [view, setView] = useState<ConnectionsView | null>(null);
  const [open, setOpen] = useState<"upstox" | "fyers" | "firstock" | "zerodha" | "telegram" | null>(null);

  useEffect(() => {
    void api
      .connections()
      .then(setView)
      .catch((error: unknown) => onMessage(error instanceof Error ? error.message : "Could not load connections"));
  }, [onMessage]);

  if (!view) return <div className="panel mt-6 max-w-6xl p-5"><div className="skeleton h-40" /></div>;

  const upstox = view.upstox;
  return (
    <div className="mt-6 grid max-w-6xl gap-5">
      {!view.encryption_ready && (
        <p className="rounded-md border border-amber-500/30 bg-amber-950/20 p-4 text-sm text-amber-100" data-testid="no-server-key">
          The server has no encryption key yet, so credentials cannot be saved from this screen. This is a one-time server
          setup step (UPSTOX_TOKEN_ENCRYPTION_KEY); until then the values in the server&apos;s file are used.
        </p>
      )}
      <SettingsSection
        eyebrow="Brokers"
        title="Broker accounts"
        hint="The broker that places live orders and supplies market data. Secrets are stored encrypted and never shown again once saved; leaving a box empty keeps what is there."
      >
        <div className="grid gap-3 md:grid-cols-3">
          <ProviderCard
            testId="broker-upstox"
            name="Upstox"
            monogram="UP"
            tagline={`Live orders and market data · ${view.upstox.label} active`}
            onOpen={() => setOpen("upstox")}
            actionLabel="Configure Upstox"
            status={
              <>
                <StatusChip ok={upstox.login_ready} yes="App keys set" no="App keys missing" />
                <StatusChip ok={Boolean(upstox.token_valid_until)} yes="Logged in today" no="Not logged in" />
                <StatusChip ok={upstox.auto_login_ready} yes="Auto-login on" no="Auto-login off" />
              </>
            }
          />
          <ProviderCard
            testId="broker-fyers"
            name="Fyers"
            monogram="FY"
            tone="violet"
            tagline="Login, checks, orders (untested live)"
            onOpen={() => setOpen("fyers")}
            actionLabel="Configure Fyers"
            status={
              <>
                <StatusChip ok={view.fyers.login_ready} yes="App keys set" no="App keys missing" />
                <StatusChip ok={Boolean(view.fyers.token_valid_until)} yes="Logged in today" no="Not logged in" />
                <StatusChip ok={view.fyers.auto_refresh_ready} yes="Morning refresh on" no="Morning refresh off" />
              </>
            }
          />
          <ProviderCard
            testId="broker-firstock"
            name="Firstock"
            monogram="FS"
            tone="amber"
            tagline="Login, checks, orders (untested live)"
            onOpen={() => setOpen("firstock")}
            actionLabel="Configure Firstock"
            status={<StatusChip ok={view.firstock.login_ready} yes="Login details set" no="Login details missing" />}
          />
          <ProviderCard
            testId="broker-zerodha"
            name="Zerodha"
            monogram="ZD"
            tone="sky"
            tagline="Read-only: holdings and fills for the monthly SIP desk"
            onOpen={() => setOpen("zerodha")}
            actionLabel="Configure Zerodha"
            status={
              <>
                <StatusChip ok={view.zerodha.login_ready} yes="App keys set" no="App keys missing" />
                <StatusChip ok={Boolean(view.zerodha.token_valid_until)} yes="Logged in today" no="Not logged in" />
              </>
            }
          />
        </div>
      </SettingsSection>

      <SettingsSection
        eyebrow="Brokers"
        title="Who does what"
        hint="Which broker each job uses today. The live broker is a trading setting (Settings), not changed here; per-desk routing comes in a later phase."
      >
        <div className="overflow-x-auto" data-testid="broker-roles">
          <table className="w-full text-left text-sm">
            <thead className="text-xs uppercase tracking-wide text-slate-500">
              <tr>
                <th className="py-2 pr-4">Job</th>
                <th className="py-2 pr-4">Broker</th>
                <th className="py-2">Note</th>
              </tr>
            </thead>
            <tbody>
              {view.roles.map((role) => (
                <tr key={role.job} className="border-t border-slate-800">
                  <td className="py-2 pr-4 font-semibold text-white">{role.job}</td>
                  <td className="py-2 pr-4 text-slate-200">{role.broker}</td>
                  <td className="py-2 text-xs text-slate-400">{role.note}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </SettingsSection>

      <SettingsSection eyebrow="Alerts" title="Notifications" hint="Where this system tells you what it did.">
        <div className="grid gap-3 md:grid-cols-3">
          <ProviderCard
            testId="alerts-telegram"
            name="Telegram"
            monogram="TG"
            tone="sky"
            tagline="Trade alerts and approvals"
            onOpen={() => setOpen("telegram")}
            actionLabel="Configure Telegram"
            status={<StatusChip ok={view.telegram.ready} yes="Configured" no="Not configured" />}
          />
        </div>
      </SettingsSection>

      {open === "upstox" && (
        <Modal wide title="Upstox" eyebrow="Broker · live orders and market data" testId="upstox-modal" onClose={() => setOpen(null)}>
          <UpstoxCard view={view} isAdmin={isAdmin} onSaved={setView} onMessage={onMessage} />
        </Modal>
      )}
      {open === "fyers" && (
        <Modal wide title="Fyers" eyebrow="Broker · login and checks" testId="fyers-modal" onClose={() => setOpen(null)}>
          <SingleBrokerCard broker="fyers" view={view} isAdmin={isAdmin} onSaved={setView} onMessage={onMessage} />
        </Modal>
      )}
      {open === "firstock" && (
        <Modal wide title="Firstock" eyebrow="Broker · login and checks" testId="firstock-modal" onClose={() => setOpen(null)}>
          <SingleBrokerCard broker="firstock" view={view} isAdmin={isAdmin} onSaved={setView} onMessage={onMessage} />
        </Modal>
      )}
      {open === "zerodha" && (
        <Modal wide title="Zerodha" eyebrow="Broker · read-only, monthly SIP desk" testId="zerodha-modal" onClose={() => setOpen(null)}>
          <SingleBrokerCard broker="zerodha" view={view} isAdmin={isAdmin} onSaved={setView} onMessage={onMessage} />
        </Modal>
      )}
      {open === "telegram" && (
        <Modal wide title="Telegram" eyebrow="Alerts" testId="telegram-modal" onClose={() => setOpen(null)}>
          <TelegramCard view={view} isAdmin={isAdmin} onSaved={setView} onMessage={onMessage} />
        </Modal>
      )}
    </div>
  );
}

function SourceTag({ field }: { field: CredentialField }) {
  if (!field.configured) return <span className="status-pill status-watch">Not set</span>;
  return (
    <span className={`status-pill ${field.source === "screen" ? "status-good" : "status-watch"}`}>
      {field.source === "screen" ? "Saved here" : "From server file"}
    </span>
  );
}

function FieldRow({
  field,
  draft,
  disabled,
  onChange,
}: {
  field: CredentialField;
  draft: string | boolean | undefined;
  disabled: boolean;
  onChange: (value: string | boolean) => void;
}) {
  return (
    <div className={`rounded-md border p-3 text-sm font-semibold text-white ${draft !== undefined && draft !== "" ? "border-sky-500/40 bg-sky-950/20" : "border-slate-800"}`}>
      <span className="flex items-center gap-1.5">
        {field.label}
        <Hint>{field.help}</Hint>
        <span className="ml-auto">
          <SourceTag field={field} />
        </span>
      </span>
      {field.kind === "boolean" ? (
        <span className="mt-2 flex items-center gap-3 text-sm font-normal text-slate-300">
          <input
            type="checkbox"
            aria-label={field.label}
            disabled={disabled}
            checked={draft === undefined ? Boolean(field.value) : Boolean(draft)}
            onChange={(event) => onChange(event.target.checked)}
          />
          {(draft === undefined ? field.value : draft) ? "On" : "Off"}
        </span>
      ) : (
        <input
          aria-label={field.label}
          type={field.kind === "secret" ? "password" : "text"}
          autoComplete="off"
          disabled={disabled}
          className="field-input mt-2 font-mono text-sm"
          value={typeof draft === "string" ? draft : ""}
          placeholder={field.configured ? `${field.shown ?? "Set"} — type to replace` : "Not set"}
          onChange={(event) => onChange(event.target.value)}
        />
      )}
    </div>
  );
}

function UpstoxCard({
  view,
  isAdmin,
  onSaved,
  onMessage,
}: {
  view: ConnectionsView;
  isAdmin: boolean;
  onSaved: (view: ConnectionsView) => void;
  onMessage: (message: string) => void;
}) {
  const accounts = view.upstox_accounts;
  const [selected, setSelected] = useState<"1" | "2">(accounts.active);
  const [draft, setDraft] = useState<Record<string, string | boolean>>({});
  const [clear, setClear] = useState<string[]>([]);
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [check, setCheck] = useState<ConnectionCheck | null>(null);
  const [switchReason, setSwitchReason] = useState("");
  const [confirmSwitch, setConfirmSwitch] = useState(false);
  const upstox = accounts.accounts.find((item) => item.account === selected) ?? view.upstox;
  const changes = Object.fromEntries(
    Object.entries(draft).filter(([name, value]) => {
      const field = upstox.fields.find((item) => item.name === name);
      return field?.kind === "boolean" ? value !== field.value : value !== "";
    }),
  );
  const disabled = !isAdmin || !view.encryption_ready;
  const dirty = Object.keys(changes).length > 0 || clear.length > 0;
  const other = accounts.accounts.find((item) => !item.active);
  // The account that is not active logs in and is checked only when the swing
  // desk trades on it (Settings > Desks & Trading > Swing Upstox account).
  const inUse = upstox.active || (upstox.roles ?? []).length > 0;
  const named = upstox.active ? undefined : upstox.account;

  function choose(account: "1" | "2") {
    setSelected(account);
    setDraft({});
    setClear([]);
    setCheck(null);
  }

  async function save() {
    setBusy(true);
    try {
      onSaved(await api.saveUpstoxConnection(changes, clear, reason.trim() || null, selected));
      setDraft({});
      setClear([]);
      setReason("");
      onMessage(`${upstox.label} saved.`);
    } catch (error) {
      onMessage(error instanceof Error ? error.message : "Could not save the Upstox connection");
    } finally {
      setBusy(false);
    }
  }

  async function switchAccount() {
    if (!other) return;
    setBusy(true);
    try {
      const next = await api.switchUpstoxAccount(other.account, switchReason.trim());
      onSaved(next);
      setSelected(other.account);
      setDraft({});
      setClear([]);
      setSwitchReason("");
      setConfirmSwitch(false);
      setCheck(null);
      onMessage(`${other.label} is now active. Log in to Upstox with it, then check the connection.`);
    } catch (error) {
      onMessage(error instanceof Error ? error.message : "Could not switch accounts");
    } finally {
      setBusy(false);
    }
  }

  async function runCheck() {
    setBusy(true);
    try {
      setCheck(await api.checkUpstoxConnection(named));
    } catch (error) {
      onMessage(error instanceof Error ? error.message : "Could not check the connection");
    } finally {
      setBusy(false);
    }
  }

  async function login() {
    try {
      const { authorization_url } = await api.startUpstoxOAuth(named);
      window.location.assign(authorization_url);
    } catch (error) {
      onMessage(error instanceof Error ? error.message : "Could not start the Upstox login");
    }
  }

  async function triggerAutoLogin() {
    setBusy(true);
    try {
      const result = await api.triggerAutoAuth(named);
      if (result.error) {
        onMessage(`Auto-login failed: ${result.error}`);
      } else {
        onMessage(`Upstox auto-login succeeded${result.expires_at ? ` (valid until ${formatIstTimestamp(result.expires_at)})` : ""}.`);
        onSaved(await api.connections());
      }
    } catch (error) {
      onMessage(error instanceof Error ? error.message : "Upstox auto-login failed");
    } finally {
      setBusy(false);
    }
  }

  async function refreshInstruments() {
    setBusy(true);
    try {
      const res = await api.refreshUpstoxInstruments();
      onMessage(`Scrip master refreshed: ${res.instrument_count.toLocaleString("en-IN")} instruments loaded.`);
    } catch (error) {
      onMessage(error instanceof Error ? error.message : "Scrip master refresh failed");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div data-testid="connection-upstox">
      <div className="flex flex-wrap items-center gap-2 border-b border-slate-800 pb-4" role="tablist" aria-label="Upstox accounts">
        {accounts.accounts.map((item) => (
          <button
            key={item.account}
            role="tab"
            aria-selected={item.account === selected}
            data-testid={`upstox-account-${item.account}`}
            className={item.account === selected ? "primary-button" : "secondary-button"}
            onClick={() => choose(item.account)}
          >
            {item.label}
            {item.active && <span className="status-pill status-good ml-2">Active</span>}
            {(item.roles ?? []).map((role) => (
              <span key={role} className="status-pill status-watch ml-2" data-testid={`upstox-role-${item.account}`}>
                {role}
              </span>
            ))}
          </button>
        ))}
        <span className="ml-auto text-xs text-slate-400">
          The active account is the intraday desk&apos;s and carries market data. The other logs in and trades only when the swing desk is
          set to it (Settings &gt; Desks &amp; Trading &gt; Swing Upstox account).
        </span>
      </div>

      <div className="mt-4 flex flex-wrap gap-2 text-xs">
        <StatusChip ok={upstox.login_ready} yes="App details complete" no="App details incomplete" />
        <StatusChip ok={upstox.auto_login_ready} yes="Morning auto-login ready" no="Morning auto-login not set" />
        <StatusChip
          ok={Boolean(upstox.token_valid_until)}
          yes={`Logged in until ${upstox.token_valid_until ? formatIstTimestamp(upstox.token_valid_until) : ""}`}
          no="Not logged in today"
        />
      </div>

      <ol className="mt-4 list-decimal space-y-1 pl-5 text-xs leading-5 text-slate-400">
        <li>In Upstox Developer Apps (logged in as this account&apos;s owner), create an app. Copy its API key and secret, and set its redirect URL to the one below.</li>
        <li>For the 8:30 AM auto-login, add this account&apos;s mobile number, PIN and TOTP secret, and turn Morning auto-login on.</li>
        <li>Save. Make the account active, then press <strong>Log in to Upstox</strong> once, and <strong>Check connection</strong>.</li>
        {selected === "2" && <li>Account 2 never uses the server file&apos;s values (except the redirect URL): a field left empty here is empty.</li>}
      </ol>
      <BrokerGuide broker="upstox" redirect={upstox.fields.find((field) => field.name === "redirect_uri")?.shown} />

      <div className="mt-5 grid gap-3 sm:grid-cols-2">
        {upstox.fields.map((field) => (
          <div key={field.name}>
            <FieldRow
              field={field}
              draft={draft[field.name]}
              disabled={disabled || clear.includes(field.name)}
              onChange={(value) => setDraft({ ...draft, [field.name]: value })}
            />
            {isAdmin && field.source === "screen" && (
              <label className="mt-1 flex items-center gap-2 text-xs text-slate-400">
                <input
                  type="checkbox"
                  data-testid={`clear-${field.name}`}
                  disabled={disabled}
                  checked={clear.includes(field.name)}
                  onChange={(event) =>
                    setClear(event.target.checked ? [...clear, field.name] : clear.filter((name) => name !== field.name))
                  }
                />
                {selected === "1" ? "Remove the saved value (use the server file again)" : "Remove the saved value"}
              </label>
            )}
          </div>
        ))}
      </div>

      {check && (
        <p
          data-testid="upstox-check"
          className={`mt-4 flex items-center gap-2 rounded-md border p-3 text-sm ${check.ok ? "border-emerald-500/30 bg-emerald-950/20 text-emerald-200" : "border-rose-500/30 bg-rose-950/25 text-rose-100"}`}
        >
          {check.ok ? <CheckCircle2 className="h-4 w-4" /> : <XCircle className="h-4 w-4" />}
          {check.detail}
        </p>
      )}

      {isAdmin && (
        <div className="mt-5 flex flex-col gap-3 border-t border-slate-800 pt-4 lg:flex-row lg:items-end">
          <label className="field-label flex-1">
            Why (kept in the audit history; values are never recorded)
            <input className="field-input mt-1" maxLength={300} value={reason} onChange={(event) => setReason(event.target.value)} placeholder="e.g. new Upstox app" />
          </label>
          <div className="flex flex-wrap gap-2">
            <button
              className="secondary-button"
              disabled={busy || !inUse}
              title={inUse ? undefined : "Not in use: make it active, or set the swing desk to it, first"}
              onClick={() => void runCheck()}
            >
              <ShieldCheck className="h-4 w-4" />
              Check connection
            </button>
            <button
              className="secondary-button"
              disabled={busy || !upstox.login_ready || !inUse}
              title={inUse ? undefined : "Not in use: make it active, or set the swing desk to it, first"}
              onClick={() => void login()}
            >
              <LogIn className="h-4 w-4" />
              Log in to Upstox
            </button>
            <button
              className="secondary-button"
              disabled={busy || !upstox.auto_login_ready || !inUse}
              title="Run unattended TOTP + PIN renewal right now"
              onClick={() => void triggerAutoLogin()}
            >
              <TimerReset className="h-4 w-4" />
              Run auto-login
            </button>
            <button
              className="secondary-button"
              disabled={busy}
              title="Reload Upstox NSE equity & index scrip master into database"
              onClick={() => void refreshInstruments()}
            >
              <RefreshCw className={`h-4 w-4 ${busy ? "animate-spin" : ""}`} />
              Refresh scrip master
            </button>
            <button className="primary-button" disabled={busy || disabled || !dirty} onClick={() => void save()}>
              <Save className="h-4 w-4" />
              Save {upstox.label}
            </button>
          </div>
        </div>
      )}

      {isAdmin && other && (
        <div className="mt-5 rounded-md border border-amber-500/30 bg-amber-950/15 p-4 text-sm" data-testid="upstox-switch">
          <p className="flex items-center gap-2 font-semibold text-amber-100">
            <ArrowLeftRight className="h-4 w-4" />
            Active account: {accounts.accounts.find((item) => item.active)?.label}
          </p>
          <p className="mt-1 text-xs leading-5 text-slate-300">
            Switching moves intraday live orders, market data and the 8:30 AM login to {other.label}. A swing desk set to
            &quot;SAME&quot; moves with it; one set to an account by name stays where it is, and a switch onto the swing desk&apos;s own
            account is refused. It is allowed only outside 8:15 AM - 3:40 PM IST
            on a trading day, with live submission disarmed and no live trade or order open. {other.label} has no token until it logs in.
          </p>
          {accounts.switch_blocked ? (
            <p className="mt-2 text-xs text-amber-200" data-testid="upstox-switch-blocked">Not now: {accounts.switch_blocked}</p>
          ) : (
            <div className="mt-3 flex flex-col gap-2 lg:flex-row lg:items-end">
              <label className="field-label flex-1">
                Why are you switching? (required)
                <input className="field-input mt-1" maxLength={300} value={switchReason} onChange={(event) => setSwitchReason(event.target.value)} />
              </label>
              {confirmSwitch ? (
                <div className="flex gap-2">
                  <button className="primary-button" disabled={busy} data-testid="upstox-switch-confirm" onClick={() => void switchAccount()}>
                    Yes, make {other.label} active
                  </button>
                  <button className="secondary-button" disabled={busy} onClick={() => setConfirmSwitch(false)}>
                    Cancel
                  </button>
                </div>
              ) : (
                <button className="secondary-button" disabled={busy || switchReason.trim().length < 3} onClick={() => setConfirmSwitch(true)}>
                  Make {other.label} active
                </button>
              )}
            </div>
          )}
          {accounts.switches.length > 0 && (
            <ul className="mt-3 space-y-1 text-xs text-slate-400" data-testid="upstox-switch-history">
              {accounts.switches.slice(0, 5).map((entry) => (
                <li key={entry.at}>
                  {formatIstTimestamp(entry.at)}: Account {entry.account} made active{entry.reason ? ` (${entry.reason})` : ""}
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </div>
  );
}


function SingleBrokerCard({
  broker,
  view,
  isAdmin,
  onSaved,
  onMessage,
}: {
  broker: "fyers" | "firstock" | "zerodha";
  view: ConnectionsView;
  isAdmin: boolean;
  onSaved: (view: ConnectionsView) => void;
  onMessage: (message: string) => void;
}) {
  const [draft, setDraft] = useState<Record<string, string | boolean>>({});
  const [clear, setClear] = useState<string[]>([]);
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [check, setCheck] = useState<ConnectionCheck | null>(null);
  const [account, setAccount] = useState<BrokerAccount | null>(null);
  const name = broker === "fyers" ? "Fyers" : broker === "zerodha" ? "Zerodha" : "Firstock";
  const fields = view[broker].fields;
  const changes = Object.fromEntries(
    Object.entries(draft).filter(([field, value]) => {
      const spec = fields.find((item) => item.name === field);
      return spec?.kind === "boolean" ? value !== spec.value : value !== "";
    }),
  );
  const disabled = !isAdmin || !view.encryption_ready;
  const dirty = Object.keys(changes).length > 0 || clear.length > 0;

  async function run(action: () => Promise<void>) {
    setBusy(true);
    try {
      await action();
    } catch (error) {
      onMessage(error instanceof Error ? error.message : `${name}: the request failed`);
    } finally {
      setBusy(false);
    }
  }

  const save = () =>
    run(async () => {
      onSaved(await api.saveBrokerConnection(broker, changes, clear, reason.trim() || null));
      setDraft({});
      setClear([]);
      setReason("");
      onMessage(`${name} saved.`);
    });
  const runCheck = () => run(async () => setCheck(await api.checkBrokerConnection(broker)));
  const readAccount = () => run(async () => setAccount(await api.brokerAccount(broker as "fyers" | "firstock")));
  const login = () =>
    run(async () => {
      const { authorization_url } = broker === "zerodha" ? await api.startZerodhaLogin() : await api.startFyersLogin();
      window.location.assign(authorization_url);
    });
  const refresh = () =>
    run(async () => {
      const result = await api.refreshFyers();
      onMessage(`Fyers token refreshed, good until ${formatIstTimestamp(result.expires_at)}.`);
      onSaved(await api.connections());
    });

  return (
    <div data-testid={`connection-${broker}`}>
      <div className="flex flex-wrap gap-2 border-b border-slate-800 pb-4 text-xs">
        {broker === "fyers" ? (
          <>
            <StatusChip ok={view.fyers.login_ready} yes="App details complete" no="App details incomplete" />
            <StatusChip ok={view.fyers.auto_refresh_ready} yes="Morning refresh ready" no="Morning refresh not set" />
            <StatusChip
              ok={Boolean(view.fyers.token_valid_until)}
              yes={`Logged in until ${view.fyers.token_valid_until ? formatIstTimestamp(view.fyers.token_valid_until) : ""}`}
              no="Not logged in today"
            />
            <StatusChip
              ok={Boolean(view.fyers.refresh_valid_until)}
              yes={`Refresh token until ${view.fyers.refresh_valid_until ? formatIstTimestamp(view.fyers.refresh_valid_until) : ""}`}
              no="No refresh token: log in"
            />
          </>
        ) : broker === "zerodha" ? (
          <>
            <StatusChip ok={view.zerodha.login_ready} yes="App details complete" no="App details incomplete" />
            <StatusChip
              ok={Boolean(view.zerodha.token_valid_until)}
              yes={`Logged in until ${view.zerodha.token_valid_until ? formatIstTimestamp(view.zerodha.token_valid_until) : ""}`}
              no="Not logged in today"
            />
          </>
        ) : (
          <StatusChip ok={view.firstock.login_ready} yes="Login details complete" no="Login details incomplete" />
        )}
        <span className="status-pill status-watch">
          {broker === "zerodha"
            ? "Read-only: no order is ever sent through Zerodha"
            : `Orders through ${name}: only when it is the live broker; not yet tested with a real order`}
        </span>
      </div>

      <BrokerGuide broker={broker} redirect={fields.find((field) => field.name === "redirect_uri")?.shown} />

      <div className="mt-5 grid gap-3 sm:grid-cols-2">
        {fields.map((field) => (
          <div key={field.name}>
            <FieldRow
              field={field}
              draft={draft[field.name]}
              disabled={disabled || clear.includes(field.name)}
              onChange={(value) => setDraft({ ...draft, [field.name]: value })}
            />
            {isAdmin && field.source === "screen" && (
              <label className="mt-1 flex items-center gap-2 text-xs text-slate-400">
                <input
                  type="checkbox"
                  disabled={disabled}
                  checked={clear.includes(field.name)}
                  onChange={(event) =>
                    setClear(event.target.checked ? [...clear, field.name] : clear.filter((item) => item !== field.name))
                  }
                />
                Remove the saved value
              </label>
            )}
          </div>
        ))}
      </div>

      {check && (
        <p
          data-testid={`${broker}-check`}
          className={`mt-4 flex items-center gap-2 rounded-md border p-3 text-sm ${check.ok ? "border-emerald-500/30 bg-emerald-950/20 text-emerald-200" : "border-rose-500/30 bg-rose-950/25 text-rose-100"}`}
        >
          {check.ok ? <CheckCircle2 className="h-4 w-4" /> : <XCircle className="h-4 w-4" />}
          {check.detail}
        </p>
      )}
      {account && <AccountView account={account} />}

      {isAdmin && (
        <div className="mt-5 flex flex-col gap-3 border-t border-slate-800 pt-4 lg:flex-row lg:items-end">
          <label className="field-label flex-1">
            Why (kept in the audit history; values are never recorded)
            <input className="field-input mt-1" maxLength={300} value={reason} onChange={(event) => setReason(event.target.value)} />
          </label>
          <div className="flex flex-wrap gap-2">
            <button className="secondary-button" disabled={busy} onClick={() => void runCheck()}>
              <ShieldCheck className="h-4 w-4" />
              Check connection
            </button>
            {broker !== "zerodha" && (
              <button className="secondary-button" disabled={busy} data-testid={`${broker}-account-button`} onClick={() => void readAccount()}>
                Show account (read-only)
              </button>
            )}
            {broker === "zerodha" && (
              <button className="secondary-button" disabled={busy || !view.zerodha.login_ready} onClick={() => void login()}>
                <LogIn className="h-4 w-4" />
                Log in to Zerodha
              </button>
            )}
            {broker === "fyers" && (
              <>
                <button className="secondary-button" disabled={busy || !view.fyers.login_ready} onClick={() => void login()}>
                  <LogIn className="h-4 w-4" />
                  Log in to Fyers
                </button>
                <button className="secondary-button" disabled={busy || !view.fyers.refresh_valid_until} onClick={() => void refresh()}>
                  Refresh token now
                </button>
              </>
            )}
            <button className="primary-button" disabled={busy || disabled || !dirty} onClick={() => void save()}>
              <Save className="h-4 w-4" />
              Save {name}
            </button>
          </div>
        </div>
      )}
    </div>
  );
}

function AccountView({ account }: { account: BrokerAccount }) {
  const number = (value: number | null) => (value === null ? "—" : value.toLocaleString("en-IN", { maximumFractionDigits: 2 }));
  const rows = (title: string, items: BrokerAccount["positions"], testId: string) => (
    <div className="mt-3" data-testid={testId}>
      <p className="text-xs font-semibold uppercase tracking-wide text-slate-400">{title} ({items.length})</p>
      {items.length === 0 ? (
        <p className="text-xs text-slate-500">None.</p>
      ) : (
        <table className="mt-1 w-full text-left text-xs">
          <thead className="text-slate-500">
            <tr><th className="pr-3">Symbol</th><th className="pr-3">Qty</th><th className="pr-3">Avg</th><th className="pr-3">LTP</th><th>P&amp;L</th></tr>
          </thead>
          <tbody>
            {items.map((item, index) => (
              <tr key={`${item.symbol}-${index}`} className="border-t border-slate-800 text-slate-200">
                <td className="pr-3">{item.symbol}</td>
                <td className="pr-3">{number(item.quantity)}</td>
                <td className="pr-3">{number(item.average_price)}</td>
                <td className="pr-3">{number(item.last_price)}</td>
                <td>{number(item.pnl)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
  return (
    <div className="mt-4 rounded-md border border-slate-800 p-3 text-sm" data-testid="broker-account">
      <p className="text-xs text-slate-400">
        Read from the broker at {formatIstTimestamp(account.fetched_at)}. Nothing was changed.
      </p>
      <p className="mt-1 font-semibold text-white">Funds available: ₹{number(account.funds_available)}</p>
      {account.warnings.length > 0 && (
        <ul className="mt-2 list-disc pl-5 text-xs text-amber-200">
          {account.warnings.map((warning) => <li key={warning}>{warning}</li>)}
        </ul>
      )}
      {rows("Positions", account.positions, "account-positions")}
      {rows("Holdings", account.holdings, "account-holdings")}
      <div className="mt-3" data-testid="account-orders">
        <p className="text-xs font-semibold uppercase tracking-wide text-slate-400">Today&apos;s orders ({account.orders.length})</p>
        {account.orders.length === 0 ? (
          <p className="text-xs text-slate-500">None.</p>
        ) : (
          <table className="mt-1 w-full text-left text-xs">
            <thead className="text-slate-500">
              <tr><th className="pr-3">Symbol</th><th className="pr-3">Side</th><th className="pr-3">Qty</th><th className="pr-3">Filled</th><th className="pr-3">Price</th><th>Status</th></tr>
            </thead>
            <tbody>
              {account.orders.map((order, index) => (
                <tr key={`${order.order_id ?? order.symbol}-${index}`} className="border-t border-slate-800 text-slate-200">
                  <td className="pr-3">{order.symbol}</td>
                  <td className="pr-3">{order.side ?? "—"}</td>
                  <td className="pr-3">{number(order.quantity)}</td>
                  <td className="pr-3">{number(order.filled)}</td>
                  <td className="pr-3">{number(order.price)}</td>
                  <td>{order.status ?? "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </div>
  );
}
function TelegramCard({
  view,
  isAdmin,
  onSaved,
  onMessage,
}: {
  view: ConnectionsView;
  isAdmin: boolean;
  onSaved: (view: ConnectionsView) => void;
  onMessage: (message: string) => void;
}) {
  const [draft, setDraft] = useState<Record<string, string>>({});
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const telegram = view.telegram;
  const disabled = !isAdmin || !view.encryption_ready;
  const dirty = Object.values(draft).some((value) => value.trim() !== "");

  async function save() {
    setBusy(true);
    try {
      onSaved(
        await api.saveTelegramConnection({
          bot_token: draft.bot_token ?? "",
          chat_id: draft.chat_id ?? "",
          reason: reason.trim() || null,
        }),
      );
      setDraft({});
      setReason("");
      onMessage("Telegram saved. Send a test alert to check it.");
    } catch (error) {
      onMessage(error instanceof Error ? error.message : "Could not save Telegram");
    } finally {
      setBusy(false);
    }
  }

  async function test() {
    setBusy(true);
    try {
      await api.testTelegram();
      onMessage("Test alert sent. Check Telegram.");
    } catch (error) {
      onMessage(error instanceof Error ? error.message : "The test alert failed");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div data-testid="connection-telegram">
      <div className="flex flex-col gap-3 border-b border-slate-800 pb-4 sm:flex-row sm:items-center sm:justify-between">
        <StatusChip ok={telegram.ready} yes="Alerts configured" no="Alerts not configured" />
      </div>
      <ol className="mt-4 list-decimal space-y-1 pl-5 text-xs leading-5 text-slate-400">
        <li>In Telegram, message @BotFather, send /newbot, and copy the token it gives you.</li>
        <li>Send your new bot any message, then paste your chat ID below (@userinfobot tells you yours).</li>
        <li>Save, then press <strong>Send test alert</strong>.</li>
      </ol>
      <div className="mt-5 grid gap-3 sm:grid-cols-2">
        {telegram.fields.map((field) => (
          <FieldRow
            key={field.name}
            field={field}
            draft={draft[field.name]}
            disabled={disabled}
            onChange={(value) => setDraft({ ...draft, [field.name]: String(value) })}
          />
        ))}
      </div>
      <p className="mt-3 flex items-center gap-2 text-xs text-slate-500">
        <KeyRound className="h-3.5 w-3.5" />
        Approvals and the stop command sent from Telegram still answer only the chat and users set in the server file.
      </p>
      {isAdmin && (
        <div className="mt-5 flex flex-col gap-3 border-t border-slate-800 pt-4 lg:flex-row lg:items-end">
          <label className="field-label flex-1">
            Why (kept in the audit history; values are never recorded)
            <input className="field-input mt-1" maxLength={300} value={reason} onChange={(event) => setReason(event.target.value)} />
          </label>
          <div className="flex flex-wrap gap-2">
            <button className="secondary-button" disabled={busy || !telegram.ready} onClick={() => void test()}>
              Send test alert
            </button>
            <button className="primary-button" disabled={busy || disabled || !dirty} onClick={() => void save()}>
              <Save className="h-4 w-4" />
              Save Telegram
            </button>
          </div>
        </div>
      )}
    </div>
  );
}

function StatusChip({ ok, yes, no }: { ok: boolean; yes: string; no: string }) {
  return (
    <span className={`status-pill ${ok ? "status-good" : "status-watch"}`}>
      {ok ? yes : no}
    </span>
  );
}
