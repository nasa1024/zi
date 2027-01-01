import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';
import ScrollableRegion from './ScrollableRegion';

describe('ScrollableRegion', () => {
  it('renders a keyboard-focusable named region with merged class names', () => {
    const markup = renderToStaticMarkup(
      createElement(
        ScrollableRegion,
        {
          label: '切章预览列表',
          className: 'nf-import-preview-list',
          id: 'preview-scroll',
        },
        createElement('p', null, '第一章 启程'),
      ),
    );

    expect(markup).toContain('role="region"');
    expect(markup).toContain('tabindex="0"');
    expect(markup).toContain('aria-label="切章预览列表"');
    expect(markup).toContain('class="scrollable-region nf-import-preview-list"');
    expect(markup).toContain('id="preview-scroll"');
    expect(markup).toContain('第一章 启程');
  });

  it('uses the default scrollable-region class when className is omitted', () => {
    const markup = renderToStaticMarkup(
      createElement(ScrollableRegion, { label: '只读预览' }, '内容'),
    );

    expect(markup).toContain('class="scrollable-region"');
    expect(markup).toContain('role="region"');
    expect(markup).toContain('tabindex="0"');
    expect(markup).toContain('aria-label="只读预览"');
  });
});
