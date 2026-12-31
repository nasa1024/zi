import { useCallback, useEffect, useState } from 'react';
import type { JSX } from 'react';
import { api } from '../../api/client';
import type { ReviewQueueItem } from '../../api/types';
import { LoadingStatus } from '../../components/ui/StatusBanner';
import WorkspaceErrorState from '../../components/workspace/WorkspaceErrorState';
import { resolveWorkspaceViewState } from '../../components/workspace/workspaceLoadState';
import { useWorkspaceOutlet } from '../../components/workspace/WorkspaceShell';
import { useDocumentTitle } from '../../hooks/useDocumentTitle';
import {
  factTypeLabel,
  riskTierLabel,
  targetStateKeyLabel,
  userFacingError,
} from '../../utils/uiText';

export type SingleDecisionKind = 'approve' | 'reject';

export interface BatchApproveSkippedSummary {
  candidateId: string;
  label: string;
  reason: string;
}

export interface BatchApproveSummary {
  approvedCount: number;
  skipped: BatchApproveSkippedSummary[];
}

export function localizeBatchSkipReason(reason: string | null | undefined): string {
  const raw = reason?.trim() ?? '';
  if (!raw) return '暂时无法确认，请稍后重试。';
  if (raw === 'has_conflict_flags') return '存在设定冲突，已按保护策略跳过';
  if (raw === 'not_found') return '未找到对应候选设定，可能已被处理';
  if (raw.startsWith('status=')) {
    const status = raw.slice('status='.length).trim().toLowerCase();
    if (status === 'approved' || status === 'canon') return '该设定已确认，无需重复处理';
    if (status === 'rejected') return '该候选已被退回，无法确认';
    return '当前状态不可确认，请刷新后重试';
  }
  return userFacingError(new Error(raw), '暂时无法确认，请稍后重试');
}

const PROPOSAL_FIELD_LABELS: Readonly<Record<string, string>> = {
  subject: '对象',
  predicate: '变化',
  object: '内容',
  statement: '事实',
  canon_kind: '设定类别',
  fact_type: '设定类别',
  facet: '所属状态',
  from: '原状态',
  to: '新状态',
  valid_from_chapter: '生效章节',
  name: '名称',
  description: '说明',
  op: '变更方式',
  entity: '设定对象',
  entity_id: '设定对象',
  target_fact_id: '关联的已有设定',
  old: '变更前',
  new: '变更后',
  reason: '变更原因',
  note: '补充说明',
  status: '处理状态',
};

const PROPOSAL_ACTION_LABELS: Readonly<Record<string, string>> = {
  add: '新增设定',
  update: '更新设定',
  retcon: '改写已有设定',
  deprecate: '停用设定',
};

function message(error: unknown, fallback: string): string {
  return userFacingError(error, fallback);
}

function proposalFieldLabel(key: string): string {
  if (/[\u3400-\u9fff]/u.test(key)) return key;
  return PROPOSAL_FIELD_LABELS[key] ?? '补充信息';
}

function proposalValue(value: unknown, key?: string): string {
  if (value == null || value === '') return '未填写';
  if (key === 'op') return PROPOSAL_ACTION_LABELS[String(value)] ?? '设定变更';
  if (key === 'status') {
    const statuses: Record<string, string> = {
      proposed: '等待处理',
      pending_review: '等待审核',
      approved: '已确认',
      rejected: '已退回',
    };
    return statuses[String(value)] ?? '状态待确认';
  }
  if (key === 'canon_kind' || key === 'fact_type') return factTypeLabel(value);
  if (key === 'facet') return targetStateKeyLabel(value);
  if (typeof value === 'string' || typeof value === 'number') return String(value);
  if (typeof value === 'boolean') return value ? '是' : '否';
  if (Array.isArray(value)) return value.map((item) => proposalValue(item, key)).join('、');
  if (typeof value === 'object') {
    return Object.entries(value as Record<string, unknown>)
      .map(([nestedKey, nested]) => `${proposalFieldLabel(nestedKey)}：${proposalValue(nested, nestedKey)}`)
      .join('；');
  }
  return '已记录';
}

