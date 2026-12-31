import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router-dom';
import { describe, expect, it } from 'vitest';
import type { ReviewQueueItem } from '../../api/types';
import {
  ReviewWorkspaceBody,
  localizeBatchSkipReason,
  type SingleDecisionKind,
} from './ReviewWorkspacePage';

const sampleItems: ReviewQueueItem[] = [
  {
    candidate_id: 'cand-1',
    fact_type: 'power_rank',
    risk_tier: 'low',
    status: 'pending_review',
    source_chapter: 12,
    proposal_json: JSON.stringify({
      op: 'update',
      entity: '林渊',
      new: { power_rank: '筑基中期' },
      reason: '林渊借助寒玉髓突破至筑基中期。',
    }),
    reason: '林渊借助寒玉髓突破至筑基中期。',
  },
  {
    candidate_id: 'cand-2',
    fact_type: 'item',
    risk_tier: 'medium',
    status: 'pending_review',
    source_chapter: 12,
    proposal_json: JSON.stringify({
      op: 'add',
      entity: '玄铁断剑',
      new: { owner: '林渊' },
      reason: '古战场遗迹石碑下拾获。',
    }),
    reason: '古战场遗迹石碑下拾获。',
  },
];

function renderReviewBody(props: Partial<Parameters<typeof ReviewWorkspaceBody>[0]> = {}): string {
  return renderToStaticMarkup(
    createElement(
      MemoryRouter,
      { initialEntries: ['/studio/book-1/review'] },
      createElement(ReviewWorkspaceBody, {
        loading: false,
        hasLoaded: true,
        loadError: null,
        actionError: null,
        items: sampleItems,
        busy: null,
        onRetry: () => undefined,
        onDecide: () => undefined,
        ...props,
      }),
    ),
  );
}

describe('ReviewWorkspacePage bulk approval and scoped busy state', () => {
  it('localizes backend batch skip reasons into natural Chinese without leaking raw codes', () => {
    expect(localizeBatchSkipReason('has_conflict_flags')).toBe('存在设定冲突，已按保护策略跳过');
    expect(localizeBatchSkipReason('not_found')).toBe('未找到对应候选设定，可能已被处理');
    expect(localizeBatchSkipReason('status=approved')).toBe('该设定已确认，无需重复处理');
    expect(localizeBatchSkipReason('status=rejected')).toBe('该候选已被退回，无法确认');
    expect(localizeBatchSkipReason('status=archived')).toBe('当前状态不可确认，请刷新后重试');
    expect(localizeBatchSkipReason('unexpected_db_error')).toBe('暂时无法确认，请稍后重试');
  });

  it('renders sticky bulk toolbar with select-all, conflict guard enabled by default, and selection counts', () => {
    const emptySelection = renderReviewBody({
      selectedIds: new Set(),
      requireNoConflict: true,
    });
    expect(emptySelection).toContain('全选 (2)');
    expect(emptySelection).toContain('已选 0 项');
    expect(emptySelection).toContain('跳过存在冲突的条目');
    expect(emptySelection).toContain('批量确认已选 (0)');
    expect(emptySelection).toMatch(/class="review-bulk-submit"[^>]*disabled=""/);
    expect(emptySelection).toMatch(/class="review-bulk-clear"[^>]*disabled=""/);

    const partialSelection = renderReviewBody({
      selectedIds: new Set(['cand-1']),
      requireNoConflict: true,
    });
    expect(partialSelection).toContain('已选 1 项');
    expect(partialSelection).toContain('批量确认已选 (1)');
    expect(partialSelection).not.toMatch(/class="review-bulk-submit"[^>]*disabled=""/);
    expect(partialSelection).toContain('aria-label="选择条目 01：林渊"');
    expect(partialSelection).toContain('aria-label="选择条目 02：玄铁断剑"');
  });

  it('renders partial-skip summary banner with approved count and localized skip reasons', () => {
    const markup = renderReviewBody({
      batchResult: {
        approvedCount: 3,
        skipped: [
          {
            candidateId: 'cand-2',
            label: '玄铁断剑',
            reason: localizeBatchSkipReason('has_conflict_flags'),
          },
        ],
      },
      onDismissBatchResult: () => undefined,
    });

    expect(markup).toContain('role="status"');
    expect(markup).toContain('上次批量处理：已确认');
    expect(markup).toContain('<b>3</b>');
    expect(markup).toContain('跳过 <b class="is-skipped">1</b> 条条目');
    expect(markup).toContain('玄铁断剑');
    expect(markup).toContain('存在设定冲突，已按保护策略跳过');
    expect(markup).not.toContain('has_conflict_flags');
    expect(markup).not.toContain('cand-2');
  });

  it('scopes single-item busy state to the clicked card while leaving other cards interactive', () => {
    const busyActions = new Map<string, SingleDecisionKind>([['cand-1', 'approve']]);
    const markup = renderReviewBody({ busyActions });

    const articles = markup.match(/<article[\s\S]*?<\/article>/g) ?? [];
    expect(articles).toHaveLength(2);

    // Card 1 is busy: marked is-busy, buttons disabled, approve button shows 处理中…
    expect(articles[0]).toContain('class="is-busy"');
    expect(articles[0]).toContain('处理中…');
    expect(articles[0]).toMatch(/disabled=""[^>]*>退稿</);

    // Card 2 remains interactive: no is-busy, no disabled buttons
    expect(articles[1]).not.toContain('class="is-busy"');
    expect(articles[1]).not.toContain('disabled=""');
    expect(articles[1]).toContain('>确认这条设定</button>');
  });

  it('disables all candidate cards and toolbar controls while batch approval is in flight', () => {
    const markup = renderReviewBody({
      selectedIds: new Set(['cand-1', 'cand-2']),
      batchBusy: true,
    });

    expect(markup).toContain('批量处理中…');
    const articles = markup.match(/<article[\s\S]*?<\/article>/g) ?? [];
    expect(articles).toHaveLength(2);
    expect(articles[0]).toContain('class="is-busy"');
    expect(articles[1]).toContain('class="is-busy"');
  });
});
