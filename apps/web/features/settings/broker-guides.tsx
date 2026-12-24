"use client";

import { BookOpen } from "lucide-react";

/**
 * Setup notes for each broker, shown inside its Connections window.
 *
 * Written from each broker's public documentation as of December 2026. Brokers
 * change their dashboards; when a step here no longer matches the screen, the
 * broker's own page wins and this note should be corrected.
 */

type Guide = { title: string; steps: string[]; notes: string[]; links: { label: string; href: string }[] };

const COMMON_NOTES = [
  "SEBI's retail-algo rules: API orders must come from a static IP registered with the broker. Get a static public IP from your ISP for the network the NAS sits on, and register that same IP with the broker.",
  "A family member (spouse, dependent children, parents) may share one static IP. Most brokers ask for a declaration for that.",
  "Below 10 orders a second no exchange registration of the strategy is needed; this system sends far fewer.",
  "Never share the API secret, PIN, password or TOTP key. This screen stores them encrypted and never shows them again.",
];

export const BROKER_GUIDES: Record<"upstox" | "fyers" | "firstock" | "zerodha", Guide> = {
  upstox: {
    title: "Upstox: connect the API",
    steps: [
      "Log in to the Upstox Developer Console (account.upstox.com/developer/apps) as the account owner and create a new app.",
      "Redirect URL: {redirect}, exactly as entered here.",
      "Static IP: enter the NAS's static public IP in the app's IP field and save.",
      "Copy the API key and API secret into this window.",
      "For the 8:30 AM auto-login: in the Upstox app, Profile > Security > enable TOTP. Copy the text key shown under the QR code before scanning it; that key is the TOTP secret. Add the login mobile and 6-digit PIN, and tick Morning auto-login.",
      "Save. Choose the account for market data or a desk in Desks & Trading, press Log in to Upstox (use a private window so another person's Upstox session is not reused), then Check connection and confirm the client ID's last three characters.",
      "Make sure the Equity segment with intraday (MIS) is enabled, and DDPI for selling delivery holdings.",
    ],
    notes: ["The token lapses at 3:30 AM every day; the 8:30 AM auto-login renews it. Telegram reports which account logged in."],
    links: [
      { label: "Upstox API docs", href: "https://upstox.com/developer/api-documentation" },
      { label: "Upstox algo circular", href: "https://upstox.com/developer/api-documentation/announcements/algo-trading-circular" },
    ],
  },
  fyers: {
    title: "Fyers: connect the API",
    steps: [
      "Log in to the Fyers API dashboard (fyers.in > API dashboard > User apps) and create an app.",
      "Redirect URL: {redirect}, exactly as entered here.",
      "Static IP: update the static IP in the API dashboard, then activate the trading app. Fyers issues new app credentials after the IP is updated, so copy the App ID and Secret ID after this step.",
      "Enter the App ID (e.g. XB12345-100), Secret ID, your Fyers client ID and your 4-digit PIN here. Tick Morning token refresh.",
      "Save, press Log in to Fyers and finish the Fyers login (with its TOTP) in the browser. You come back here with a token.",
      "Press Check connection and confirm the client ID's last three characters.",
    ],
    notes: [
      "Daily: at 8:25 AM the access token is renewed from the refresh token and your PIN, with no browser. Telegram reports it.",
      "Every 15 days the refresh token runs out: press Log in to Fyers once by hand. Telegram warns two days before.",
      "Fyers' common static IP for family members needs a declaration on their support portal.",
      "Orders go through Fyers only when Live broker (Settings > Desks & Trading) is FYERS. The adapter follows Fyers' v3 docs but has not placed a real order yet: run a 1-share test before relying on it.",
    ],
    links: [
      { label: "Fyers API authentication flow", href: "https://fyers.in/api-docs/v3/api/authentication/individual-app/authentication-flow/" },
      { label: "Fyers: SEBI retail algo rules", href: "https://support.fyers.in/portal/en/kb/articles/what-are-the-new-sebi-rules-for-retail-algo-trading-from-april-01-2026" },
      { label: "Fyers: common static IP for family", href: "https://support.fyers.in/portal/en/kb/articles/how-to-enable-a-common-static-ip-address-for-family-members-retail-algo-regulations" },
    ],
  },
  firstock: {
    title: "Firstock: connect the API",
    steps: [
      "Log in to Firstock (connect.thefirstock.com) and open the API key page. Generate an API key; note the vendor code shown with it.",
      "Static IP: register the NAS's static public IP with Firstock. Firstock's procedure is not published in one place; ask Firstock support how to whitelist it for API orders.",
      "Enable TOTP on your Firstock login and copy the text key shown with the QR code: that is the TOTP secret.",
      "Enter your user ID, password, TOTP secret, vendor code and API key here and Save.",
      "Press Check connection: it logs in once (password sent only hashed, plus the TOTP code) and confirms the user ID's last three characters.",
    ],
    notes: [
      "Firstock has no daily browser login: each session is opened with the password and the TOTP code, so there is nothing to renew in the morning.",
      "Orders go through Firstock only when Live broker (Settings > Desks & Trading) is FIRSTOCK. Its order code exists since September 2026 but has never run live: run a 1-share test before relying on it.",
    ],
    links: [{ label: "Firstock API: login", href: "https://firstock.in/api/docs/login" }],
  },
  zerodha: {
    title: "Zerodha: connect Kite Connect (read-only, for the monthly SIP desk)",
    steps: [
      "Log in to developers.kite.trade with the NRI (Non-PIS) Zerodha account and create an app on the Personal plan (free). The paid Connect plan is not needed: market data comes from Upstox.",
      "Redirect URL: {redirect}, exactly as entered here.",
      "Copy the API key and API secret into this window and Save.",
      "Press Log in to Zerodha and sign in on Kite (password and TOTP). You come back here with a token for the day.",
      "Press Check connection: it confirms the client ID's last three characters and how many holdings it sees.",
    ],
    notes: [
      "Read-only. The app reads holdings and the day's trades; it places no order through Zerodha. You place the SIP orders yourself on Kite.",
      "Zerodha has no refresh token: log in once on each plan day, before 9:00 AM. A Telegram reminder comes at 7:30 PM the evening before.",
      "If the API is not working, export the day's tradebook as CSV (Console > Reports > Tradebook, or Kite > Orders > Download) and upload it on the Portfolio > Live screen.",
      "Not yet confirmed: that Kite Connect works for a Non-PIS account. The first login and Check connection settle it; ask Zerodha support if it refuses.",
    ],
    links: [
      { label: "Kite Connect: login flow", href: "https://kite.trade/docs/connect/v3/user/" },
      { label: "Kite API charges", href: "https://support.zerodha.com/category/trading-and-markets/kite-api/articles/what-are-the-charges-for-kite-apis" },
      { label: "Zerodha: TDS for Non-PIS", href: "https://support.zerodha.com/category/account-opening/nri-account-opening/oq-nri/articles/tds-calculation-non-pis" },
    ],
  },
};