function proposalRecordFields(value: string): Array<[string, string]> {
  try {
    const payload = JSON.parse(value) as Record<string, unknown>;
    return Object.entries(payload).map(([key, entry], index) => [
      PROPOSAL_FIELD_LABELS[key] ?? (/[\u3400-\u9fff]/u.test(key) ? key : `补充信息 ${index + 1}`),
      proposalValue(entry, key),
    ]);
  } catch {
    return [];
  }
}

function proposalReason(reason: string | null | undefined, fallback: string): string {
  const text = reason?.trim();
  if (!text) return fallback;
  if (/\b[a-z]+(?:_[a-z0-9]+)+\b/i.test(text)) return fallback;
  return text;
}

function proposalSummary(value: string): { action: string; subject: string; detail: string; fields: Array<[string, string]> } {
  try {
    const payload = JSON.parse(value) as Record<string, unknown>;
    const next = payload.new && typeof payload.new === 'object'
      ? payload.new as Record<string, unknown>
      : {};
    const subject = String(payload.entity ?? payload.entity_id ?? next.name ?? next.entity ?? '未命名对象');
    const entries = Object.entries(next).slice(0, 6).map(([key, entry]) => [
      proposalFieldLabel(key),
      proposalValue(entry, key),
    ] as [string, string]);
    return {
      action: PROPOSAL_ACTION_LABELS[String(payload.op ?? 'add')] ?? '设定变更',
      subject,
      detail: proposalReason(
        String(payload.reason ?? payload.note ?? payload.description ?? ''),
        '这条信息确认后可供后续章节引用。',
      ),
      fields: entries,
    };
  } catch {
    return {
      action: '设定变更',
      subject: '待确认内容',
      detail: '这条记录暂时无法整理为摘要，请刷新后重试。',
      fields: [],
    };
  }
}

const EMPTY_SELECTED_IDS: ReadonlySet<string> = new Set();
const EMPTY_BUSY_ACTIONS: ReadonlyMap<string, SingleDecisionKind> = new Map();

export interface ReviewWorkspaceBodyProps {
  loading: boolean;
  hasLoaded: boolean;
  loadError: string | null;
  actionError: string | null;
  items: ReviewQueueItem[];
  busy: string | null;
  busyActions?: ReadonlyMap<string, SingleDecisionKind>;
  selectedIds?: ReadonlySet<string>;
  requireNoConflict?: boolean;
  batchBusy?: boolean;
  batchResult?: BatchApproveSummary | null;
  onRetry: () => void;
  onDecide: (item: ReviewQueueItem, approve: boolean) => void;
  onToggleSelect?: (candidateId: string) => void;
  onToggleSelectAll?: () => void;
  onClearSelection?: () => void;
  onToggleRequireNoConflict?: (checked: boolean) => void;
  onBatchApprove?: () => void;
  onDismissBatchResult?: () => void;
}

