import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { JSX, ReactNode, RefObject } from 'react';
import { api } from '../../api/client';
import type { PassageAction, SSEStageEvent } from '../../api/types';
import { countContentUnits } from '../../utils/contentCount';
import { agentStageLabel, contentLanguageLabel, userFacingError } from '../../utils/uiText';
import ProgressMeter from '../ui/ProgressMeter';
import {
  computeInlineDiff,
  createPassageUndoSnapshot,
  extractSelectionContext,
  hasActionableSelection,
  isPassageUndoValid,
  isSelectionStale,
  isUndoKeyShortcut,
  PASSAGE_MAX_INSTRUCTION_CHARS,
  PASSAGE_MAX_SELECTED_CHARS,
  readTextareaSelection,
  splicePassageReplacement,
  type PassageSelectionSnapshot,
  type PassageUndoSnapshot,
  type TextSelectionSpan,
} from './passageUtils';
import '../../styles/writing-redesign.css';

export type AutosaveState =
  | 'idle'
  | 'dirty'
  | 'saving'
  | 'saved'
  | 'offline_backup'
  | 'conflict';

export interface PendingDraftBackup {
  text: string;
  updatedAt: string;
}

export interface ChapterEditorProps {
  projectId?: string;
  baseRevisionId?: string | null;
  chapter: number;
  title: string;
  goal?: string | null;
  text: string;
  textareaRef: RefObject<HTMLTextAreaElement | null>;
  dirty: boolean;
  canSave: boolean;
  saving: boolean;
  saveMessage: string;
  autosaveState?: AutosaveState;
  pendingBackup?: PendingDraftBackup | null;
  onRestoreBackup?: () => void;
  onDiscardBackup?: () => void;
  generating: boolean;
  awaitingGenerationSettlement?: boolean;
  generationFinished?: boolean;
  generationStages: SSEStageEvent[];
  generationError?: string | null;
  contentLanguage?: string | null;
  /** Stops waiting for SSE only; the page keeps generation locked until the backend run settles. */
  onCancelGeneration?: () => void;
  /** True when an inline passage preview or SSE stream is open. Disables overlapping whole-chapter generation. */
  passageOpen?: boolean;
  onPassageOpenChange?: (open: boolean) => void;
  /** Optional override for SSE passage stream client (primarily for tests). */
  onRevisePassageStream?: typeof api.revisePassageStream;
  /** Optional profile target. Keep the stat visible without inventing a target when absent. */
  targetWords?: number | null;
  /** Distraction-free focus mode state and toggle callback. */
  focusMode?: boolean;
  onToggleFocusMode?: () => void;
  /** Optional hand-off to the next chapter after a draft is accepted. */
  onContinue?: () => void;
  canContinue?: boolean;
  canEdit?: boolean;
  onChange: (value: string) => void;
  onSave: () => void;
  onGenerate: () => void;
  onOpenManuscriptSearch?: () => void;
  exportSlot?: ReactNode;
}

const PASSAGE_ACTION_LABELS: Record<PassageAction, string> = {
  rewrite: '改写',
  expand: '扩写',
  shorten: '精简',
  continue: '续写',
};

const STAGE_LABELS: Record<string, string> = {
  recall: '读取前文与已确认设定',
  plan: '核对本章目标',
  candidates: '准备候选正文',
  draft: '生成正文',
  check: '检查设定冲突',
  plan_alignment: '核对故事路线',
  gate: '检查正文质量',
  plan_reconcile: '更新后续计划',
  settle: '更新已确认设定',
  quality: '评估文本表现',
};

const STAGE_ORDER = Object.keys(STAGE_LABELS);

function stageLabel(stage: string): string {
  const normalized = stage.trim().toLowerCase();
  return STAGE_LABELS[normalized] ?? agentStageLabel(normalized);
}

function stageStatusClass(status: string, active: boolean): string {
  const normalized = status.trim().toLowerCase();
  if (['blocked', 'error', 'failed', 'circuit_broken'].includes(normalized)) return 'blocked';
  if (['ok', 'completed', 'complete', 'done', 'success'].includes(normalized)) return 'done';
  if (['skipped', 'degraded'].includes(normalized)) return 'muted';
  if (active) return 'active';
  return 'pending';
}

function rawNumericDetail(detail: Record<string, unknown>, keys: string[]): number | null {
  for (const key of keys) {
    const raw = detail[key];
    if (typeof raw === 'number' && Number.isFinite(raw)) {
      return raw;
    }
    if (typeof raw === 'string' && raw.trim() !== '') {
      const parsed = Number(raw);
      if (Number.isFinite(parsed)) return parsed;
    }
  }
  return null;
}

function percentDetail(detail: Record<string, unknown>, keys: string[]): number | null {
  const value = rawNumericDetail(detail, keys);
  if (value == null) return null;
  return value >= 0 && value <= 1 ? value * 100 : value;
}

function clampPercent(value: number): number {
  return Math.max(0, Math.min(100, value));
}

function stageProgress(stages: SSEStageEvent[], generating: boolean, finished: boolean): number {
  if (finished) return 100;
  if (stages.length === 0) return generating ? 8 : 0;
  const latest = stages[stages.length - 1];
  const explicit = percentDetail(latest.detail ?? {}, [
    'progress', 'progress_pct', 'progress_percent', 'percentage', 'percent',
  ]);
  if (explicit != null) return clampPercent(explicit);

  const doneCount = stages.filter((stage) => stage.status === 'ok' || stage.status === 'completed').length;
  const inferred = (doneCount / STAGE_ORDER.length) * 100;
  if (generating) return clampPercent(Math.max(8, inferred));
  return clampPercent(inferred);
}

