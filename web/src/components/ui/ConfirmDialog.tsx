import { useRef, useState } from 'react';
import type { JSX, RefObject } from 'react';
import AccessibleModal, {
  AccessibleModalDescription,
  AccessibleModalTitle,
} from './AccessibleModal';

export interface ConfirmDialogAction {
  label: string;
  busyLabel?: string;
  tone?: 'default' | 'primary' | 'danger';
  disabled?: boolean;
  onClick: () => void | Promise<void>;
}

export interface ConfirmDialogProps {
  open: boolean;
  title: string;
  description: string;
  kicker?: string;
  confirmLabel?: string;
  confirmTone?: 'default' | 'danger';
  cancelLabel?: string;
  busyLabel?: string;
  busy?: boolean;
  closeAriaLabel?: string;
  secondaryAction?: ConfirmDialogAction;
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
  confirmTone = 'default',
  cancelLabel = '取消',
  busyLabel,
  busy = false,
  closeAriaLabel = '关闭确认框',
  secondaryAction,
  returnFocusRef,
  onCancel,
  onConfirm,
}: ConfirmDialogProps): JSX.Element {
  const [activeAction, setActiveAction] = useState<'confirm' | 'secondary' | null>(null);
  const cancelRef = useRef<HTMLButtonElement | null>(null);
  const isBusy = busy || activeAction !== null;

  const handleCancel = (): void => {
    if (isBusy) return;
    onCancel();
  };

  const handleConfirm = async (): Promise<void> => {
    if (isBusy) return;
    setActiveAction('confirm');
    try {
      await onConfirm();
    } finally {
      setActiveAction(null);
    }
  };

  const handleSecondaryAction = async (): Promise<void> => {
    if (isBusy || !secondaryAction || secondaryAction.disabled) return;
    setActiveAction('secondary');
    try {
      await secondaryAction.onClick();
    } finally {
      setActiveAction(null);
    }
  };

  const confirmBusy = activeAction === 'confirm' || (busy && activeAction === null);
  const secondaryBusy = activeAction === 'secondary';
  const secondaryToneClass = secondaryAction?.tone && secondaryAction.tone !== 'default'
    ? ` ${secondaryAction.tone}`
    : '';
  const confirmToneClass = confirmTone === 'danger' ? ' danger' : '';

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
        {secondaryAction && (
          <button
            type="button"
            className={`confirm-modal-secondary${secondaryToneClass}`}
            onClick={() => void handleSecondaryAction()}
            disabled={isBusy || secondaryAction.disabled}
          >
            {secondaryBusy
              ? (secondaryAction.busyLabel ?? `${secondaryAction.label}中…`)
              : secondaryAction.label}
          </button>
        )}
        <button
          type="button"
          className={`confirm-modal-confirm${confirmToneClass}`}
          onClick={() => void handleConfirm()}
          disabled={isBusy}
        >
          {confirmBusy ? (busyLabel ?? `${confirmLabel}中…`) : confirmLabel}
        </button>
      </div>
    </AccessibleModal>
  );
}
