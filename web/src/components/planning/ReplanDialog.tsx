import { useEffect, useRef, useState } from 'react';
import type { JSX } from 'react';
import { api } from '../../api/client';
import type { ChapterReplanResponse, GeneratedPlanWindow } from '../../api/types';
import { userFacingError } from '../../utils/uiText';
import AccessibleModal, {
  AccessibleModalDescription,
  AccessibleModalTitle,
} from '../ui/AccessibleModal';
import PlanCandidateCard from './PlanCandidateCard';

interface ReplanDialogProps {
  projectId: string;
  chapter: number;
  open: boolean;
  onClose: () => void;
  onApplied: () => void;
}

function errorMessage(error: unknown): string {
  return userFacingError(error, '重规划失败，请稍后重试。');
}

function defaultSelectedOptionId(window: GeneratedPlanWindow): string | null {
  const recommendedId = window.recommended_option_id ?? null;
  if (recommendedId && window.candidates.some((candidate) => candidate.id === recommendedId)) {
    return recommendedId;
  }
  return window.candidates[0]?.id ?? recommendedId;
}

export default function ReplanDialog({
  projectId,
  chapter,
  open,
  onClose,
  onApplied,
}: ReplanDialogProps): JSX.Element {
  const [mode, setMode] = useState<'patch' | 'replan'>('patch');
  const [horizon, setHorizon] = useState(5);
  const [reason, setReason] = useState('接受本章实际落点，但保持全书与本卷目标不变。');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<ChapterReplanResponse | null>(null);
  const [selectedOptionId, setSelectedOptionId] = useState<string | null>(null);
  const patchModeRef = useRef<HTMLButtonElement | null>(null);

  useEffect(() => {
    if (open) {
      setError(null);
      setResult(null);
      setSelectedOptionId(null);
    }
  }, [open]);

  const clearPreview = (): void => {
    setResult(null);
    setSelectedOptionId(null);
    setError(null);
  };

  const handleModeChange = (nextMode: 'patch' | 'replan'): void => {
    if (nextMode === mode) return;
    setMode(nextMode);
    clearPreview();
  };

  const handleHorizonChange = (nextHorizon: number): void => {
    if (nextHorizon === horizon) return;
    setHorizon(nextHorizon);
    clearPreview();
  };

  const handleReasonChange = (nextReason: string): void => {
    setReason(nextReason);
    clearPreview();
  };

  const generate = async (): Promise<void> => {
    setBusy(true);
    setError(null);
    try {
      const next = await api.replanChapter(projectId, chapter, {
        mode,
        horizon,
        preserve_locked: true,
        reason: reason.trim() || null,
        // Two-phase flow: preview a durable decision first, apply only after
        // the author explicitly selects and approves a candidate route below.
        apply: false,
      });
      setResult(next);
      setSelectedOptionId(next.window ? defaultSelectedOptionId(next.window) : null);
      if (!next.window) onApplied();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  const approve = async (): Promise<void> => {
    const decisionId = result?.window?.decision_id ?? result?.decision_id;
    if (!decisionId) return;
    const optionId =
      selectedOptionId ??
      result?.window?.recommended_option_id ??
      result?.window?.candidates[0]?.id ??
      null;
    setBusy(true);
    setError(null);
    try {
      await api.approvePlanningWindow(projectId, decisionId, optionId);
      onApplied();
      onClose();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  const previewWindow = result?.window ?? null;
  const candidates = previewWindow?.candidates ?? [];
  const selectedIndex = candidates.findIndex(
    (candidate) => candidate.id != null && candidate.id === selectedOptionId,
  );
  const resolvedSelectedIndex = selectedIndex >= 0 ? selectedIndex : (candidates.length > 0 ? 0 : -1);
  const selectedCandidate = resolvedSelectedIndex >= 0 ? candidates[resolvedSelectedIndex] : null;
  const selectedRouteLabel = selectedCandidate
    ? `路线 ${resolvedSelectedIndex + 1}${selectedCandidate.title ? ` · ${selectedCandidate.title}` : ''}`
    : '推荐路线';
  const approveButtonLabel = selectedCandidate
    ? `批准路线 ${resolvedSelectedIndex + 1}${selectedCandidate.title ? ` · ${selectedCandidate.title}` : ''}`
    : '批准推荐路线';

  return (
    <AccessibleModal
      open={open}
      onClose={onClose}
      dismissible={!busy}
      closeOnBackdropClick={!busy}
      overlayClassName="replan-backdrop"
      contentClassName={previewWindow ? 'replan-dialog has-preview' : 'replan-dialog'}
      initialFocusRef={patchModeRef}
    >
      <button type="button" className="replan-close" onClick={onClose} aria-label="关闭重规划对话框" disabled={busy}>×</button>
      <span className="replan-kicker">计划修订 · 只追加不覆盖</span>
      <AccessibleModalTitle asChild>
        <h2>接受第 {chapter} 章，重排未来</h2>
      </AccessibleModalTitle>
      <AccessibleModalDescription asChild>
        <p>已写正文与已确认设定不会改变；旧计划会作为历史版本保留，新路线从下一章开始。</p>
      </AccessibleModalDescription>

      <div className="replan-mode-row">
        <button
          ref={patchModeRef}
          type="button"
          className={mode === 'patch' ? 'active' : ''}
          aria-pressed={mode === 'patch'}
          onClick={() => handleModeChange('patch')}
          disabled={busy}
        >
          <b>局部补丁</b><span>尽量保留原路线</span>
        </button>
        <button
          type="button"
          className={mode === 'replan' ? 'active' : ''}
          aria-pressed={mode === 'replan'}
          onClick={() => handleModeChange('replan')}
          disabled={busy}
        >
          <b>完整重排</b><span>重做未来窗口</span>
        </button>
      </div>

      <label className="replan-field">
        <span>重排范围</span>
        <select
          value={horizon}
          onChange={(event) => handleHorizonChange(Number(event.target.value))}
          disabled={busy}
        >
          {[3, 5, 8, 10].map((value) => <option key={value} value={value}>未来 {value} 章</option>)}
        </select>
      </label>
      <label className="replan-field">
        <span>作者理由</span>
        <textarea
          rows={3}
          value={reason}
          onChange={(event) => handleReasonChange(event.target.value)}
          disabled={busy}
        />
      </label>

      {previewWindow && (
        <div className="replan-preview-section">
          <div className="replan-preview" role="status" aria-live="polite">
            <b>已生成 {candidates.length} 条未来路线</b>
            <p>
              当前已选「{selectedRouteLabel}」，批准后将更新第 {previewWindow.start_chapter} 章起的{' '}
              {previewWindow.horizon} 章未执行计划。
            </p>
          </div>
          {candidates.length > 0 && (
            <div
              className="plan-window-candidates replan-candidates"
              role="group"
              aria-label="候选修订路线"
            >
              {candidates.map((candidate, index) => {
                const optionId = candidate.id ?? null;
                const recommended =
                  optionId != null && optionId === previewWindow.recommended_option_id;
                const isSelected =
                  optionId != null
                    ? optionId === selectedOptionId
                    : selectedOptionId == null && index === 0;
                return (
                  <PlanCandidateCard
                    key={optionId ?? index}
                    candidate={candidate}
                    index={index}
                    recommended={recommended}
                    selected={isSelected}
                    actionLabel={isSelected ? '已选此路线' : '选择此路线'}
                    actionPressed={isSelected}
                    actionDisabled={busy}
                    onAction={() => setSelectedOptionId(optionId)}
                  />
                );
              })}
            </div>
          )}
        </div>
      )}
      {error && <div className="desk-alert" role="alert">{error}</div>}

      <div className="replan-actions">
        <button type="button" onClick={onClose} disabled={busy}>取消</button>
        {!previewWindow ? (
          <button type="button" className="primary" onClick={() => void generate()} disabled={busy}>
            {busy ? '正在重排…' : '生成修订路线'}
          </button>
        ) : (
          <button type="button" className="primary" onClick={() => void approve()} disabled={busy}>
            {busy ? '批准中…' : approveButtonLabel}
          </button>
        )}
      </div>
    </AccessibleModal>
  );
}
