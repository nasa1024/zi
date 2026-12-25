import { createElement, createRef } from 'react';
import type { JSX } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router-dom';
import { describe, expect, it, vi } from 'vitest';
import ChapterEditor from '../editor/ChapterEditor';
import CandidateProofs from '../editor/CandidateProofs';
import { ReviewWorkspaceBody } from '../../pages/workspace/ReviewWorkspacePage';
import { WorldWorkspaceBody } from '../../pages/workspace/WorldWorkspacePage';
import {
  FAILED_WRITING_SAVE_MESSAGE,
  INITIAL_WRITING_SAVE_MESSAGE,
  WritingWorkspaceMainBody,
} from '../../pages/workspace/WritingWorkspacePage';
import RootErrorFallback from './RootErrorFallback';
import WorkspaceErrorBoundary from './WorkspaceErrorBoundary';
import WorkspaceErrorState from './WorkspaceErrorState';
import { WorkspaceShellRouteFallback } from './WorkspaceShell';
import { resolveWorkspaceViewState } from './workspaceLoadState';

function renderInRouter(element: JSX.Element): string {
  const consoleError = vi.spyOn(console, 'error').mockImplementation(() => undefined);
  try {
    return renderToStaticMarkup(
      createElement(MemoryRouter, { initialEntries: ['/studio/book-1/write/1'] }, element),
    );
  } finally {
    consoleError.mockRestore();
  }
}

describe('WorkspaceErrorState & RootErrorFallback', () => {
  it('renders an alert region with retry action, disabled state when retrying, and studio link', () => {
    const markup = renderInRouter(
      createElement(WorkspaceErrorState, {
        title: '审核队列暂时无法加载',
        message: '服务暂时开小差，请稍后再试。',
        retrying: true,
        onRetry: () => undefined,
        showStudioLink: true,
      }),
    );

    expect(markup).toContain('role="alert"');
    expect(markup).toContain('审核队列暂时无法加载');
    expect(markup).toContain('服务暂时开小差，请稍后再试。');
    expect(markup).toContain('disabled=""');
    expect(markup).toContain('正在重试…');
    expect(markup).toContain('href="/studio"');
  });

  it('renders localized root error fallback with reload and studio return actions', () => {
    const markup = renderToStaticMarkup(createElement(RootErrorFallback));

    expect(markup).toContain('<main class="root-error-fallback">');
    expect(markup).not.toMatch(/<main[^>]*role="alert"/);
    expect(markup).toContain('role="alert"');
    expect(markup).toContain('重新加载页面');
    expect(markup).toContain('href="/studio"');
    expect(markup).toContain('返回项目书架');
  });
});

describe('WorkspaceShellRouteFallback', () => {
  it('shows 未找到 only for not_found errors without a retry button', () => {
    const markup = renderInRouter(
      createElement(WorkspaceShellRouteFallback, {
        error: '没有找到这本书，请返回书架重新选择。',
        errorKind: 'not_found',
        retrying: false,
        onRetry: () => undefined,
      }),
    );

    expect(markup).toContain('未找到');
    expect(markup).toContain('这本书不在书架上');
    expect(markup).toContain('href="/studio"');
    expect(markup).not.toContain('重新加载');
  });

  it('shows load-error recovery with retry button and studio link for server or network failures', () => {
    const markup = renderInRouter(
      createElement(WorkspaceShellRouteFallback, {
        error: '服务暂时开小差，请稍后再试。',
        errorKind: 'load_error',
        retrying: false,
        onRetry: () => undefined,
      }),
    );

    expect(markup).toContain('<main id="main-content" tabindex="-1" class="workspace-route-state">');
    expect(markup).not.toMatch(/<main[^>]*role="alert"/);
    expect(markup).toContain('role="alert"');
    expect(markup).toContain('加载失败');
    expect(markup).not.toContain('未找到');
    expect(markup).toContain('服务暂时开小差，请稍后再试。');
    expect(markup).toContain('重新加载');
    expect(markup).toContain('href="/studio"');
  });
});

