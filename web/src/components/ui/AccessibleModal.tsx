import * as Dialog from '@radix-ui/react-dialog';
import { useRef } from 'react';
import type { JSX, ReactNode, RefObject } from 'react';

export interface AccessibleModalProps {
  open: boolean;
  onClose: () => void;
  dismissible?: boolean;
  closeOnBackdropClick?: boolean;
  overlayClassName?: string;
  contentClassName?: string;
  initialFocusRef?: RefObject<HTMLElement | null>;
  returnFocusRef?: RefObject<HTMLElement | null>;
  ariaLabel?: string;
  ariaLabelledBy?: string;
  ariaDescribedBy?: string | null;
  children: ReactNode;
}

export const AccessibleModalTitle = Dialog.Title;
export const AccessibleModalDescription = Dialog.Description;

const ignoredParentEscapeEvents = new WeakSet<Event>();

export default function AccessibleModal({
  open,
  onClose,
  dismissible = true,
  closeOnBackdropClick = true,
  overlayClassName,
  contentClassName,
  initialFocusRef,
  returnFocusRef,
  ariaLabel,
  ariaLabelledBy,
  ariaDescribedBy,
  children,
}: AccessibleModalProps): JSX.Element {
  const restoreFocusRef = useRef<HTMLElement | null>(null);
  const contentRef = useRef<HTMLDivElement | null>(null);

  const ariaProps: {
    'aria-label'?: string;
    'aria-labelledby'?: string;
    'aria-describedby'?: string;
  } = {};

  if (ariaLabel !== undefined) ariaProps['aria-label'] = ariaLabel;
  if (ariaLabelledBy !== undefined) ariaProps['aria-labelledby'] = ariaLabelledBy;
  if (ariaDescribedBy === null) ariaProps['aria-describedby'] = undefined;
  else if (ariaDescribedBy !== undefined) ariaProps['aria-describedby'] = ariaDescribedBy;

  return (
    <Dialog.Root
      open={open}
      onOpenChange={(nextOpen) => {
        if (!nextOpen && dismissible) {
          onClose();
        }
      }}
    >
      <Dialog.Portal>
        <Dialog.Overlay className={overlayClassName}>
          <Dialog.Content
            ref={contentRef}
            className={contentClassName}
            {...ariaProps}
            onOpenAutoFocus={(event) => {
              const active = document.activeElement;
              if (active instanceof HTMLElement && active !== document.body) {
                restoreFocusRef.current = active;
              }
              if (initialFocusRef?.current) {
                event.preventDefault();
                initialFocusRef.current.focus();
              }
            }}
            onCloseAutoFocus={(event) => {
              const target = restoreFocusRef.current ?? returnFocusRef?.current ?? null;
              restoreFocusRef.current = null;
              if (target && target.isConnected) {
                event.preventDefault();
                target.focus();
              }
            }}
            onEscapeKeyDown={(event) => {
              const target = event.target;
              const isInside = target instanceof Node && Boolean(contentRef.current?.contains(target));
              const isInOtherDialog = !isInside
                && target instanceof Element
                && target.closest('[role="dialog"]') !== null;
              if (isInOtherDialog) {
                ignoredParentEscapeEvents.add(event);
                event.preventDefault();
                return;
              }
              if (!dismissible) {
                event.preventDefault();
              }
            }}
            onKeyDown={(event) => {
              if (event.key !== 'Escape' || event.nativeEvent.isComposing) return;
              event.stopPropagation();
              if (
                dismissible
                && (!event.defaultPrevented || ignoredParentEscapeEvents.has(event.nativeEvent))
              ) {
                event.preventDefault();
                onClose();
              }
            }}
            onPointerDownOutside={(event) => {
              if (!dismissible || !closeOnBackdropClick) {
                event.preventDefault();
              }
            }}
            onInteractOutside={(event) => {
              if (!dismissible || !closeOnBackdropClick) {
                event.preventDefault();
              }
            }}
          >
            {children}
          </Dialog.Content>
        </Dialog.Overlay>
      </Dialog.Portal>
    </Dialog.Root>
  );
}
