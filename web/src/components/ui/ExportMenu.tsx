import { useEffect, useId, useRef, useState } from 'react';
import type { JSX } from 'react';
import { api } from '../../api/client';
import type { ExportProjectParams } from '../../api/types';
import { userFacingError } from '../../utils/uiText';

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
  onError?: (message: string) => void;
  onSuccess?: (filename: string) => void;
}

export default function ExportMenu({
  projectId,
  options,
  buttonLabel = '导出',
  buttonClassName = 'nf-export-trigger',
  align = 'right',
  placement = 'down',
  disabled = false,
  onError,
  onSuccess,
}: ExportMenuProps): JSX.Element {
  const [open, setOpen] = useState(false);
  const [downloadingId, setDownloadingId] = useState<string | null>(null);
  const [localError, setLocalError] = useState<string | null>(null);
  const rootRef = useRef<HTMLDivElement>(null);
  const menuId = useId();

  useEffect(() => {
    if (!open) return undefined;
    const handlePointerDown = (event: MouseEvent) => {
      if (rootRef.current && !rootRef.current.contains(event.target as Node)) {
        setOpen(false);
      }
    };
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        setOpen(false);
      }
    };
    document.addEventListener('mousedown', handlePointerDown);
    document.addEventListener('keydown', handleKeyDown);
    return () => {
      document.removeEventListener('mousedown', handlePointerDown);
      document.removeEventListener('keydown', handleKeyDown);
    };
  }, [open]);

  const handleSelect = async (option: ExportMenuOption) => {
    setLocalError(null);
    setDownloadingId(option.id);
    try {
      const filename = await api.downloadProjectExport(projectId, option.params);
      setOpen(false);
      onSuccess?.(filename);
    } catch (err) {
      const message = userFacingError(err, '导出失败，请稍后重试。');
      setLocalError(message);
      onError?.(message);
    } finally {
      setDownloadingId(null);
    }
  };

  return (
    <div className={`nf-export-menu align-${align} placement-${placement}`} ref={rootRef}>
      <button
        type="button"
        className={buttonClassName}
        aria-expanded={open}
        aria-haspopup="menu"
        aria-controls={open ? menuId : undefined}
        disabled={disabled || downloadingId !== null}
        onClick={() => {
          setLocalError(null);
          setOpen((prev) => !prev);
        }}
      >
        {downloadingId ? '导出中…' : buttonLabel}
      </button>
      {open && (
        <div
          id={menuId}
          className="nf-export-popover"
          role="menu"
          aria-label="选择导出格式与范围"
        >
          {options.map((option) => (
            <button
              key={option.id}
              type="button"
              role="menuitem"
              className="nf-export-item"
              disabled={downloadingId !== null}
              onClick={() => { void handleSelect(option); }}
            >
              <span>{downloadingId === option.id ? `正在导出：${option.label}` : option.label}</span>
              {option.detail && <small>{option.detail}</small>}
            </button>
          ))}
          {localError && (
            <div className="nf-export-error" role="alert">
              {localError}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