describe('WorkspaceErrorBoundary', () => {
  it('catches errors, renders localized recovery fallback, and resets on pathname change or retry', () => {
    expect(WorkspaceErrorBoundary.getDerivedStateFromError()).toEqual({ hasError: true });

    const onReset = vi.fn();
    const boundary = new WorkspaceErrorBoundary({
      resetKey: '/studio/book-1/write/1',
      onReset,
      children: createElement('div', null, '正常内容'),
    });
    boundary.state = { hasError: true };

    const setStateSpy = vi.spyOn(boundary, 'setState').mockImplementation((updater) => {
      const next = typeof updater === 'function'
        ? updater(boundary.state, boundary.props)
        : updater;
      if (next) {
        boundary.state = { ...boundary.state, ...next };
      }
    });

    const fallbackNode = boundary.render() as JSX.Element;
    const fallbackMarkup = renderInRouter(fallbackNode);
    expect(fallbackMarkup).toContain('role="alert"');
    expect(fallbackMarkup).toContain('重试当前视图');
    expect(fallbackMarkup).toContain('href="/studio"');

    // Unchanged pathname does not reset the boundary.
    boundary.componentDidUpdate({
      resetKey: '/studio/book-1/write/1',
      children: null,
    });
    expect(setStateSpy).not.toHaveBeenCalled();

    // Navigating to another route resets the boundary automatically.
    Object.defineProperty(boundary, 'props', {
      value: {
        ...boundary.props,
        resetKey: '/studio/book-1/review',
      },
      configurable: true,
    });
    boundary.componentDidUpdate({
      resetKey: '/studio/book-1/write/1',
      children: null,
    });
    expect(boundary.state.hasError).toBe(false);

    // Explicit retry resets the boundary and invokes onReset.
    boundary.state = { hasError: true };
    boundary.handleRetry();
    expect(boundary.state.hasError).toBe(false);
    expect(onReset).toHaveBeenCalledTimes(1);
  });
});

