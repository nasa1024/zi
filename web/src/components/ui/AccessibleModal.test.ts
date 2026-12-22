import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';
import AccessibleModal from './AccessibleModal';

describe('AccessibleModal', () => {
  it('renders nothing when closed', () => {
    const markup = renderToStaticMarkup(createElement(AccessibleModal, {
      open: false,
      onClose: () => undefined,
      label: '测试对话框',
      children: createElement('p', null, 'hidden'),
    }));

    expect(markup).toBe('');
  });

  it('renders a native dialog with aria-labelledby and custom className when open', () => {
    const markup = renderToStaticMarkup(createElement(AccessibleModal, {
      open: true,
      onClose: () => undefined,
      labelledBy: 'dialog-heading',
      className: 'replan-dialog',
      children: createElement('h2', { id: 'dialog-heading' }, '标题'),
    }));

    expect(markup).toContain('<dialog');
    expect(markup).toContain('class="accessible-modal replan-dialog"');
    expect(markup).toContain('aria-labelledby="dialog-heading"');
    expect(markup).not.toContain('aria-label=');
  });

  it('renders aria-label when labelledBy is omitted', () => {
    const markup = renderToStaticMarkup(createElement(AccessibleModal, {
      open: true,
      onClose: () => undefined,
      label: '新建作品',
      children: createElement('p', null, 'content'),
    }));

    expect(markup).toContain('aria-label="新建作品"');
  });
});
