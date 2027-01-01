import * as Tabs from '@radix-ui/react-tabs';
import { useEffect, useMemo, useRef, useState } from 'react';
import type { JSX } from 'react';
import { api } from '../../api/client';
import type {
  ChapterDraftRevisionDetail,
  ChapterDraftRevisionSummary,
} from '../../api/types';
import { computeDraftLineDiff } from '../../utils/draftDiff';
import type { DraftDiffResult } from '../../utils/draftDiff';
import { userFacingError } from '../../utils/uiText';
import AccessibleModal, {
  AccessibleModalDescription,
  AccessibleModalTitle,
} from '../ui/AccessibleModal';
import ConfirmDialog from '../ui/ConfirmDialog';
import type { ConfirmDialogAction } from '../ui/ConfirmDialog';
import ScrollableRegion from '../ui/ScrollableRegion';

export interface DraftRevisionPreviewTabsProps {
  viewMode: 'diff' | 'full';
  onViewModeChange: (nextMode: 'diff' | 'full') => void;
  loading: boolean;
  loadError: string | null;
  detail: ChapterDraftRevisionDetail | null;
  diff: DraftDiffResult | null;
}

export function DraftRevisionPreviewTabs({
  viewMode,
  onViewModeChange,
  loading,
  loadError,
  detail,
  diff,
}: DraftRevisionPreviewTabsProps): JSX.Element {
  const showPreview = !loading && !loadError && detail != null && diff != null;

  return (
    <Tabs.Root
      className="draft-revision-tabs-root"
      value={viewMode}
      onValueChange={(value) => {
        if (value === 'diff' || value === 'full') {
          onViewModeChange(value);
        }
      }}
    >
      <Tabs.List className="draft-revision-tabs" aria-label="修订预览模式">
        <Tabs.Trigger
          value="diff"
          className={viewMode === 'diff' ? 'active' : ''}
          disabled={loading}
        >
          差异对照
        </Tabs.Trigger>
        <Tabs.Trigger
          value="full"
          className={viewMode === 'full' ? 'active' : ''}
          disabled={loading}
        >
          历史全文
        </Tabs.Trigger>
      </Tabs.List>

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

      <Tabs.Content value="diff" className="draft-revision-tab-panel" tabIndex={-1}>
        {showPreview && (
          <ScrollableRegion className="draft-revision-preview-box" label="与当前正文的差异">
            {diff.identical ? (
              <div className="draft-diff-identical">
                该历史修订与当前编辑器中的正文完全一致。
              </div>
            ) : (
              <div className="draft-diff-lines">
                {diff.lines.map((line, index) => (
                  <div key={`${line.kind}-${index}`} className={`draft-diff-line ${line.kind}`}>
                    <span className="draft-diff-gutter" aria-hidden="true">
                      {line.kind === 'added' ? '+' : line.kind === 'removed' ? '−' : ' '}
                    </span>
                    <span className="draft-diff-text">{line.text || '\u00a0'}</span>
                  </div>
                ))}
              </div>
            )}
          </ScrollableRegion>
        )}
      </Tabs.Content>

      <Tabs.Content value="full" className="draft-revision-tab-panel" tabIndex={-1}>
        {showPreview && (
          <ScrollableRegion className="draft-revision-preview-box" label="历史修订全文">
            <pre className="draft-revision-fulltext">{detail.draft_text}</pre>
          </ScrollableRegion>
        )}
      </Tabs.Content>
    </Tabs.Root>
  );
}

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
  const restoreButtonRef = useRef<HTMLButtonElement | null>(null);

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
      setConfirmStep('idle');
    } catch (error: unknown) {
      setRestoreError(userFacingError(error, '恢复修订失败，请稍后重试。'));
      setConfirmStep('idle');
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
        setConfirmStep('idle');
        return;
      }
      await onRestore(revision);
      setConfirmStep('idle');
    } catch (error: unknown) {
      setRestoreError(userFacingError(error, '恢复修订失败，请稍后重试。'));
      setConfirmStep('idle');
    } finally {
      setSavingBeforeRestore(false);
    }
  };

  const confirmOpen = Boolean(revision) && confirmStep !== 'idle';
  const hasLocalDraftToSave = currentText.trim().length > 0;
  const isDirtyPrompt = confirmStep === 'dirty-prompt';

  const dirtyDiscardAction: ConfirmDialogAction | undefined =
    isDirtyPrompt && hasLocalDraftToSave
      ? {
          label: '放弃未保存修改并恢复',
          busyLabel: '正在恢复…',
          tone: 'danger',
          onClick: executeRestore,
        }
      : undefined;

  return (
    <AccessibleModal
      open={open}
      onClose={onClose}
      dismissible={!busy && !confirmOpen}
      closeOnBackdropClick={!busy && !confirmOpen}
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

      <DraftRevisionPreviewTabs
        viewMode={viewMode}
        onViewModeChange={setViewMode}
        loading={loading}
        loadError={loadError}
        detail={detail}
        diff={diff}
      />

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

      <div className="replan-actions">
        <button type="button" onClick={onClose} disabled={busy}>
          关闭
        </button>
        {revision && (!revision.is_current || dirty) && (
          <button
            ref={restoreButtonRef}
            type="button"
            className="primary"
            disabled={!canStartRestore || busy}
            onClick={handleRestoreClick}
          >
            {restoring ? '正在恢复…' : `恢复为第 ${revision.revision_round} 次修订`}
          </button>
        )}
      </div>

      <ConfirmDialog
        open={confirmOpen}
        kicker={isDirtyPrompt ? '未保存修改处理' : '确认恢复修订'}
        title={
          isDirtyPrompt
            ? '编辑器中有未保存的本地修改'
            : `确认恢复为第 ${revision?.revision_round ?? 0} 次修订？`
        }
        description={
          isDirtyPrompt
            ? `直接恢复会用第 ${revision?.revision_round ?? 0} 次修订替换当前编辑器内容。你可以先将当前修改保存为一个新修订，或直接放弃未保存内容。`
            : '系统会将该版本正文追加保存为新的最新修订，当前版本也会保留在历史列表中，随时可以撤销回退。'
        }
        cancelLabel="取消"
        confirmLabel={
          isDirtyPrompt
            ? (hasLocalDraftToSave ? '先保存当前修改，再恢复此版本' : '放弃未保存修改并恢复')
            : '确认恢复'
        }
        confirmTone={isDirtyPrompt && !hasLocalDraftToSave ? 'danger' : 'default'}
        busyLabel={isDirtyPrompt && hasLocalDraftToSave ? '正在保存并恢复…' : '正在恢复…'}
        busy={busy}
        secondaryAction={dirtyDiscardAction}
        returnFocusRef={restoreButtonRef}
        onCancel={() => setConfirmStep('idle')}
        onConfirm={isDirtyPrompt && hasLocalDraftToSave ? handleSaveThenRestore : executeRestore}
      />
    </AccessibleModal>
  );
}
