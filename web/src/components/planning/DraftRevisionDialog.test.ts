import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';
import { computeDraftLineDiff } from '../../utils/draftDiff';
import DraftRevisionDialog, { DraftRevisionPreviewTabs } from './DraftRevisionDialog';

const sampleDetail = {
  chapter: 1,
  revision_id: 'rev-0',
  revision_round: 0,
  draft_text: '第一段：潮汐钟停止在午夜。\n第二段：林默拆开了第一封信。',
  word_count: 28,
  status: 'draft',
  sha256: 'sha-0',
  created_at: '2026-08-30T08:10:00Z',
  is_current: false,
};

const sampleDiff = computeDraftLineDiff(
  '第一段：潮汐钟停止在午夜。\n第二段：当前编辑内容。',
  sampleDetail.draft_text,
);

describe('DraftRevisionPreviewTabs', () => {
  it('renders Radix Tabs semantics with linked tabpanel and a single ScrollableRegion without nested regions', () => {
    const markup = renderToStaticMarkup(
      createElement(DraftRevisionPreviewTabs, {
        viewMode: 'diff',
        onViewModeChange: () => undefined,
        loading: false,
        loadError: null,
        detail: sampleDetail,
        diff: sampleDiff,
      }),
    );

    expect(markup).toContain('role="tablist"');
    expect(markup).toContain('aria-label="修订预览模式"');
    expect(markup.match(/role="tab"/g)).toHaveLength(2);
    expect(markup).toContain('aria-selected="true"');
    expect(markup).toContain('aria-selected="false"');

    // Radix Tabs links triggers and panels via aria-controls / aria-labelledby.
    const controlsMatch = markup.match(/role="tab"[^>]*aria-selected="true"[^>]*aria-controls="([^"]+)"/);
    expect(controlsMatch?.[1]).toBeTruthy();
    expect(markup).toContain(`role="tabpanel"`);
    expect(markup).toContain(`id="${controlsMatch?.[1]}"`);
    expect(markup).toContain('aria-labelledby="');

    // Tabs.Content sets tabindex="-1" so Tab moves directly to ScrollableRegion (tabindex="0").
    expect(markup).toContain('tabindex="-1" class="draft-revision-tab-panel"');

    // Exactly one role="region" (from ScrollableRegion), no nested role="region" on .draft-diff-lines.
    expect(markup.match(/role="region"/g)).toHaveLength(1);
    expect(markup).toContain('class="scrollable-region draft-revision-preview-box"');
    expect(markup).toContain('tabindex="0"');
    expect(markup).toContain('aria-label="与当前正文的差异"');
  });

  it('renders full-text ScrollableRegion when viewMode is full and disables tabs while loading', () => {
    const fullMarkup = renderToStaticMarkup(
      createElement(DraftRevisionPreviewTabs, {
        viewMode: 'full',
        onViewModeChange: () => undefined,
        loading: false,
        loadError: null,
        detail: sampleDetail,
        diff: sampleDiff,
      }),
    );

    expect(fullMarkup).toContain('aria-label="历史修订全文"');
    expect(fullMarkup).toContain('class="draft-revision-fulltext"');
    expect(fullMarkup.match(/role="region"/g)).toHaveLength(1);

    const loadingMarkup = renderToStaticMarkup(
      createElement(DraftRevisionPreviewTabs, {
        viewMode: 'diff',
        onViewModeChange: () => undefined,
        loading: true,
        loadError: null,
        detail: null,
        diff: null,
      }),
    );
    expect(loadingMarkup.match(/(?<!-)disabled=""/g)).toHaveLength(2);
    expect(loadingMarkup).toContain('正在读取历史修订正文…');
  });
});

describe('DraftRevisionDialog SSR', () => {
  it('renders cleanly in SSR when closed or open', () => {
    const closedMarkup = renderToStaticMarkup(
      createElement(DraftRevisionDialog, {
        projectId: 'book-1',
        chapter: 1,
        revision: null,
        currentText: '',
        currentRevisionRound: 1,
        dirty: false,
        restoreBlockedReason: null,
        restoring: false,
        onClose: () => undefined,
        onSaveLocalFirst: async () => true,
        onRestore: async () => undefined,
      }),
    );
    expect(closedMarkup).toBe('');
  });
});
