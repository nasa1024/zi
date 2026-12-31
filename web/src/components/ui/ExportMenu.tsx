import * as DropdownMenu from '@radix-ui/react-dropdown-menu';
import { useRef, useState } from 'react';
import type { JSX } from 'react';
import { api } from '../../api/client';
import type { ExportProjectParams } from '../../api/types';
import { userFacingError } from '../../utils/uiText';
import { StatusBanner } from './StatusBanner';

export interface ExportMenuOption {
  id: string;
  label: string;
  detail?: string;
  params: ExportProjectParams;
}

export interface ExportMenuProps {
  projectId: string;
  options: ExportMenuOption[];
  buttonLabel?: string;
  buttonClassName?: string;
  align?: 'left' | 'right';
  placement?: 'down' | 'up';
  disabled?: boolean;
  onBeforeExport?: () => Promise<boolean>;
  onError?: (message: string) => void;
  onSuccess?: (filename: string) => void;
}

export interface RunExportSelectionArgs {
  projectId: string;
  option: ExportMenuOption;
  onBeforeExport?: () => Promise<boolean>;
  downloadExport?: typeof api.downloadProjectExport;
  setDownloadingId: (id: string | null) => void;
  setLocalError: (message: string | null) => void;
  setOpen: (open: boolean) => void;
  onSuccess?: (filename: string) => void;
  onError?: (message: string) => void;
}

export async function runExportSelection({
  projectId,
  option,
  onBeforeExport,
  downloadExport = (id, params) => api.downloadProjectExport(id, params),
  setDownloadingId,
  setLocalError,
  setOpen,
  onSuccess,
  onError,
}: RunExportSelectionArgs): Promise<boolean> {
  setLocalError(null);
  setDownloadingId(option.id);
  try {
    if (onBeforeExport) {
      const canProceed = await onBeforeExport();
      if (!canProceed) {
        setDownloadingId(null);
        setOpen(false);
        return false;
      }
    }
    const filename = await downloadExport(projectId, option.params);
    setDownloadingId(null);
    setOpen(false);
    onSuccess?.(filename);
    return true;
  } catch (err) {
    const message = userFacingError(err, '导出失败，请稍后重试。');
    setDownloadingId(null);
    setLocalError(message);
    onError?.(message);
    return false;
  }
}

export default function ExportMenu({
  projectId,
  options,
  buttonLabel = '导出',
  buttonClassName = 'nf-export-trigger',
  align = 'right',
  placement = 'down',
  disabled = false,
  onBeforeExport,
  onError,
  onSuccess,
}: ExportMenuProps): JSX.Element {
  const [open, setOpen] = useState(false);
  const [downloadingId, setDownloadingId] = useState<string | null>(null);
  const [localError, setLocalError] = useState<string | null>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);

  const handleOpenChange = (nextOpen: boolean) => {
    if (nextOpen) {
      setLocalError(null);
    }
    setOpen(nextOpen);
  };

  const handleSelect = async (option: ExportMenuOption) => {
    if (downloadingId !== null) return;
    await runExportSelection({
      projectId,
      option,
      onBeforeExport,
      setDownloadingId,
      setLocalError,
      setOpen,
      onSuccess,
      onError,
    });
  };

  const contentAlign = align === 'left' ? 'start' : 'end';
  const contentSide = placement === 'up' ? 'top' : 'bottom';

  return (
    <div className={`nf-export-menu align-${align} placement-${placement}`}>
      <DropdownMenu.Root open={open} onOpenChange={handleOpenChange}>
        <DropdownMenu.Trigger asChild>
          <button
            ref={triggerRef}
            type="button"
            className={buttonClassName}
            disabled={disabled || downloadingId !== null}
          >
            {downloadingId ? '导出中…' : buttonLabel}
          </button>
        </DropdownMenu.Trigger>
        <DropdownMenu.Portal>
          <DropdownMenu.Content
            className="nf-export-popover"
            align={contentAlign}
            side={contentSide}
            sideOffset={8}
            collisionPadding={12}
            loop
            aria-label="选择导出格式与范围"
            onCloseAutoFocus={(event) => {
              const trigger = triggerRef.current;
              if (trigger && trigger.isConnected && !trigger.disabled) {
                event.preventDefault();
                trigger.focus();
              }
            }}
          >
            {options.map((option) => (
              <DropdownMenu.Item
                key={option.id}
                className="nf-export-item"
                disabled={downloadingId !== null}
                onSelect={(event) => {
                  event.preventDefault();
                  void handleSelect(option);
                }}
              >
                <span>{downloadingId === option.id ? `正在导出：${option.label}` : option.label}</span>
                {option.detail && <small>{option.detail}</small>}
              </DropdownMenu.Item>
            ))}
            {localError && (
              <StatusBanner tone="err" className="nf-export-error">
                {localError}
              </StatusBanner>
            )}
          </DropdownMenu.Content>
        </DropdownMenu.Portal>
      </DropdownMenu.Root>
    </div>
  );
}