describe('Workspace load-failure gating across review, world, and writing pages', () => {
  it('resolves loading, error, and ready states without losing error panel during retry', () => {
    expect(resolveWorkspaceViewState({ loading: true, hasLoaded: false, loadError: null })).toBe('loading');
    expect(resolveWorkspaceViewState({ loading: false, hasLoaded: false, loadError: '失败' })).toBe('error');
    expect(resolveWorkspaceViewState({ loading: true, hasLoaded: false, loadError: '失败' })).toBe('error');
    expect(resolveWorkspaceViewState({ loading: false, hasLoaded: true, loadError: null })).toBe('ready');
    expect(resolveWorkspaceViewState({ loading: false, hasLoaded: true, loadError: '刷新失败' })).toBe('ready');
  });

  it('gates ReviewWorkspaceBody on initial load failure and preserves items on action error', () => {
    const failedMarkup = renderInRouter(
      createElement(ReviewWorkspaceBody, {
        loading: false,
        hasLoaded: false,
        loadError: '审核队列加载失败，请稍后重试。',
        actionError: null,
        items: [],
        busy: null,
        onRetry: () => undefined,
        onDecide: () => undefined,
      }),
    );

    expect(failedMarkup).toContain('role="alert"');
    expect(failedMarkup).toContain('重新加载');
    expect(failedMarkup).not.toContain('全部处理完成');
    expect(failedMarkup).not.toContain('没有待确认设定');

    const actionErrorMarkup = renderInRouter(
      createElement(ReviewWorkspaceBody, {
        loading: false,
        hasLoaded: true,
        loadError: null,
        actionError: '确认设定失败，请稍后重试。',
        items: [
          {
            candidate_id: 'cand-1',
            fact_type: 'character',
            risk_tier: 'medium',
            status: 'pending_review',
            source_chapter: 2,
            proposal_json: JSON.stringify({ op: 'add', entity: '沈砚', reason: '新出场角色' }),
            reason: '新出场角色',
          },
        ],
        busy: null,
        onRetry: () => undefined,
        onDecide: () => undefined,
      }),
    );

    expect(actionErrorMarkup).toContain('确认设定失败，请稍后重试。');
    expect(actionErrorMarkup).toContain('沈砚');
  });

  it('gates WorldWorkspaceBody on initial load failure and preserves loaded state on search error', () => {
    const failedMarkup = renderInRouter(
      createElement(WorldWorkspaceBody, {
        asOf: 3,
        loading: false,
        hasLoaded: false,
        loadError: '世界状态加载失败，请稍后重试。',
        actionError: null,
        bible: null,
        state: null,
        search: null,
        onRetry: () => undefined,
      }),
    );

    expect(failedMarkup).toContain('role="alert"');
    expect(failedMarkup).toContain('重新加载');
    expect(failedMarkup).not.toContain('暂无已确认设定。');
    expect(failedMarkup).not.toContain('状态快照');

    const searchErrorMarkup = renderInRouter(
      createElement(WorldWorkspaceBody, {
        asOf: 3,
        loading: false,
        hasLoaded: true,
        loadError: null,
        actionError: '检索失败，请稍后重试。',
        bible: {
          content: '# 已确认设定总览（截至第 3 章）\n\n沈砚持有黑曜戒。',
          rendered_from: {},
          is_readonly: true,
        },
        state: {
          as_of_chapter: 3,
          power_ranks: { 沈砚: '二阶' },
          knowledge_edges: [],
          timeline_events: [],
          item_ownership: { 黑曜戒: '沈砚' },
          gimmick_rules: [],
          numeric_facts: {},
        },
        search: null,
        onRetry: () => undefined,
      }),
    );

    expect(searchErrorMarkup).toContain('检索失败，请稍后重试。');
    expect(searchErrorMarkup).toContain('沈砚持有黑曜戒。');
    expect(searchErrorMarkup).toContain('状态快照');
  });

  it('gates WritingWorkspaceMainBody on initial load failure and never reports synced status', () => {
    expect(INITIAL_WRITING_SAVE_MESSAGE).not.toContain('正文已与服务端同步');
    expect(FAILED_WRITING_SAVE_MESSAGE).not.toContain('正文已与服务端同步');

    const editorElement = createElement(ChapterEditor, {
      chapter: 4,
      title: '月台尽头',
      text: '作者正在编辑的正文',
      textareaRef: createRef<HTMLTextAreaElement>(),
      dirty: true,
      canSave: true,
      saving: false,
      saveMessage: '保存失败，正文仍保留在当前页面',
      generating: false,
      generationStages: [],
      contentLanguage: 'zh-CN',
      onChange: () => undefined,
      onSave: () => undefined,
      onGenerate: () => undefined,
    });
    const candidatesElement = createElement(CandidateProofs, {
      detail: null,
      contentLanguage: 'zh-CN',
      selecting: null,
      onSelect: () => undefined,
    });

    const failedMarkup = renderInRouter(
      createElement(WritingWorkspaceMainBody, {
        chapter: 4,
        loading: false,
        hasLoaded: false,
        loadError: '写作工作区加载失败，请稍后重试。',
        actionError: null,
        onRetry: () => undefined,
        editor: editorElement,
        candidates: candidatesElement,
      }),
    );

    expect(failedMarkup).toContain('role="alert"');
    expect(failedMarkup).toContain('重新加载');
    expect(failedMarkup).not.toContain('月台尽头');
    expect(failedMarkup).not.toContain('正文已与服务端同步');

    const saveErrorMarkup = renderInRouter(
      createElement(WritingWorkspaceMainBody, {
        chapter: 4,
        loading: false,
        hasLoaded: true,
        loadError: null,
        actionError: '正文保存失败',
        onRetry: () => undefined,
        editor: editorElement,
        candidates: candidatesElement,
      }),
    );

    expect(saveErrorMarkup).toContain('正文保存失败');
    expect(saveErrorMarkup).toContain('作者正在编辑的正文');
  });
});
