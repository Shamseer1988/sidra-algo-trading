import type { Metadata, Viewport } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "Sidra Algo Trading",
  description: "Professional paper-first algorithmic trading command center",
};

// Under the phone's own bars, with the footer menu padded clear of them.
export const viewport: Viewport = { width: "device-width", initialScale: 1, viewportFit: "cover", themeColor: "#ffffff" };

// Rendered per request, which sends no-store. A prerendered page goes out with a
// one-year s-maxage, and Cloudflare kept serving it after a deploy.
export const dynamic = "force-dynamic";

// The manifest is what makes the installed app open without an address bar. It is
// linked by hand for use-credentials: without the cookie, Cloudflare Access on the
// public address answers the manifest request with its login redirect.
export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  const themeScript = `(function(){try{var p=localStorage.getItem('sidra-theme')||'light';var d=p==='system'?matchMedia('(prefers-color-scheme: dark)').matches?'dark':'light':p;document.documentElement.dataset.theme=d;document.documentElement.style.colorScheme=d}catch(e){}})()`;
  return <html lang="en" suppressHydrationWarning><head><script dangerouslySetInnerHTML={{ __html: themeScript }} /><link rel="manifest" href="/manifest.webmanifest" crossOrigin="use-credentials" /></head><body>{children}</body></html>;
}