function stageEta(stages: SSEStageEvent[]): string | null {
  if (stages.length === 0) return null;
  const detail = stages[stages.length - 1].detail ?? {};
  const seconds = rawNumericDetail(detail, ['eta_seconds', 'remaining_seconds', 'eta']);
  if (seconds == null || seconds < 0) return null;
  return `${Math.max(1, Math.round(seconds))} 秒后完成`;
}

export type ManuscriptEscapeTarget = 'popover' | 'toolbar' | 'undo' | null;

export function resolveManuscriptEscapeTarget(state: {
  hasPopover: boolean;
  hasSelection: boolean;
  hasUndo: boolean;
}): ManuscriptEscapeTarget {
  if (state.hasPopover) return 'popover';
  if (state.hasSelection) return 'toolbar';
  if (state.hasUndo) return 'undo';
  return null;
}

export function scheduleTextareaFocusRestore(
  textareaRef: RefObject<HTMLTextAreaElement | null>,
  suppressNextSelectRef: RefObject<boolean>,
  range?: { start: number; end: number } | null,
  scheduleFrame: (cb: () => void) => number = (cb) => window.requestAnimationFrame(cb),
): void {
  scheduleFrame(() => {
    const el = textareaRef.current;
    if (!el) return;
    suppressNextSelectRef.current = true;
    el.focus();
    if (range) {
      const max = el.value.length;
      const start = Math.max(0, Math.min(range.start, max));
      const end = Math.max(start, Math.min(range.end, max));
      el.setSelectionRange(start, end);
    }
  });
}

export interface PassageDiffPopoverProps {
  popoverRef?: RefObject<HTMLElement | null>;
  snapshot: PassageSelectionSnapshot;
  streaming: boolean;
  stageText: string;
  proposedText: string;
  error: string | null;
  selectionStale: boolean;
  meta: { tokens?: number; usd?: number; model?: string } | null;
  numberLocale: string;
  diffSegments: ReturnType<typeof computeInlineDiff>;
  onAccept: () => void;
  onRetry: () => void;
  onClose: () => void;
}

export function PassageDiffPopover({
  popoverRef,
  snapshot,
  streaming,
  stageText,
  proposedText,
  error,
  selectionStale,
  meta,
  numberLocale,
  diffSegments,
  onAccept,
  onRetry,
  onClose,
}: PassageDiffPopoverProps): JSX.Element {
  const originalLabel = snapshot.action === 'continue' ? '光标前文' : '原文';
  const proposedLabel = snapshot.action === 'continue' ? '建议续写' : '建议改写';

  return (
    <section
      ref={popoverRef}
      className="passage-diff-popover"
      tabIndex={-1}
      role="region"
      aria-label="段落改写预览"
      aria-live="polite"
    >
      <div className="passage-diff-head">
        <div className="passage-diff-title">
          <span className="passage-diff-badge">
            {PASSAGE_ACTION_LABELS[snapshot.action]}
          </span>
          <strong>
            {snapshot.action === 'continue' ? '光标续写预览' : '局部改写对比'}
          </strong>
          {snapshot.instruction && (
            <span className="passage-diff-instruction">
              指令：{snapshot.instruction}
            </span>
          )}
        </div>
        <div className="passage-diff-meta">
          {meta?.tokens != null && (
            <span>{meta.tokens.toLocaleString(numberLocale)} tokens</span>
          )}
          <button
            type="button"
            className="passage-toolbar-dismiss"
            onClick={onClose}
            aria-label="关闭段落预览"
          >
            ×
          </button>
        </div>
      </div>

      {streaming && (
        <div className="passage-diff-loading">
          <span className="nf-spin" aria-hidden="true" />
          <span>{stageText || '正在生成建议…'}</span>
        </div>
      )}

      {error && (
        <div className="passage-diff-error" role="alert">
          {error}
        </div>
      )}

      {selectionStale && (
        <div className="passage-diff-stale" role="alert">
          正文在请求期间已变动，原选区偏移已失效。请重新选择段落或放弃本次建议，以免覆盖你的手动修改。
        </div>
      )}

      {proposedText && (
        <div className="passage-diff-grid">
          <div className="passage-diff-col is-original">
            <span className="passage-diff-col-label">{originalLabel}</span>
            <div
              className="passage-diff-text"
              tabIndex={0}
              role="region"
              aria-label={`${originalLabel}内容`}
            >
              {snapshot.action === 'continue'
                ? (snapshot.fullText.slice(Math.max(0, snapshot.end - 160), snapshot.end) || '（章首光标）')
                : diffSegments.map((seg, idx) => (
                  seg.type === 'added'
                    ? null
                    : seg.type === 'removed'
                      ? <del key={idx}>{seg.text}</del>
                      : <span key={idx}>{seg.text}</span>
                ))}
            </div>
          </div>
          <div className="passage-diff-col is-proposed">
            <span className="passage-diff-col-label">{proposedLabel}</span>
            <div
              className="passage-diff-text"
              tabIndex={0}
              role="region"
              aria-label={`${proposedLabel}内容`}
            >
              {snapshot.action === 'continue'
                ? <ins>{proposedText}</ins>
                : diffSegments.map((seg, idx) => (
                  seg.type === 'removed'
                    ? null
                    : seg.type === 'added'
                      ? <ins key={idx}>{seg.text}</ins>
                      : <span key={idx}>{seg.text}</span>
                ))}
            </div>
          </div>
        </div>
      )}

      <div className="passage-diff-actions">
        <button
          type="button"
          className="passage-btn-accept"
          onClick={onAccept}
          disabled={streaming || !proposedText || selectionStale}
        >
          采用
        </button>
        <button
          type="button"
          className="passage-btn-secondary"
          onClick={onRetry}
          disabled={streaming || selectionStale}
        >
          重试
        </button>
        <button
          type="button"
          className="passage-btn-secondary"
          onClick={onClose}
        >
          {streaming ? '取消' : '放弃'}
        </button>
      </div>
    </section>
  );
}

