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

  it('accepts optional secondaryAction and confirmTone props cleanly in SSR', () => {
    const threeActionMarkup = renderToStaticMarkup(
      createElement(ConfirmDialog, {
        open: true,
        kicker: '未保存修改处理',
        title: '编辑器中有未保存的本地修改',
        description: '你可以先保存当前修改，或直接放弃未保存内容。',
        cancelLabel: '取消',
        confirmLabel: '先保存当前修改，再恢复此版本',
        busyLabel: '正在保存并恢复…',
        secondaryAction: {
          label: '放弃未保存修改并恢复',
          busyLabel: '正在恢复…',
          tone: 'danger',
          onClick: () => undefined,
        },
        onCancel: () => undefined,
        onConfirm: () => undefined,
      }),
    );
    expect(typeof threeActionMarkup).toBe('string');

    const dangerConfirmMarkup = renderToStaticMarkup(
      createElement(ConfirmDialog, {
        open: true,
        title: '编辑器中有未保存的本地修改',
        description: '直接放弃未保存内容并恢复。',
        confirmLabel: '放弃未保存修改并恢复',
        confirmTone: 'danger',
        onCancel: () => undefined,
        onConfirm: () => undefined,
      }),
    );
    expect(typeof dangerConfirmMarkup).toBe('string');
  });
});