export function ReviewWorkspaceBody({
  loading,
  hasLoaded,
  loadError,
  actionError,
  items,
  busy,
  busyActions = EMPTY_BUSY_ACTIONS,
  selectedIds = EMPTY_SELECTED_IDS,
  requireNoConflict = true,
  batchBusy = false,
  batchResult = null,
  onRetry,
  onDecide,
  onToggleSelect,
  onToggleSelectAll,
  onClearSelection,
  onToggleRequireNoConflict,
  onBatchApprove,
  onDismissBatchResult,
}: ReviewWorkspaceBodyProps): JSX.Element {
  const viewState = resolveWorkspaceViewState({ loading, hasLoaded, loadError });
  const inlineError = actionError ?? (hasLoaded ? loadError : null);

  if (viewState === 'loading') {
    return <LoadingStatus className="workspace-loading">正在搬运待审校样…</LoadingStatus>;
  }

  if (viewState === 'error' && loadError) {
    return (
      <WorkspaceErrorState
        title="审核队列暂时无法加载"
        message={loadError}
        retrying={loading}
        onRetry={onRetry}
        showStudioLink
      />
    );
  }

  const selectedCount = items.reduce(
    (count, item) => count + (selectedIds.has(item.candidate_id) ? 1 : 0),
    0,
  );
  const allSelected = items.length > 0 && selectedCount === items.length;

  return (
    <>
      {inlineError && <div className="workspace-banner" role="alert">{inlineError}</div>}
      {items.length > 0 && (
        <section className="review-bulk-bar" aria-label="批量审核操作栏">
          <div className="review-bulk-left">
            <label className="review-bulk-check">
              <input
                type="checkbox"
                className="review-checkbox"
                checked={allSelected}
                disabled={batchBusy}
                onChange={() => onToggleSelectAll?.()}
              />
              <span>全选 ({items.length})</span>
            </label>
            <span className="review-bulk-divider" aria-hidden="true" />
            <span className="review-bulk-count">已选 {selectedCount} 项</span>
            <button
              type="button"
              className="review-bulk-clear"
              disabled={selectedCount === 0 || batchBusy}
              onClick={() => onClearSelection?.()}
            >
              清除选择
            </button>
          </div>
          <div className="review-bulk-right">
            <label className="review-bulk-guard">
              <input
                type="checkbox"
                className="review-checkbox"
                checked={requireNoConflict}
                disabled={batchBusy}
                onChange={(event) => onToggleRequireNoConflict?.(event.target.checked)}
              />
              <span>跳过存在冲突的条目</span>
            </label>
            <button
              type="button"
              className="review-bulk-submit"
              disabled={selectedCount === 0 || batchBusy}
              onClick={() => onBatchApprove?.()}
            >
              {batchBusy ? '批量处理中…' : `批量确认已选 (${selectedCount})`}
            </button>
          </div>
        </section>
      )}
      {batchResult && (
        <section className="review-batch-banner" role="status" aria-live="polite">
          <div className="review-batch-banner-head">
            <p>
              上次批量处理：已确认 <b>{batchResult.approvedCount}</b> 条设定
              {batchResult.skipped.length > 0 && (
                <>
                  ，跳过 <b className="is-skipped">{batchResult.skipped.length}</b> 条条目
                </>
              )}
            </p>
            {onDismissBatchResult && (
              <button
                type="button"
                className="review-batch-dismiss"
                onClick={onDismissBatchResult}
              >
                关闭
              </button>
            )}
          </div>
          {batchResult.skipped.length > 0 && (
            <ul className="review-batch-skipped-list">
              {batchResult.skipped.map((entry) => (
                <li key={entry.candidateId}>
                  <b>{entry.label}</b>
                  <span>{entry.reason}</span>
                </li>
              ))}
            </ul>
          )}
        </section>
      )}
      {items.length === 0 ? (
        <section className="review-route-empty"><span>全部处理完成</span><h2>没有待确认设定</h2><p>下一章生成完成后，新设定会在这里等待你确认。</p></section>
      ) : (
        <div className="review-proof-list">
          {items.map((item, index) => {
            const summary = proposalSummary(item.proposal_json);
            const recordFields = proposalRecordFields(item.proposal_json);
            const itemAction = busyActions.get(item.candidate_id)
              ?? (busy === item.candidate_id ? 'approve' : null);
            const isItemBusy = batchBusy || itemAction != null;
            const isSelected = selectedIds.has(item.candidate_id);
            const cardNo = String(index + 1).padStart(2, '0');
            return (
              <article key={item.candidate_id} className={isItemBusy ? 'is-busy' : undefined}>
                <div className="review-proof-rail">
                  <input
                    type="checkbox"
                    className="review-checkbox"
                    checked={isSelected}
                    disabled={isItemBusy}
                    aria-label={`选择条目 ${cardNo}：${summary.subject}`}
                    onChange={() => onToggleSelect?.(item.candidate_id)}
                  />
                  <div className="review-proof-no">{cardNo}</div>
                </div>
                <div className="review-proof-main">
                  <div><span>{factTypeLabel(item.fact_type)}</span><b>{riskTierLabel(item.risk_tier)}</b><small>来自第 {item.source_chapter} 章</small></div>
                  <div className="review-readable-change">
                    <span>{summary.action}</span>
                    <h3>{summary.subject}</h3>
                    <p>{proposalReason(item.reason, summary.detail)}</p>
                    {summary.fields.length > 0 && (
                      <dl>{summary.fields.map(([key, value]) => <div key={key}><dt>{key}</dt><dd>{value}</dd></div>)}</dl>
                    )}
                    {recordFields.length > 0 && (
                      <details>
                        <summary>查看全部变更信息</summary>
                        <dl>{recordFields.map(([key, value], fieldIndex) => <div key={`${key}-${fieldIndex}`}><dt>{key}</dt><dd>{value}</dd></div>)}</dl>
                      </details>
                    )}
                  </div>
                </div>
                <div className="review-proof-actions">
                  <button
                    type="button"
                    onClick={() => onDecide(item, false)}
                    disabled={isItemBusy}
                  >
                    {itemAction === 'reject' ? '处理中…' : '退稿'}
                  </button>
                  <button
                    type="button"
                    className="primary"
                    onClick={() => onDecide(item, true)}
                    disabled={isItemBusy}
                  >
                    {itemAction === 'approve' ? '处理中…' : '确认这条设定'}
                  </button>
                </div>
              </article>
            );
          })}
        </div>
      )}
    </>
  );
}