/** `redirect` is the saved redirect URL; with none saved, the address this page was opened at is the one to use. */
export function BrokerGuide({ broker, redirect }: { broker: keyof typeof BROKER_GUIDES; redirect?: string | null }) {
  const guide = BROKER_GUIDES[broker];
  const callback = redirect || `${window.location.origin}/${broker}/callback`;
  return (
    <details className="mt-5 rounded-md border border-slate-800 bg-slate-950/40 p-4 text-sm" data-testid={`guide-${broker}`}>
      <summary className="flex cursor-pointer items-center gap-2 font-semibold text-white">
        <BookOpen className="h-4 w-4" />
        Setup guide: {guide.title}
      </summary>
      <ol className="mt-3 list-decimal space-y-1.5 pl-5 text-xs leading-5 text-slate-300">
        {guide.steps.map((step) => (
          <li key={step}>{step.replace("{redirect}", callback)}</li>
        ))}
      </ol>
      <ul className="mt-3 list-disc space-y-1 pl-5 text-xs leading-5 text-slate-400">
        {[...guide.notes, ...COMMON_NOTES].map((note) => (
          <li key={note}>{note}</li>
        ))}
      </ul>
      <p className="mt-3 flex flex-wrap gap-3 text-xs">
        {guide.links.map((link) => (
          <a key={link.href} className="text-sky-300 underline" href={link.href} target="_blank" rel="noreferrer">
            {link.label}
          </a>
        ))}
      </p>
    </details>
  );
}
