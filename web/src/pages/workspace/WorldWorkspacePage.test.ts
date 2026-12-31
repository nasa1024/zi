import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router-dom';
import { describe, expect, it } from 'vitest';
import { ApiError } from '../../api/client';
import type { FactHit } from '../../api/types';
import {
  FactRevertDialogContent,
  WorldWorkspaceBody,
  localizeRevertError,
} from './WorldWorkspacePage';

const sampleHit: FactHit = {
  id: 'fact-42',
  chapter: 12,
  snippet: 'power_rank: 林渊突破至筑基中期',
};

describe('WorldWorkspacePage inline fact revert and confirmation dialog', () => {
  it('translates HTTP 404 single-revision revert errors into clear Chinese copy', () => {
    const err404 = new ApiError('fact fact-42 没有可回退的前一版本（只有 1 条修订）', 404);
    expect(localizeRevertError(err404)).toBe('这条设定目前只有一个版本，没有更早的修订可供回退。');

    const err500 = new ApiError('Internal Server Error', 500);
    expect(localizeRevertError(err500)).toBe('服务暂时开小差，请稍后再试。');

    expect(localizeRevertError(new Error('raw_error_code'))).toBe('回退设定失败，请稍后重试。');
  });

  it('renders inline revert buttons on fact search hits and status notice banner', () => {
    const markup = renderToStaticMarkup(
      createElement(
        MemoryRouter,
        { initialEntries: ['/studio/book-1/world'] },
        createElement(WorldWorkspaceBody, {
          asOf: 12,
          loading: false,
          hasLoaded: true,
          loadError: null,
          actionError: null,
          notice: '已将该设定回退到上一版本，设定总览与检索结果已刷新。',
          bible: {
            content: '# 已确认设定总览（截至第 12 章）\n\n林渊处于筑基初期。',
            rendered_from: {},
            is_readonly: true,
          },
          state: {
            as_of_chapter: 12,
            power_ranks: { 林渊: '筑基初期' },
            knowledge_edges: [],
            timeline_events: [],
            item_ownership: {},
            gimmick_rules: [],
            numeric_facts: {},
          },
          search: {
            mode: 'bm25',
            hits: [sampleHit],
          },
          onRetry: () => undefined,
          onDismissNotice: () => undefined,
          onRequestRevert: () => undefined,
        }),
      ),
    );

    expect(markup).toContain('role="status"');
    expect(markup).toContain('已将该设定回退到上一版本，设定总览与检索结果已刷新。');
    expect(markup).toContain('回退上一版');
    expect(markup).toContain('第 12 章');
    expect(markup).toContain('林渊突破至筑基中期');
  });

  it('requires a non-empty revert reason and renders inline 404 error without losing fact context', () => {
    const emptyReasonMarkup = renderToStaticMarkup(
      createElement(FactRevertDialogContent, {
        hit: sampleHit,
        reason: '   ',
        submitting: false,
        error: null,
        onReasonChange: () => undefined,
        onCancel: () => undefined,
        onConfirm: () => undefined,
      }),
    );

    expect(emptyReasonMarkup).toContain('回退这条设定到上一版本？');
    expect(emptyReasonMarkup).toContain('回退原因（必填）');
    expect(emptyReasonMarkup).toMatch(/class="archive-modal-confirm"[^>]*disabled=""/);

    const readyMarkup = renderToStaticMarkup(
      createElement(FactRevertDialogContent, {
        hit: sampleHit,
        reason: '第 12 章误判了境界',
        submitting: false,
        error: null,
        onReasonChange: () => undefined,
        onCancel: () => undefined,
        onConfirm: () => undefined,
      }),
    );

    expect(readyMarkup).not.toMatch(/class="archive-modal-confirm"[^>]*disabled=""/);
    expect(readyMarkup).toContain('确认回退');

    const error404Markup = renderToStaticMarkup(
      createElement(FactRevertDialogContent, {
        hit: sampleHit,
        reason: '撤销误操作',
        submitting: false,
        error: '这条设定目前只有一个版本，没有更早的修订可供回退。',
        onReasonChange: () => undefined,
        onCancel: () => undefined,
        onConfirm: () => undefined,
      }),
    );

    expect(error404Markup).toContain('role="alert"');
    expect(error404Markup).toContain('这条设定目前只有一个版本，没有更早的修订可供回退。');
    expect(error404Markup).toContain('林渊突破至筑基中期');

    const submittingMarkup = renderToStaticMarkup(
      createElement(FactRevertDialogContent, {
        hit: sampleHit,
        reason: '撤销误操作',
        submitting: true,
        error: null,
        onReasonChange: () => undefined,
        onCancel: () => undefined,
        onConfirm: () => undefined,
      }),
    );

    expect(submittingMarkup).toContain('回退中…');
    expect(submittingMarkup).toMatch(/class="archive-modal-confirm"[^>]*disabled=""/);
  });
});
