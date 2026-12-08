"use client";

/** Why Save is greyed out, in words: a disabled button with no explanation reads as a bug. */
export function SaveHint({ isAdmin, reason, extra }: { isAdmin: boolean; reason: string; extra?: string | null }) {
  const left = 10 - reason.trim().length;
  const text = !isAdmin
    ? "Only an administrator can change these settings."
    : left > 0
      ? `Type a reason for the change to enable Save (${left} more character${left === 1 ? "" : "s"}).`
      : (extra ?? null);
  return text ? (
    <span className="text-xs text-slate-500" data-testid="save-hint">
      {text}
    </span>
  ) : null;
}