export default function ReviewWorkspacePage(): JSX.Element {
  const { project, refetchProjects } = useWorkspaceOutlet();
  useDocumentTitle(`审核印刷台 · ${project.name} · zi`);
  const [items, setItems] = useState<ReviewQueueItem[]>([]);
  const [loadedKey, setLoadedKey] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [busyActions, setBusyActions] = useState<Map<string, SingleDecisionKind>>(() => new Map());
  const [selectedIds, setSelectedIds] = useState<Set<string>>(() => new Set());
  const [requireNoConflict, setRequireNoConflict] = useState(true);
  const [batchBusy, setBatchBusy] = useState(false);
  const [batchResult, setBatchResult] = useState<BatchApproveSummary | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const hasLoaded = loadedKey === project.project_id;

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const [queue, staging] = await Promise.all([api.reviews(project.project_id), api.staging(project.project_id)]);
      const merged = new Map<string, ReviewQueueItem>();
      staging.forEach((item) => merged.set(item.candidate_id, item));
      queue.forEach((item) => merged.set(item.candidate_id, item));
      const nextItems = Array.from(merged.values());
      const validIds = new Set(nextItems.map((item) => item.candidate_id));
      setItems(nextItems);
      setSelectedIds((prev) => {
        if (prev.size === 0) return prev;
        const next = new Set<string>();
        prev.forEach((id) => {
          if (validIds.has(id)) next.add(id);
        });
        return next;
      });
      setLoadError(null);
      setLoadedKey(project.project_id);
    } catch (err) {
      setLoadError(message(err, '审核队列加载失败，请稍后重试。'));
    } finally {
      setLoading(false);
    }
  }, [project.project_id]);

  useEffect(() => {
    setItems([]);
    setSelectedIds(new Set());
    setBusyActions(new Map());
    setBatchBusy(false);
    setBatchResult(null);
    setLoadError(null);
    setActionError(null);
    void load();
  }, [load]);

  const toggleSelect = (candidateId: string): void => {
    setSelectedIds((prev) => {
      const next = new Set(prev);
      if (next.has(candidateId)) next.delete(candidateId);
      else next.add(candidateId);
      return next;
    });
  };

  const toggleSelectAll = (): void => {
    setSelectedIds((prev) => {
      const allSelected = items.length > 0 && items.every((item) => prev.has(item.candidate_id));
      if (allSelected) return new Set();
      return new Set(items.map((item) => item.candidate_id));
    });
  };

  const clearSelection = (): void => {
    setSelectedIds(new Set());
  };

  const decide = async (item: ReviewQueueItem, approve: boolean): Promise<void> => {
    const cid = item.candidate_id;
    setBusyActions((prev) => {
      const next = new Map(prev);
      next.set(cid, approve ? 'approve' : 'reject');
      return next;
    });
    setActionError(null);
    try {
      if (approve) {
        await api.approve(project.project_id, cid, { actor: 'web-author' });
      } else {
        await api.reject(project.project_id, cid, { actor: 'web-author', reason: '作者在审核台拒绝' });
      }
      setSelectedIds((prev) => {
        if (!prev.has(cid)) return prev;
        const next = new Set(prev);
        next.delete(cid);
        return next;
      });
      await load();
      refetchProjects();
    } catch (decisionError) {
      setActionError(message(decisionError, approve ? '确认设定失败，请稍后重试。' : '退回提案失败，请稍后重试。'));
    } finally {
      setBusyActions((prev) => {
        if (!prev.has(cid)) return prev;
        const next = new Map(prev);
        next.delete(cid);
        return next;
      });
    }
  };

  const handleBatchApprove = async (): Promise<void> => {
    const selectedItems = items.filter((item) => selectedIds.has(item.candidate_id));
    if (selectedItems.length === 0) return;

    const labelById = new Map<string, string>();
    selectedItems.forEach((item, index) => {
      const summary = proposalSummary(item.proposal_json);
      labelById.set(item.candidate_id, summary.subject || `候选设定 ${index + 1}`);
    });

    setBatchBusy(true);
    setActionError(null);
    try {
      const result = await api.batchApprove(project.project_id, {
        candidate_ids: selectedItems.map((item) => item.candidate_id),
        actor: 'web-author',
        require_no_conflict: requireNoConflict,
      });
      setBatchResult({
        approvedCount: result.approved.length,
        skipped: result.skipped.map((entry, index) => ({
          candidateId: entry.candidate_id,
          label: labelById.get(entry.candidate_id) ?? `候选设定 ${index + 1}`,
          reason: localizeBatchSkipReason(entry.reason),
        })),
      });
      setSelectedIds(new Set());
      await load();
      refetchProjects();
    } catch (batchError) {
      setActionError(message(batchError, '批量确认失败，请稍后重试。'));
    } finally {
      setBatchBusy(false);
    }
  };

  return (
    <main id="main-content" tabIndex={-1} className="routed-workspace-page review-route-page">
      <header className="route-page-head">
        <div><span>人工审核 · 设定确认</span><h1>审核印刷台</h1></div>
        <div className="review-page-head-aside">
          <p>正文可以自由生长，只有经过这里盖章的事实才会成为已确认设定。</p>
          {hasLoaded && items.length > 0 && (
            <div className="review-queue-count">待审队列：<b>{items.length}</b> 条候选</div>
          )}
        </div>
      </header>
      <ReviewWorkspaceBody
        loading={loading}
        hasLoaded={hasLoaded}
        loadError={loadError}
        actionError={actionError}
        items={items}
        busy={null}
        busyActions={busyActions}
        selectedIds={selectedIds}
        requireNoConflict={requireNoConflict}
        batchBusy={batchBusy}
        batchResult={batchResult}
        onRetry={() => { void load(); }}
        onDecide={(item, approve) => { void decide(item, approve); }}
        onToggleSelect={toggleSelect}
        onToggleSelectAll={toggleSelectAll}
        onClearSelection={clearSelection}
        onToggleRequireNoConflict={setRequireNoConflict}
        onBatchApprove={() => { void handleBatchApprove(); }}
        onDismissBatchResult={() => setBatchResult(null)}
      />
    </main>
  );
}
