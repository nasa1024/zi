import { useEffect, useMemo, useRef, useState } from 'react';
import type { JSX } from 'react';
import { api } from '../../api/client';
import type {
  ChapterDraftRevisionDetail,
  ChapterDraftRevisionSummary,
} from '../../api/types';
import { computeDraftLineDiff } from '../../utils/draftDiff';
import { userFacingError } from '../../utils/uiText';
import AccessibleModal, {
  AccessibleModalDescription,
  AccessibleModalTitle,
} from '../ui/AccessibleModal';

interface DraftRevisionDialogProps {
  projectId: string;
  chapter: number;
  contentLanguage?: string | null;
  revision: ChapterDraftRevisionSummary | null;
  currentText: string;
  currentRevisionRound: number | null;
  dirty: boolean;
  restoreBlockedReason: string | null;
  restoring: boolean;
  onClose: () => void;
  onSaveLocalFirst: () => Promise<boolean>;
  onRestore: (revision: ChapterDraftRevisionSummary) => Promise<void>;
}

function formatFullTime(value: string): string {
  if (!value) return '时间未知';
  const normalized = value.includes('T') ? value : `${value.replace(' ', 'T')}Z`;
  const parsed = new Date(normalized);
  if (Number.isNaN(parsed.getTime())) return value;
  const pad = (n: number): string => String(n).padStart(2, '0');
  return `${parsed.getFullYear()}-${pad(parsed.getMonth() + 1)}-${pad(parsed.getDate())} ${pad(parsed.getHours())}:${pad(parsed.getMinutes())}`;
}

function formatWordCount(count: number, contentLanguage?: string | null): string {
  if ((contentLanguage ?? 'zh-CN').toLowerCase().startsWith('en')) {
    return `${count} 词`;
  }
  return `${count} 字`;
}

