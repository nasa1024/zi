import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';
import { LoadingStatus, StatusBanner } from './StatusBanner';

describe('StatusBanner & LoadingStatus', () => {
  it('renders error tone with role="alert" and decorative icon hidden from screen readers', () => {
    const markup = renderToStaticMarkup(
      createElement(StatusBanner, { tone: 'err', full: true, children: '保存失败' }),
    );

    expect(markup).toContain('class="nf-msg err full"');
    expect(markup).toContain('role="alert"');
    expect(markup).not.toContain('role="status"');
    expect(markup).toContain('<span aria-hidden="true">⚠</span>');
    expect(markup).toContain('保存失败');
  });

  it('renders ok/info/plain tones with polite status live region and atomic announcements', () => {
    const okMarkup = renderToStaticMarkup(
      createElement(StatusBanner, { tone: 'ok', children: '已保存' }),
    );
    expect(okMarkup).toContain('class="nf-msg ok"');
    expect(okMarkup).toContain('role="status"');
    expect(okMarkup).toContain('aria-live="polite"');
    expect(okMarkup).toContain('aria-atomic="true"');
    expect(okMarkup).toContain('<span aria-hidden="true">✓</span>');

    const plainMarkup = renderToStaticMarkup(
      createElement(StatusBanner, { tone: 'plain', full: true, icon: 'ℹ️', children: '示例数据' }),
    );
    expect(plainMarkup).toContain('class="nf-msg full"');
    expect(plainMarkup).toContain('role="status"');
    expect(plainMarkup).toContain('<span aria-hidden="true">ℹ️</span>');
  });

  it('keeps interactive action buttons outside the live-region element', () => {
    const markup = renderToStaticMarkup(
      createElement(StatusBanner, {
        tone: 'err',
        actions: createElement('button', { type: 'button', className: 'nf-btn-sm' }, '重试'),
        children: '加载失败',
      }),
    );

    expect(markup).toMatch(/<div class="nf-msg err"><span class="nf-msg-body" role="alert">.*加载失败.*<\/span><button type="button" class="nf-btn-sm">重试<\/button><\/div>/);
  });

  it('renders LoadingStatus with polite live region and aria-hidden spinner', () => {
    const markup = renderToStaticMarkup(
      createElement(LoadingStatus, { className: 'workspace-loading', children: '正在读取写作配置…' }),
    );

    expect(markup).toContain('class="workspace-loading"');
    expect(markup).toContain('role="status"');
    expect(markup).toContain('aria-live="polite"');
    expect(markup).toContain('aria-atomic="true"');
    expect(markup).toContain('<span class="nf-spin" aria-hidden="true"></span>');
    expect(markup).toContain('正在读取写作配置…');
  });
});
