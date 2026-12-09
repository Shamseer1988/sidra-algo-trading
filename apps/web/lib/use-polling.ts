import { useEffect, useRef } from "react";

/**
 * Call `run` every `everyMs` while `enabled` and the browser tab is showing.
 *
 * A hidden tab asks for nothing. When it comes back it asks at once if a turn
 * was missed, so nobody reads a stale screen waiting for the next tick. The
 * first load is the caller's: this only repeats it.
 */
export function usePolling(run: () => unknown, everyMs: number, enabled = true): void {
  const latest = useRef(run);
  useEffect(() => {
    latest.current = run;
  }, [run]);
  useEffect(() => {
    if (!enabled) return undefined;
    let last = Date.now();
    const tick = () => {
      if (document.hidden) return;
      last = Date.now();
      void latest.current();
    };
    const shown = () => {
      if (Date.now() - last >= everyMs) tick();
    };
    const timer = window.setInterval(tick, everyMs);
    document.addEventListener("visibilitychange", shown);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", shown);
    };
  }, [everyMs, enabled]);
}
