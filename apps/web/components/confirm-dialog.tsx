"use client";

import type { ReactNode } from "react";

import { Modal } from "./modal";

/** The second click in front of an action that reaches real money. */
export function ConfirmDialog({
  title,
  action,
  busy = false,
  onConfirm,
  onClose,
  children,
}: {
  title: string;
  action: string;
  busy?: boolean;
  onConfirm: () => void;
  onClose: () => void;
  children: ReactNode;
}) {
  return (
    <Modal
      tone="danger"
      role="alertdialog"
      testId="confirm-dialog"
      eyebrow="Real money"
      title={title}
      busy={busy}
      onClose={onClose}
      footer={
        <>
          <button type="button" className="secondary-button" disabled={busy} onClick={onClose}>
            Cancel
          </button>
          <button
            type="button"
            className="danger-button"
            data-testid="confirm-dialog-yes"
            disabled={busy}
            onClick={() => {
              onClose();
              onConfirm();
            }}
          >
            {action}
          </button>
        </>
      }
    >
      <p className="text-sm text-slate-300">{children}</p>
    </Modal>
  );
}
