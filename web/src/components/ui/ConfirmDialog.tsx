import { useRef, useState } from 'react';
import type { JSX, RefObject } from 'react';
import AccessibleModal, {
  AccessibleModalDescription,
  AccessibleModalTitle,
} from './AccessibleModal';

export interface ConfirmDialogProps {
  open: boolean;
  title: string;
  description: string;
  kicker?: string;
  confirmLabel?: string;
  cancelLabel?: string;
  busyLabel?: string;
  busy?: boolean;
  closeAriaLabel?: string;
  returnFocusRef?: RefObject<HTMLElement | null>;
  onCancel: () => void;
  onConfirm: () => void | Promise<void>;
}

export default function ConfirmDialog({
  open,
  title,
  description,
  kicker,
  confirmLabel = '确认',
  cancelLabel = '取消',
  busyLabel,
  busy = false,
  closeAriaLabel = '关闭确认框',
  returnFocusRef,
  onCancel,
  onConfirm,
}: ConfirmDialogProps): JSX.Element {
  const [submitting, setSubmitting] = useState(false);
  const cancelRef = useRef<HTMLButtonElement | null>(null);
  const isBusy = busy || submitting;

  const handleCancel = (): void => {
    if (isBusy) return;
    onCancel();
  };

  const handleConfirm = async (): Promise<void> => {
    if (isBusy) return;
    setSubmitting(true);
    try {
      await onConfirm();
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <AccessibleModal
      open={open}
      onClose={handleCancel}
      dismissible={!isBusy}
      closeOnBackdropClick={!isBusy}
      overlayClassName="confirm-modal-backdrop"
      contentClassName="confirm-modal-dialog"
      initialFocusRef={cancelRef}
      returnFocusRef={returnFocusRef}
    >
      <button
        type="button"
        className="confirm-modal-close"
        onClick={handleCancel}
        aria-label={closeAriaLabel}
        disabled={isBusy}
      >
        ×
      </button>
      {kicker && <span className="confirm-modal-kicker">{kicker}</span>}
      <AccessibleModalTitle asChild>
        <h2>{title}</h2>
      </AccessibleModalTitle>
      <AccessibleModalDescription asChild>
        <p>{description}</p>
      </AccessibleModalDescription>

      <div className="confirm-modal-actions">
        <button
          ref={cancelRef}
          type="button"
          className="confirm-modal-cancel"
          onClick={handleCancel}
          disabled={isBusy}
        >
          {cancelLabel}
        </button>
        <button
          type="button"
          className="confirm-modal-confirm"
          onClick={() => void handleConfirm()}
          disabled={isBusy}
        >
          {isBusy ? (busyLabel ?? `${confirmLabel}中…`) : confirmLabel}
        </button>
      </div>
    </AccessibleModal>
  );
}
