import { useEffect, useRef, useState } from 'react';
import type { JSX } from 'react';
import { api } from '../../api/client';
import type { ProjectResponse } from '../../api/types';
import { userFacingError } from '../../utils/uiText';
import AccessibleModal, {
  AccessibleModalDescription,
  AccessibleModalTitle,
} from '../ui/AccessibleModal';

export interface ArchiveProjectDialogProps {
  project: ProjectResponse | null;
  open: boolean;
  isWorking?: boolean;
  onClose: () => void;
  onArchived: (project: ProjectResponse) => void;
}

export default function ArchiveProjectDialog({
  project,
  open,
  isWorking = false,
  onClose,
  onArchived,
}: ArchiveProjectDialogProps): JSX.Element {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const cancelRef = useRef<HTMLButtonElement | null>(null);

  useEffect(() => {
    if (open) {
      setError(null);
      setBusy(false);
    }
  }, [open, project?.project_id]);

  const confirmArchive = async (): Promise<void> => {
    if (!project || busy) return;
    setBusy(true);
    setError(null);
    try {
      await api.archiveProject(project.project_id);
      onArchived(project);
      onClose();
    } catch (err) {
      setError(userFacingError(err, '归档失败，请稍后重试。'));
    } finally {
      setBusy(false);
    }
  };

  return (
    <AccessibleModal
      open={open && Boolean(project)}
      onClose={onClose}
      dismissible={!busy}
      closeOnBackdropClick={!busy}
      overlayClassName="archive-modal-backdrop"
      contentClassName="archive-modal-dialog"
      initialFocusRef={cancelRef}
    >
      <button
        type="button"
        className="archive-modal-close"
        onClick={onClose}
        aria-label="关闭归档确认框"
        disabled={busy}
      >
        ×
      </button>
      <span className="archive-modal-kicker">作品归档 · 可随时恢复</span>
      <AccessibleModalTitle asChild>
        <h2>归档《{project?.name ?? ''}》？</h2>
      </AccessibleModalTitle>
      <AccessibleModalDescription asChild>
        <p>
          归档后，这部作品会从活跃书架和统计概览中隐藏。本地章节正文、已确认设定与历史记录都会完整保留，你可以随时在「已归档」筛选中恢复到书架。
        </p>
      </AccessibleModalDescription>

      {isWorking && (
        <div className="archive-modal-warning" role="status">
          <b>创作助手正在生成内容</b>
          <p>这部作品当前有正在运行的创作任务。现在归档会先将其从活跃书架隐藏，建议确认不需要继续盯着当前进度后再归档。</p>
        </div>
      )}

      {error && (
        <div className="desk-alert archive-modal-error" role="alert">
          {error}
        </div>
      )}

      <div className="archive-modal-actions">
        <button
          ref={cancelRef}
          type="button"
          className="archive-modal-cancel"
          onClick={onClose}
          disabled={busy}
        >
          取消
        </button>
        <button
          type="button"
          className="archive-modal-confirm"
          onClick={() => void confirmArchive()}
          disabled={busy}
        >
          {busy ? '归档中…' : '确认归档'}
        </button>
      </div>
    </AccessibleModal>
  );
}