export default function DraftRevisionDialog({
  projectId,
  chapter,
  contentLanguage,
  revision,
  currentText,
  currentRevisionRound,
  dirty,
  restoreBlockedReason,
  restoring,
  onClose,
  onSaveLocalFirst,
  onRestore,
}: DraftRevisionDialogProps): JSX.Element {
  const [detail, setDetail] = useState<ChapterDraftRevisionDetail | null>(null);
  const [loading, setLoading] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [restoreError, setRestoreError] = useState<string | null>(null);
  const [viewMode, setViewMode] = useState<'diff' | 'full'>('diff');
  const [confirmStep, setConfirmStep] = useState<'idle' | 'confirm' | 'dirty-prompt'>('idle');
  const [savingBeforeRestore, setSavingBeforeRestore] = useState(false);
  const closeButtonRef = useRef<HTMLButtonElement | null>(null);

  const open = revision != null;
  const busy = restoring || savingBeforeRestore;

  useEffect(() => {
    if (!revision) {
      setDetail(null);
      setLoadError(null);
      setRestoreError(null);
      setConfirmStep('idle');
      return;
    }

    let cancelled = false;
    setLoading(true);
    setDetail(null);
    setLoadError(null);
    setRestoreError(null);
    setViewMode(revision.is_current && !dirty ? 'full' : 'diff');
    setConfirmStep('idle');

    void api.getChapterDraftRevision(projectId, chapter, revision.revision_id)
      .then((loaded) => {
        if (cancelled) return;
        setDetail(loaded);
      })
      .catch((error: unknown) => {
        if (cancelled) return;
        setLoadError(userFacingError(error, '无法读取该历史修订的正文，请稍后重试。'));
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });

    return () => {
      cancelled = true;
    };
  }, [chapter, dirty, projectId, revision]);

  const diff = useMemo(() => {
    if (!detail) return null;
    return computeDraftLineDiff(currentText, detail.draft_text);
  }, [currentText, detail]);

  const canStartRestore = Boolean(
    revision
    && detail
    && !loading
    && !loadError
    && !restoreBlockedReason
    && (!revision.is_current || dirty),
  );

  const handleRestoreClick = (): void => {
    if (!canStartRestore || busy) return;
    setRestoreError(null);
    if (dirty) {
      setConfirmStep('dirty-prompt');
    } else {
      setConfirmStep('confirm');
    }
  };

  const executeRestore = async (): Promise<void> => {
    if (!revision || busy) return;
    setRestoreError(null);
    try {
      await onRestore(revision);
    } catch (error: unknown) {
      setRestoreError(userFacingError(error, '恢复修订失败，请稍后重试。'));
    }
  };

  const handleSaveThenRestore = async (): Promise<void> => {
    if (!revision || busy) return;
    setRestoreError(null);
    setSavingBeforeRestore(true);
    try {
      const saved = await onSaveLocalFirst();
      if (!saved) {
        setRestoreError('当前修改尚未成功保存，已取消恢复。请先处理保存错误或选择放弃未保存修改。');
        return;
      }
      await onRestore(revision);
    } catch (error: unknown) {
      setRestoreError(userFacingError(error, '恢复修订失败，请稍后重试。'));
    } finally {
      setSavingBeforeRestore(false);
    }
  };

  return (
    <AccessibleModal
      open={open}
      onClose={onClose}
      dismissible={!busy}
      closeOnBackdropClick={!busy}
      overlayClassName="replan-backdrop"
      contentClassName="replan-dialog has-preview draft-revision-dialog"
      initialFocusRef={closeButtonRef}
    >
      <button
        ref={closeButtonRef}
        type="button"
        className="replan-close"
        onClick={onClose}
        aria-label="关闭草稿历史预览"
        disabled={busy}
      >
        ×
      </button>

      <span className="replan-kicker">草稿历史 · 非破坏性恢复</span>
      <AccessibleModalTitle asChild>
        <h2>
          {revision
            ? `第 ${chapter} 章 · 第 ${revision.revision_round} 次修订`
            : `第 ${chapter} 章草稿修订`}
        </h2>
      </AccessibleModalTitle>
      <AccessibleModalDescription asChild>
        <p>
          只读预览历史正文与当前编辑器的差异。恢复时会追加为新的最新修订，所有旧版本都会完整保留。
        </p>
      </AccessibleModalDescription>

      {revision && (
        <div className="draft-revision-meta-bar">
          <span>保存时间：{formatFullTime(revision.created_at)}</span>
          <span>字数：{formatWordCount(revision.word_count, contentLanguage)}</span>
          {currentRevisionRound != null && (
            <span>当前最新：第 {currentRevisionRound} 次修订</span>
          )}
          {diff && !diff.identical && (
            <span className="draft-diff-counts">
              <em className="added">+{diff.addedCount} 行恢复</em>
              <em className="removed">-{diff.removedCount} 行移出</em>
            </span>
          )}
          {diff && diff.identical && (
            <span className="draft-diff-counts">与当前编辑器正文一致</span>
          )}
        </div>
      )}

      <div className="draft-revision-tabs" role="tablist" aria-label="修订预览模式">
        <button
          type="button"
          role="tab"
          aria-selected={viewMode === 'diff'}
          className={viewMode === 'diff' ? 'active' : ''}
          onClick={() => setViewMode('diff')}
          disabled={loading}
        >
          差异对照
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={viewMode === 'full'}
          className={viewMode === 'full' ? 'active' : ''}
          onClick={() => setViewMode('full')}
          disabled={loading}
        >
          历史全文
        </button>
      </div>

      {loading && (
        <div className="draft-revision-status" role="status">
          正在读取历史修订正文…
        </div>
      )}

      {loadError && (
        <div className="workspace-banner" role="alert">
          {loadError}
        </div>
      )}

      {!loading && !loadError && detail && diff && (
        <div className="draft-revision-preview-box" aria-label="历史修订只读内容">
          {viewMode === 'diff' ? (
            diff.identical ? (
              <div className="draft-diff-identical">
                该历史修订与当前编辑器中的正文完全一致。
              </div>
            ) : (
              <div className="draft-diff-lines" role="region" aria-label="与当前正文的差异">
                {diff.lines.map((line, index) => (
                  <div key={`${line.kind}-${index}`} className={`draft-diff-line ${line.kind}`}>
                    <span className="draft-diff-gutter" aria-hidden="true">
                      {line.kind === 'added' ? '+' : line.kind === 'removed' ? '−' : ' '}
                    </span>
                    <span className="draft-diff-text">{line.text || '\u00a0'}</span>
                  </div>
                ))}
              </div>
            )
          ) : (
            <pre className="draft-revision-fulltext">{detail.draft_text}</pre>
          )}
        </div>
      )}

      {restoreBlockedReason && (
        <div className="draft-revision-guard-banner" role="alert">
          {restoreBlockedReason}
        </div>
      )}

      {restoreError && (
        <div className="workspace-banner" role="alert">
          {restoreError}
        </div>
      )}

      {confirmStep === 'dirty-prompt' && revision && (
        <div className="draft-revision-confirm-box" role="alertdialog" aria-label="未保存修改处理">
          <b>编辑器中有未保存的本地修改</b>
          <p>
            直接恢复会用第 {revision.revision_round} 次修订替换当前编辑器内容。你可以先将当前修改保存为一个新修订，或直接放弃未保存内容。
          </p>
          <div className="draft-revision-confirm-actions">
            {currentText.trim().length > 0 && (
              <button
                type="button"
                className="primary"
                disabled={busy}
                onClick={() => void handleSaveThenRestore()}
              >
                {savingBeforeRestore ? '正在保存并恢复…' : '先保存当前修改，再恢复此版本'}
              </button>
            )}
            <button
              type="button"
              className="danger"
              disabled={busy}
              onClick={() => void executeRestore()}
            >
              {restoring ? '正在恢复…' : '放弃未保存修改并恢复'}
            </button>
            <button
              type="button"
              disabled={busy}
              onClick={() => setConfirmStep('idle')}
            >
              取消
            </button>
          </div>
        </div>
      )}

      {confirmStep === 'confirm' && revision && (
        <div className="draft-revision-confirm-box" role="alertdialog" aria-label="确认恢复修订">
          <b>确认恢复为第 {revision.revision_round} 次修订？</b>
          <p>
            系统会将该版本正文追加保存为新的最新修订，当前版本也会保留在历史列表中，随时可以撤销回退。
          </p>
          <div className="draft-revision-confirm-actions">
            <button
              type="button"
              className="primary"
              disabled={busy}
              onClick={() => void executeRestore()}
            >
              {restoring ? '正在恢复…' : '确认恢复'}
            </button>
            <button
              type="button"
              disabled={busy}
              onClick={() => setConfirmStep('idle')}
            >
              取消
            </button>
          </div>
        </div>
      )}

      <div className="replan-actions">
        <button type="button" onClick={onClose} disabled={busy}>
          关闭
        </button>
        {revision && (!revision.is_current || dirty) && confirmStep === 'idle' && (
          <button
            type="button"
            className="primary"
            disabled={!canStartRestore || busy}
            onClick={handleRestoreClick}
          >
            {restoring ? '正在恢复…' : `恢复为第 ${revision.revision_round} 次修订`}
          </button>
        )}
      </div>
    </AccessibleModal>
  );
}
