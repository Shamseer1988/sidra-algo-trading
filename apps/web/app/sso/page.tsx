"use client";

import { useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { AlertCircle, Loader2 } from "lucide-react";
import { BrandLockup } from "../../components/brand";

/** Where the Journal app's "Algo Desk" menu lands, with a one-time ticket in the URL fragment. */
export default function SsoPage() {
  const router = useRouter();
  const [error, setError] = useState<string | null>(null);
  const started = useRef(false);

  useEffect(() => {
    // A ticket is good once, so React's double effect run must not spend it twice.
    if (started.current) return;
    started.current = true;
    const ticket = new URLSearchParams(window.location.hash.slice(1)).get("ticket");
    // Out of the address bar and the history before anything else.
    window.history.replaceState(null, "", window.location.pathname);

    async function signIn() {
      // Someone already signed in here keeps their own session.
      const current = await fetch("/api/v1/auth/me", { credentials: "include" });
      if (current.ok) return router.replace("/");
      if (!ticket) return setError("Open this from the Journal app's Algo Desk menu.");
      const response = await fetch("/api/v1/auth/sso", {
        method: "POST",
        credentials: "include",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ticket }),
      });
      if (response.ok) return router.replace("/");
      const body = (await response.json().catch(() => null)) as { detail?: unknown } | null;
      setError(typeof body?.detail === "string" ? body.detail : "Sign-in failed.");
    }

    signIn().catch(() => setError("The server could not be reached."));
  }, [router]);

  return (
    <main className="flex min-h-screen flex-col items-center justify-center gap-6 p-6 text-center">
      <BrandLockup />
      {error ? (
        <>
          <p className="flex items-center gap-2 text-sm" role="alert">
            <AlertCircle className="h-4 w-4" aria-hidden /> {error}
          </p>
          <Link href="/login" className="text-sm underline">
            Sign in with a password
          </Link>
        </>
      ) : (
        <p className="flex items-center gap-2 text-sm">
          <Loader2 className="h-4 w-4 animate-spin" aria-hidden /> Signing you in…
        </p>
      )}
    </main>
  );
}