export default function ChapterEditor({
  projectId,
  baseRevisionId = null,
  chapter,
  title,
  goal,
  text,
  textareaRef,
  dirty,
  canSave,
  saving,
  saveMessage,
  autosaveState,
  pendingBackup,
  onRestoreBackup,
  onDiscardBackup,
  generating,
  awaitingGenerationSettlement = false,
  generationFinished = false,
  generationStages,
  generationError,
  contentLanguage,
  onCancelGeneration,
  passageOpen = false,
  onPassageOpenChange,
  onRevisePassageStream,
  targetWords,
  focusMode = false,
  onToggleFocusMode,
  onContinue,
  canContinue = true,
  canEdit = true,
  onChange,
  onSave,
  onGenerate,
  onOpenManuscriptSearch,
  exportSlot,
}: ChapterEditorProps): JSX.Element {
  const [selection, setSelection] = useState<TextSelectionSpan | null>(null);
  const [cursorOffset, setCursorOffset] = useState<number>(0);
  const [customInstruction, setCustomInstruction] = useState<string>('');
  const [passageSnapshot, setPassageSnapshot] = useState<PassageSelectionSnapshot | null>(null);
  const [passageStreaming, setPassageStreaming] = useState<boolean>(false);
  const [passageStageText, setPassageStageText] = useState<string>('');
  const [passageProposedText, setPassageProposedText] = useState<string>('');
  const [passageError, setPassageError] = useState<string | null>(null);
  const [passageMeta, setPassageMeta] = useState<{ tokens?: number; usd?: number; model?: string } | null>(null);
  const [passageUndoSnapshot, setPassageUndoSnapshot] = useState<PassageUndoSnapshot | null>(null);
  const passageAbortRef = useRef<AbortController | null>(null);
  const suppressNextSelectRef = useRef<boolean>(false);
  const passagePopoverRef = useRef<HTMLElement | null>(null);
  const prevHasPassageSnapshotRef = useRef<boolean>(false);

  const passageEnabled = canEdit && Boolean(projectId || onRevisePassageStream);
  const effectivePassageOpen = Boolean(passageOpen || passageSnapshot != null);
  const selectionStale = isSelectionStale(text, passageSnapshot);
  const selectionTooLong = Boolean(selection && selection.text.length > PASSAGE_MAX_SELECTED_CHARS);
  const activeUndoSnapshot = isPassageUndoValid(text, passageUndoSnapshot) ? passageUndoSnapshot : null;
  const showSelectionToolbar = passageEnabled && hasActionableSelection(selection) && passageSnapshot == null;

  const diffSegments = useMemo(
    () => (
      passageSnapshot && passageSnapshot.action !== 'continue' && passageProposedText
        ? computeInlineDiff(passageSnapshot.selectedText, passageProposedText)
        : []
    ),
    [passageProposedText, passageSnapshot],
  );

  const restoreTextareaFocus = useCallback((range?: { start: number; end: number } | null): void => {
    scheduleTextareaFocusRestore(textareaRef, suppressNextSelectRef, range);
  }, [textareaRef]);

  const resetPassagePopoverState = useCallback((): void => {
    passageAbortRef.current?.abort();
    passageAbortRef.current = null;
    setPassageStreaming(false);
    setPassageSnapshot(null);
    setPassageStageText('');
    setPassageProposedText('');
    setPassageError(null);
    setPassageMeta(null);
    onPassageOpenChange?.(false);
  }, [onPassageOpenChange]);

  const closePassagePopover = useCallback((): void => {
    const el = textareaRef.current;
    const range = selectionStale
      ? (el ? { start: el.selectionStart, end: el.selectionEnd } : null)
      : passageSnapshot
        ? { start: passageSnapshot.start, end: passageSnapshot.end }
        : selection
          ? { start: selection.start, end: selection.end }
          : el
            ? { start: el.selectionStart, end: el.selectionEnd }
            : null;
    resetPassagePopoverState();
    restoreTextareaFocus(range);
  }, [passageSnapshot, resetPassagePopoverState, restoreTextareaFocus, selection, selectionStale, textareaRef]);

  const dismissSelectionToolbar = useCallback((): void => {
    const el = textareaRef.current;
    const range = selection
      ? { start: selection.start, end: selection.end }
      : el
        ? { start: el.selectionStart, end: el.selectionEnd }
        : null;
    setSelection(null);
    restoreTextareaFocus(range);
  }, [restoreTextareaFocus, selection, textareaRef]);

  const dismissUndoBanner = useCallback((): void => {
    setPassageUndoSnapshot(null);
    restoreTextareaFocus();
  }, [restoreTextareaFocus]);

  useEffect(() => {
    const hasSnapshot = passageSnapshot != null;
    if (hasSnapshot && !prevHasPassageSnapshotRef.current) {
      passagePopoverRef.current?.focus();
    }
    prevHasPassageSnapshotRef.current = hasSnapshot;
  }, [passageSnapshot]);

  useEffect(() => {
    passageAbortRef.current?.abort();
    passageAbortRef.current = null;
    setSelection(null);
    setCursorOffset(0);
    setCustomInstruction('');
    setPassageStreaming(false);
    setPassageSnapshot(null);
    setPassageStageText('');
    setPassageProposedText('');
    setPassageError(null);
    setPassageMeta(null);
    setPassageUndoSnapshot(null);
    onPassageOpenChange?.(false);
  }, [chapter, projectId, onPassageOpenChange]);

  useEffect(() => {
    if (passageUndoSnapshot && text !== passageUndoSnapshot.acceptedText) {
      setPassageUndoSnapshot(null);
    }
  }, [passageUndoSnapshot, text]);

  useEffect(() => () => {
    passageAbortRef.current?.abort();
    passageAbortRef.current = null;
  }, []);

  const syncSelection = useCallback((): void => {
    const el = textareaRef.current;
    if (!el) return;
    const span = readTextareaSelection(el);
    setCursorOffset(span.end);
    if (hasActionableSelection(span)) {
      setSelection(span);
    } else {
      setSelection(null);
    }
  }, [textareaRef]);

  const handleTextareaSelect = useCallback((): void => {
    if (suppressNextSelectRef.current) {
      suppressNextSelectRef.current = false;
      return;
    }
    syncSelection();
  }, [syncSelection]);

  const handleInteractiveSelectionSync = useCallback((): void => {
    suppressNextSelectRef.current = false;
    syncSelection();
  }, [syncSelection]);

  const runPassageRequest = useCallback(async (snapshot: PassageSelectionSnapshot): Promise<void> => {
    const streamFn = onRevisePassageStream ?? api.revisePassageStream;
    const effectiveProjectId = projectId ?? '';
    if (!effectiveProjectId && !onRevisePassageStream) return;

    passageAbortRef.current?.abort();
    const controller = new AbortController();
    passageAbortRef.current = controller;

    setPassageUndoSnapshot(null);
    setPassageSnapshot(snapshot);
    setPassageStreaming(true);
    setPassageStageText('正在准备段落上下文…');
    setPassageProposedText('');
    setPassageError(null);
    setPassageMeta(null);
    onPassageOpenChange?.(true);

    const { selectedText, prefixContext, suffixContext } = extractSelectionContext(
      snapshot.fullText,
      snapshot.start,
      snapshot.end,
    );

    let receivedText = '';
    let receivedError = false;

    try {
      await streamFn(
        effectiveProjectId,
        chapter,
        {
          action: snapshot.action,
          selected_text: snapshot.action === 'continue' ? '' : selectedText,
          prefix_context: snapshot.action === 'continue'
            ? extractSelectionContext(snapshot.fullText, snapshot.end, snapshot.end).prefixContext
            : prefixContext,
          suffix_context: suffixContext,
          instruction: snapshot.instruction.trim() || null,
          base_revision_id: baseRevisionId,
        },
        {
          onStage: (ev) => {
            if (controller.signal.aborted) return;
            if (ev.stage === 'prepare') setPassageStageText('已读取写作风格与章节目标…');
            else if (ev.stage === 'generate' && ev.status === 'running') {
              setPassageStageText(`正在${PASSAGE_ACTION_LABELS[snapshot.action]}段落…`);
            } else if (ev.stage === 'generate' && ev.status === 'ok') {
              setPassageStageText('建议已生成，请对比确认');
            }
          },
          onResult: (ev) => {
            if (controller.signal.aborted) return;
            receivedText = ev.proposed_text;
            setPassageProposedText(ev.proposed_text);
            setPassageMeta({ tokens: ev.tokens, usd: ev.usd, model: ev.model });
          },
          onDone: (ev) => {
            if (controller.signal.aborted) return;
            if (ev.proposed_text) {
              receivedText = ev.proposed_text;
              setPassageProposedText(ev.proposed_text);
            }
            setPassageMeta({ tokens: ev.tokens, usd: ev.usd, model: ev.model });
            setPassageStageText('建议已就绪');
          },
          onError: (ev) => {
            if (controller.signal.aborted) return;
            receivedError = true;
            setPassageError(
              userFacingError(
                new Error(ev.message || '段落改写失败'),
                ev.type === 'circuit_broken' ? '本章预算已达上限，无法继续改写。' : '段落改写失败，请重试。',
              ),
            );
          },
        },
        controller.signal,
      );
      if (!controller.signal.aborted && !receivedError && !receivedText) {
        setPassageError('模型未返回有效文本，请重试。');
      }
    } catch (err) {
      if (err instanceof DOMException && err.name === 'AbortError') {
        return;
      }
      if (!controller.signal.aborted) {
        setPassageError(userFacingError(err, '段落改写请求失败，请稍后重试。'));
      }
    } finally {
      if (passageAbortRef.current === controller) {
        passageAbortRef.current = null;
        setPassageStreaming(false);
      }
    }
  }, [baseRevisionId, chapter, onPassageOpenChange, onRevisePassageStream, projectId]);

  const startPassageAction = useCallback((action: PassageAction, explicitInstruction?: string): void => {
    if (!passageEnabled || passageStreaming) return;
    const el = textareaRef.current;
    const liveSpan = el ? readTextareaSelection(el) : selection;
    const activeSpan = hasActionableSelection(liveSpan) ? liveSpan : selection;

    if (action !== 'continue') {
      if (!hasActionableSelection(activeSpan) || !activeSpan) return;
      if (activeSpan.text.length > PASSAGE_MAX_SELECTED_CHARS) return;
      const snapshot: PassageSelectionSnapshot = {
        start: activeSpan.start,
        end: activeSpan.end,
        selectedText: activeSpan.text,
        fullText: text,
        action,
        instruction: (explicitInstruction ?? customInstruction).trim(),
      };
      void runPassageRequest(snapshot);
      return;
    }

    const insertPos = hasActionableSelection(activeSpan) && activeSpan
      ? activeSpan.end
      : Math.max(0, Math.min(el ? el.selectionEnd : cursorOffset, text.length));
    const snapshot: PassageSelectionSnapshot = {
      start: insertPos,
      end: insertPos,
      selectedText: '',
      fullText: text,
      action: 'continue',
      instruction: (explicitInstruction ?? customInstruction).trim(),
    };
    void runPassageRequest(snapshot);
  }, [cursorOffset, customInstruction, passageEnabled, passageStreaming, runPassageRequest, selection, text, textareaRef]);

  const acceptPassage = useCallback((): void => {
    if (!passageSnapshot || !passageProposedText || passageStreaming || selectionStale) return;
    const { nextText, nextCursorStart, nextCursorEnd } = splicePassageReplacement(
      text,
      passageSnapshot.start,
      passageSnapshot.end,
      passageProposedText,
      passageSnapshot.action,
    );
    const undoSnapshot = createPassageUndoSnapshot(text, nextText, passageSnapshot);
    setPassageUndoSnapshot(undoSnapshot);
    onChange(nextText);
    setSelection(null);
    setCustomInstruction('');
    resetPassagePopoverState();
    restoreTextareaFocus({ start: nextCursorStart, end: nextCursorEnd });
  }, [onChange, passageProposedText, passageSnapshot, passageStreaming, resetPassagePopoverState, restoreTextareaFocus, selectionStale, text]);

  const undoPassage = useCallback((): void => {
    if (!isPassageUndoValid(text, passageUndoSnapshot)) return;
    const { previousText, previousSelectionStart, previousSelectionEnd } = passageUndoSnapshot;
    setPassageUndoSnapshot(null);
    setSelection(null);
    onChange(previousText);
    restoreTextareaFocus({ start: previousSelectionStart, end: previousSelectionEnd });
  }, [onChange, passageUndoSnapshot, restoreTextareaFocus, text]);

  const retryPassage = useCallback((): void => {
    if (!passageSnapshot || passageStreaming || selectionStale) return;
    void runPassageRequest(passageSnapshot);
  }, [passageSnapshot, passageStreaming, runPassageRequest, selectionStale]);
  const count = useMemo(
    () => countContentUnits(text, contentLanguage),
    [text, contentLanguage],
  );
  const numberLocale = contentLanguage?.startsWith('en') ? 'en-US' : 'zh-CN';
  const countLabel = count.unit === 'words' ? '词数' : '字数';
  const uniqueStages = useMemo(() => {
    const byStage = new Map<string, SSEStageEvent>();
    generationStages.forEach((stage) => byStage.set(stage.stage, stage));
    return Array.from(byStage.values());
  }, [generationStages]);
  const progress = stageProgress(generationStages, generating, generationFinished);
  const activeStage = uniqueStages.length > 0
    ? uniqueStages[uniqueStages.length - 1]
    : null;
  const activeStageLabel = awaitingGenerationSettlement
    ? '已停止等待页面进度，正在核对后台结果'
    : activeStage
      ? stageLabel(activeStage.stage)
      : '准备生成';
  const eta = stageEta(generationStages);
  const stageRows = uniqueStages.length > 0
    ? uniqueStages
    : [{ event: 'stage', stage: 'recall', status: 'pending', detail: {} } satisfies SSEStageEvent];
  const chapterLabel = `第 ${chapter} 章`;
  const effectiveAutosaveState: AutosaveState = autosaveState
    ?? (saving ? 'saving' : dirty ? 'dirty' : canSave ? 'saved' : 'idle');

  const draftBadge = (() => {
    switch (effectiveAutosaveState) {
      case 'saving':
        return { label: '保存中…', className: 'writing-draft-state is-saving' };
      case 'conflict':
        return { label: '版本冲突', className: 'writing-draft-state is-conflict' };
      case 'offline_backup':
        return { label: '离线备份', className: 'writing-draft-state is-offline' };
      case 'dirty':
        return { label: '待自动保存', className: 'writing-draft-state is-dirty' };
      case 'saved':
        return { label: '已保存', className: 'writing-draft-state' };
      default:
        return { label: '空白稿纸', className: 'writing-draft-state' };
    }
  })();

  const toplineStatus = (() => {
    switch (effectiveAutosaveState) {
      case 'saving':
        return '正在自动保存到服务端…';
      case 'conflict':
        return '存在版本冲突 · 自动保存已暂停';
      case 'offline_backup':
        return '已保留本地离线备份';
      case 'dirty':
        return '已写入本地备份 · 停顿 2 秒后自动保存';
      case 'saved':
        return '已保存到服务端';
      default:
        return '空白稿纸 · 可直接开始写作';
    }
  })();

  const saveButtonLabel = saving
    ? '保存中…'
    : effectiveAutosaveState === 'conflict'
      ? '重新保存'
      : dirty
        ? '立即保存'
        : canSave
          ? '已保存'
          : '待输入';

  const readOnlyNote = awaitingGenerationSettlement
    ? '后台对账中，稿纸暂时只读'
    : generating
      ? '候选生成中，稿纸暂时只读'
      : '候选切换中，稿纸暂时只读';

  const backupCount = useMemo(
    () => (pendingBackup ? countContentUnits(pendingBackup.text, contentLanguage) : null),
    [pendingBackup, contentLanguage],
  );
  const resolvedTargetWords = typeof targetWords === 'number' && Number.isFinite(targetWords) && targetWords > 0
    ? Math.round(targetWords)
    : null;
  const wordGoalPercent = resolvedTargetWords != null
    ? Math.round(clampPercent((count.value / resolvedTargetWords) * 100))
    : null;
  const wordGoalReached = resolvedTargetWords != null && count.value >= resolvedTargetWords;
  const countUnitSuffix = count.unit === 'words' ? '词' : '字';

  return (
    <section className="manuscript-desk">
      <header className="manuscript-head">
        <div className="manuscript-number" aria-hidden="true">{String(chapter).padStart(2, '0')}</div>
        <div className="manuscript-title">
          <div className="writing-redesign-kicker">
            <span>第 {String(chapter).padStart(2, '0')} 章 · 正文编辑中</span>
            <span className={draftBadge.className}>
              {draftBadge.label}
            </span>
          </div>
          <h1>{title || `第 ${chapter} 章`}</h1>
          {goal && <p>{goal}</p>}
        </div>
        <div className="manuscript-actions">
          {onOpenManuscriptSearch && (
            <button
              type="button"
              className="desk-button secondary"
              onClick={onOpenManuscriptSearch}
              title="跨章节查找与批量替换（⌘/Ctrl + Shift + F）"
            >
              全文查找替换
            </button>
          )}
          {exportSlot}
          {onContinue && (
            <button
              type="button"
              className="desk-button continue"
              onClick={onContinue}
              disabled={!canContinue}
              title={!canContinue ? '请先保存当前正文，再继续下一章' : undefined}
            >
              继续写下一章 <span aria-hidden="true">→</span>
            </button>
          )}
          <button
            type="button"
            className="desk-button secondary"
            onClick={onSave}
            disabled={saving || !dirty || !canSave}
          >
            {saveButtonLabel}
          </button>
          <button
            type="button"
            className="desk-button primary"
            onClick={onGenerate}
            disabled={generating || awaitingGenerationSettlement || dirty || effectivePassageOpen}
            title={
              dirty
                ? '请先保存当前修改再生成候选'
                : effectivePassageOpen
                  ? '请先完成或关闭当前段落改写预览'
                  : undefined
            }
          >
            {awaitingGenerationSettlement
              ? '正在确认后台结果'
              : generating
                ? <><span className="nf-spin" /> 正在锻稿</>
                : '✦ 生成候选'}
          </button>
        </div>
      </header>

      <div className="manuscript-meta writing-redesign-meta">
        <div className="writing-stat">
          <span>目标{countLabel}</span>
          <strong>{resolvedTargetWords == null ? '—' : resolvedTargetWords.toLocaleString(numberLocale)}</strong>
        </div>
        <div className="writing-stat">
          <span>已写{countLabel}</span>
          <strong>{count.value.toLocaleString(numberLocale)}</strong>
        </div>
        {resolvedTargetWords != null && wordGoalPercent != null && (
          <div className={`writing-word-goal${wordGoalReached ? ' is-reached' : ''}`}>
            <div className="writing-word-goal-head">
              <span>目标进度</span>
              <strong>{wordGoalPercent}%</strong>
            </div>
            <ProgressMeter
              kind="progressbar"
              className="writing-word-goal-meter"
              fillAs="span"
              value={Math.min(count.value, resolvedTargetWords)}
              min={0}
              max={resolvedTargetWords}
              ariaLabel={`本章${countLabel}进度`}
              valueText={`${count.value.toLocaleString(numberLocale)} / ${resolvedTargetWords.toLocaleString(numberLocale)} ${countUnitSuffix}（${wordGoalPercent}%）`}
            />
          </div>
        )}
        <span className="writing-save-message" role="status" aria-live="polite">{saveMessage}</span>
        <div className="writing-meta-right">
          {onToggleFocusMode && (
            <button
              type="button"
              className={`writing-focus-toggle${focusMode ? ' is-active' : ''}`}
              aria-pressed={focusMode}
              onClick={onToggleFocusMode}
              title={focusMode ? '退出专注模式（⌘/Ctrl + Shift + \\）' : '进入专注模式（⌘/Ctrl + Shift + \\）'}
            >
              {focusMode ? '退出专注' : '专注模式'}
            </button>
          )}
          <span className="writing-shortcut">⌘/Ctrl + S 保存 · ⌘/Ctrl + Shift + \ 专注</span>
        </div>
      </div>

      <div className="writing-context-strip" aria-label="本章写作上下文">
        <span className="writing-context-label">上下文</span>
        <span>截至第 {Math.max(0, chapter - 1)} 章</span>
        <span>{contentLanguageLabel(contentLanguage)}</span>
        <span>{goal ? '章节目标已锁定' : '章节目标待补充'}</span>
      </div>

      {(generating || awaitingGenerationSettlement || generationStages.length > 0) && (
        <section className="writing-generation-rail" aria-live="polite" aria-label="章节生成进度">
          <div className="writing-generation-head">
            <div className="writing-generation-title">
              <span className="writing-generation-mark" aria-hidden="true">助手</span>
              <div>
                <strong>{awaitingGenerationSettlement ? '正在确认后台结果' : generating ? '创作助手生成中…' : '生成进度'}</strong>
                <span>{activeStageLabel}</span>
              </div>
            </div>
            <div className="writing-generation-actions">
              {eta && generating && !awaitingGenerationSettlement && <span className="writing-generation-eta">{eta}</span>}
              <strong>{Math.round(progress)}%</strong>
              {generating && onCancelGeneration && (
                <button type="button" className="writing-generation-stop" onClick={onCancelGeneration}>
                  停止等待
                </button>
              )}
            </div>
          </div>
          <ProgressMeter
            kind="progressbar"
            className="writing-generation-progress"
            fillAs="span"
            value={Math.round(progress)}
            min={0}
            max={100}
            ariaLabel="章节生成进度"
            valueText={`${Math.round(progress)}%，${activeStageLabel}`}
          />
          <ol className="writing-generation-stages">
            {stageRows.map((stage, index) => {
              const normalizedStatus = stage.status.trim().toLowerCase();
              const active = generating
                && index === stageRows.length - 1
                && !['blocked', 'error', 'failed', 'circuit_broken', 'ok', 'completed', 'complete', 'done', 'success'].includes(normalizedStatus);
              const state = stageStatusClass(stage.status, active);
              return (
                <li className={`writing-generation-stage ${state}`} key={`${stage.stage}-${index}`}>
                  <span className="writing-generation-stage-dot" aria-hidden="true" />
                  <span>{stageLabel(stage.stage)}</span>
                </li>
              );
            })}
          </ol>
        </section>
      )}

      {generationError && <div className="desk-alert" role="alert">{generationError}</div>}

      {pendingBackup && onRestoreBackup && onDiscardBackup && (
        <section className="writing-recovery-banner" role="region" aria-label="本地草稿恢复">
          <div className="writing-recovery-copy">
            <strong>检测到未同步的本地草稿备份</strong>
            <span>
              包含 {backupCount ? `${backupCount.value.toLocaleString(numberLocale)} ${backupCount.unit === 'words' ? '词' : '字'}` : '本地内容'}
              ，恢复后将自动同步到服务端。
            </span>
          </div>
          <div className="writing-recovery-actions">
            <button type="button" className="restore" onClick={onRestoreBackup}>
              恢复本地草稿
            </button>
            <button type="button" onClick={onDiscardBackup}>
              忽略备份
            </button>
          </div>
        </section>
      )}

      <div
        className="manuscript-paper"
        onKeyDown={(event) => {
          if (event.key !== 'Escape') return;
          const target = resolveManuscriptEscapeTarget({
            hasPopover: passageSnapshot != null,
            hasSelection: selection != null,
            hasUndo: activeUndoSnapshot != null,
          });
          if (target == null) return;
          event.preventDefault();
          if (target === 'popover') closePassagePopover();
          else if (target === 'toolbar') dismissSelectionToolbar();
          else dismissUndoBanner();
        }}
      >
        <div className="paper-margin" aria-hidden="true">草稿 · 设定待确认</div>
        <div className="writing-paper-topline">
          <span>{chapterLabel} · 正文</span>
          <div className="writing-paper-topline-right">
            {passageEnabled && (
              <button
                type="button"
                className="passage-continue-trigger"
                onMouseDown={(event) => event.preventDefault()}
                onClick={() => startPassageAction('continue')}
                disabled={passageStreaming || passageSnapshot != null}
                title="在当前光标位置续写 2-3 句（⌘/Ctrl + Shift + Enter）"
              >
                ✦ 光标续写
              </button>
            )}
            <span>{toplineStatus}</span>
          </div>
        </div>

        <textarea
          ref={textareaRef}
          value={text}
          readOnly={!canEdit}
          onChange={(event) => {
            const nextValue = event.target.value;
            if (passageUndoSnapshot && nextValue !== passageUndoSnapshot.acceptedText) {
              setPassageUndoSnapshot(null);
            }
            onChange(nextValue);
          }}
          onSelect={handleTextareaSelect}
          onMouseUp={handleInteractiveSelectionSync}
          onKeyUp={(event) => {
            if (event.key === 'Escape') return;
            handleInteractiveSelectionSync();
          }}
          onKeyDown={(event) => {
            if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 's') {
              event.preventDefault();
              onSave();
              return;
            }
            if ((event.metaKey || event.ctrlKey) && event.shiftKey && event.key.toLowerCase() === 'f' && onOpenManuscriptSearch) {
              event.preventDefault();
              onOpenManuscriptSearch();
              return;
            }
            if (isUndoKeyShortcut(event) && activeUndoSnapshot != null) {
              event.preventDefault();
              undoPassage();
              return;
            }
            if ((event.metaKey || event.ctrlKey) && event.shiftKey && event.key === 'Enter' && passageEnabled && passageSnapshot == null) {
              event.preventDefault();
              startPassageAction('continue');
            }
          }}
          aria-label={`第 ${chapter} 章正文`}
          aria-describedby={!canEdit ? 'writing-edit-lock-note' : undefined}
          spellCheck
          placeholder={canEdit
            ? '在这里直接开始写作，停顿 2 秒后自动保存，也可选中段落改写或使用「生成候选」辅助起稿。'
            : readOnlyNote}
        />

        <div className="passage-overlay-anchor">
          <div className="passage-overlay-stack">
            {showSelectionToolbar && selection && (
              <div
                className="passage-floating-toolbar"
                role="toolbar"
                aria-label="段落改写工具栏"
              >
                <div className="passage-toolbar-actions">
                  <span className="passage-selection-badge">已选 {selection.text.length} 字</span>
                  <button
                    type="button"
                    className="passage-action-btn is-primary"
                    onMouseDown={(event) => event.preventDefault()}
                    onClick={() => startPassageAction('rewrite')}
                    disabled={selectionTooLong}
                  >
                    改写
                  </button>
                  <button
                    type="button"
                    className="passage-action-btn"
                    onMouseDown={(event) => event.preventDefault()}
                    onClick={() => startPassageAction('expand')}
                    disabled={selectionTooLong}
                  >
                    扩写
                  </button>
                  <button
                    type="button"
                    className="passage-action-btn"
                    onMouseDown={(event) => event.preventDefault()}
                    onClick={() => startPassageAction('shorten')}
                    disabled={selectionTooLong}
                  >
                    精简
                  </button>
                  <button
                    type="button"
                    className="passage-action-btn"
                    onMouseDown={(event) => event.preventDefault()}
                    onClick={() => startPassageAction('continue')}
                  >
                    续写
                  </button>
                  <button
                    type="button"
                    className="passage-toolbar-dismiss"
                    onMouseDown={(event) => event.preventDefault()}
                    onClick={dismissSelectionToolbar}
                    aria-label="收起选区工具栏"
                  >
                    ×
                  </button>
                </div>
                <form
                  className="passage-instruction-form"
                  onSubmit={(event) => {
                    event.preventDefault();
                    if (!selectionTooLong) {
                      startPassageAction('rewrite', customInstruction);
                    }
                  }}
                >
                  <input
                    type="text"
                    className="passage-instruction-input"
                    value={customInstruction}
                    maxLength={PASSAGE_MAX_INSTRUCTION_CHARS}
                    onChange={(event) => setCustomInstruction(event.target.value)}
                    placeholder="自定义指令（如：加强动作细节、改得更克制…）"
                    aria-label="自定义改写指令"
                  />
                  <button
                    type="submit"
                    className="passage-instruction-submit"
                    disabled={selectionTooLong}
                  >
                    执行
                  </button>
                </form>
                {selectionTooLong && (
                  <p className="passage-toolbar-warning" role="alert">
                    选中内容超过 {PASSAGE_MAX_SELECTED_CHARS.toLocaleString(numberLocale)} 字上限，请缩小选区后再试。
                  </p>
                )}
              </div>
            )}

            {passageSnapshot && (
              <PassageDiffPopover
                popoverRef={passagePopoverRef}
                snapshot={passageSnapshot}
                streaming={passageStreaming}
                stageText={passageStageText}
                proposedText={passageProposedText}
                error={passageError}
                selectionStale={selectionStale}
                meta={passageMeta}
                numberLocale={numberLocale}
                diffSegments={diffSegments}
                onAccept={acceptPassage}
                onRetry={retryPassage}
                onClose={closePassagePopover}
              />
            )}

            {activeUndoSnapshot && !passageSnapshot && (
              <section
                className="passage-undo-banner"
                role="region"
                aria-label="撤销段落改写"
                aria-live="polite"
              >
                <div className="passage-undo-copy">
                  <span className="passage-diff-badge">
                    {PASSAGE_ACTION_LABELS[activeUndoSnapshot.action]}
                  </span>
                  <span>已采用{PASSAGE_ACTION_LABELS[activeUndoSnapshot.action]}建议</span>
                  <span className="passage-undo-hint">⌘/Ctrl + Z 可撤销</span>
                </div>
                <div className="passage-undo-actions">
                  <button
                    type="button"
                    className="passage-undo-btn"
                    onMouseDown={(event) => event.preventDefault()}
                    onClick={undoPassage}
                  >
                    撤销改写
                  </button>
                  <button
                    type="button"
                    className="passage-toolbar-dismiss"
                    onMouseDown={(event) => event.preventDefault()}
                    onClick={dismissUndoBanner}
                    aria-label="关闭撤销提示"
                  >
                    ×
                  </button>
                </div>
              </section>
            )}
          </div>
        </div>

        <div className="writing-paper-footer">
          <span id="writing-edit-lock-note">{!canEdit ? readOnlyNote : saveMessage}</span>
          <span>{count.value.toLocaleString(numberLocale)} {count.unit === 'words' ? '词' : '字'}</span>
        </div>
      </div>
    </section>
  );
}
