import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';
import ConfirmDialog from './ConfirmDialog';

describe('ConfirmDialog', () => {
  it('renders cleanly in SSR without throwing when closed or open', () => {
    const closedMarkup = renderToStaticMarkup(
      createElement(ConfirmDialog, {
        open: false,
        title: '确认操作？',
        description: '此操作不可撤销。',
        onCancel: () => undefined,
        onConfirm: () => undefined,
      }),
    );
    expect(closedMarkup).toBe('');

    const openMarkup = renderToStaticMarkup(
      createElement(ConfirmDialog, {
        open: true,
        kicker: '操作确认',
        title: '确认操作？',
        description: '此操作不可撤销。',
        confirmLabel: '确认执行',
        cancelLabel: '取消',
        busyLabel: '执行中…',
        onCancel: () => undefined,
        onConfirm: () => undefined,
      }),
    );
    expect(typeof openMarkup).toBe('string');
  });
});
