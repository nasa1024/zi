import { createElement } from 'react';
import type { JSX } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter, Outlet, Route, Routes } from 'react-router-dom';
import { describe, expect, it, vi } from 'vitest';
import SettingsWorkspacePage from '../pages/workspace/SettingsWorkspacePage';
import Hero from './Hero';
import { Modes } from './Modes';
import Nav from './Nav';
import AgentPanel from './studio/AgentPanel';
import MemoryPanel from './studio/MemoryPanel';
import VolumesPanel, { VolumeCard } from './studio/VolumesPanel';
import RootErrorFallback from './workspace/RootErrorFallback';
import StorySpine from './workspace/StorySpine';
import { WorkspaceShellRouteFallback } from './workspace/WorkspaceShell';

function renderInRouter(element: JSX.Element, initialPath = '/studio/book-1/write/1'): string {
  const consoleError = vi.spyOn(console, 'error').mockImplementation(() => undefined);
  try {
    return renderToStaticMarkup(
      createElement(MemoryRouter, { initialEntries: [initialPath] }, element),
    );
  } finally {
    consoleError.mockRestore();
  }
}

describe('Landing & navigation accessibility fixes (Nav, Hero, Modes, StorySpine)', () => {
  it('renders native button type="button" for modal-opening CTAs in Nav and Hero', () => {
    const navMarkup = renderInRouter(createElement(Nav, { onStart: () => undefined }), '/');
    expect(navMarkup).toContain('<button type="button" class="btn nav-cta pink">开始创作 →</button>');
    expect(navMarkup).not.toContain('href="#cta"');

    const heroMarkup = renderToStaticMarkup(createElement(Hero, { onStart: () => undefined }));
    expect(heroMarkup).toContain('<button type="button" class="btn">⚡ 立即开写</button>');
    expect(heroMarkup).not.toContain('href="#cta"');
    expect(heroMarkup).toContain('href="#saga"');
  });

  it('exposes type="button" and aria-pressed on Modes toggle buttons', () => {
    const markup = renderToStaticMarkup(createElement(Modes));
    expect(markup).toContain('<button type="button" class="act" data-mode="gate" aria-pressed="true">');
    expect(markup).toContain('<button type="button" data-mode="auto" aria-pressed="false">');
  });

  it('renders a non-focusable disabled span for previous chapter at chapter 1 and a Link at chapter 2', () => {
    const ch1Markup = renderInRouter(
      createElement(StorySpine, {
        projectId: 'book-1',
        chapters: [],
        volumes: [],
        currentChapter: 1,
      }),
    );
    expect(ch1Markup).toContain('<span class="spine-step disabled" aria-disabled="true">← 上一章</span>');
    expect(ch1Markup).not.toMatch(/<a[^>]*spine-step[^>]*disabled/);

    const ch2Markup = renderInRouter(
      createElement(StorySpine, {
        projectId: 'book-1',
        chapters: [],
        volumes: [],
        currentChapter: 2,
      }),
    );
    expect(ch2Markup).toContain('href="/studio/book-1/write/1"');
    expect(ch2Markup).not.toContain('aria-disabled="true"');
  });
});

describe('Studio panel accessibility fixes (VolumesPanel, AgentPanel, MemoryPanel)', () => {
  it('binds VolumeCard objective label via FormField and provides accessible names for KR inputs and delete button', () => {
    const markup = renderToStaticMarkup(
      createElement(VolumeCard, {
        projectId: 'book-1',
        vol: {
          id: 'vol-1',
          volume_no: 1,
          title: '第一卷',
          status: 'writing',
          objective: '突破筑基',
          synopsis: '卷大纲',
          start_chapter: 1,
          end_chapter: 20,
          created_at: '2026-01-01T00:00:00Z',
          key_results: [
            { id: 'kr1', text: '拿到筑基丹', status: 'pending', evidence: '' },
          ],
        },
        onChanged: () => undefined,
      }),
    );

    const forMatch = markup.match(/<label for="([^"]+)">🎯 本卷目标<\/label>/);
    expect(forMatch?.[1]).toBeTruthy();
    expect(markup).toContain(`id="${forMatch?.[1]}"`);
    expect(markup).not.toContain('<label>📌 关键结果</label>');
    expect(markup).toContain('<span class="nf-field-label">📌 关键结果</span>');
    expect(markup).toContain('aria-label="关键结果 1"');
    expect(markup).toContain('aria-label="删除关键结果：拿到筑基丹"');
    expect(markup).toContain('aria-label="新增关键结果"');
  });

  it('renders KrStatusChip with semantic .status-chip classes, zero inline color styles, and aria-hidden emoji', () => {
    const markup = renderToStaticMarkup(
      createElement(VolumeCard, {
        projectId: 'book-1',
        vol: {
          id: 'vol-2',
          volume_no: 2,
          title: '第二卷',
          status: 'writing',
          objective: '宗门大比',
          synopsis: '',
          start_chapter: 21,
          end_chapter: 40,
          created_at: '2026-01-01T00:00:00Z',
          key_results: [
            { id: 'kr-met', text: '进入决赛', status: 'met', evidence: '第25章' },
            { id: 'kr-partial', text: '结交盟友', status: 'partial', evidence: '第28章' },
            { id: 'kr-missed', text: '夺得魁首', status: 'missed', evidence: '' },
            { id: 'kr-pending', text: '秘境开启', status: 'pending', evidence: '' },
          ],
        },
        onChanged: () => undefined,
      }),
    );

    expect(markup).toContain('class="status-chip is-success"');
    expect(markup).toContain('class="status-chip is-warning"');
    expect(markup).toContain('class="status-chip is-danger"');
    expect(markup).toContain('class="status-chip is-neutral"');
    expect(markup).not.toContain('class="rs-chip"');
    expect(markup).not.toMatch(/class="status-chip[^"]*"[^>]*style=/);
    expect(markup).toContain('<span aria-hidden="true">✅</span>');
    expect(markup).toContain('<span aria-hidden="true">🟡</span>');
    expect(markup).toContain('<span aria-hidden="true">🔴</span>');
    expect(markup).toContain('<span aria-hidden="true">⏳</span>');
  });

  it('adds aria-label, aria-expanded, aria-controls, and LoadingStatus in VolumesPanel', () => {
    const markup = renderToStaticMarkup(
      createElement(VolumesPanel, {
        projectId: 'book-1',
        onChanged: () => undefined,
      }),
    );

    expect(markup).toContain('aria-label="卷大纲方向提示（可选）"');
    expect(markup).toMatch(/aria-expanded="false" aria-controls="[^"]+"/);
    expect(markup).toContain('role="status" aria-live="polite" aria-atomic="true"');
    expect(markup).toContain('<span class="nf-spin" aria-hidden="true"></span>');
  });

  it('renders polite LoadingStatus in AgentPanel and MemoryPanel', () => {
    const agentMarkup = renderInRouter(
      createElement(
        Routes,
        null,
        createElement(Route, {
          path: '/studio/:projectId/write/:chapter',
          element: createElement(AgentPanel, {
            projectId: 'book-1',
            onChanged: () => undefined,
          }),
        }),
      ),
    );
    expect(agentMarkup).toContain('role="status" aria-live="polite" aria-atomic="true"');
    expect(agentMarkup).toContain('正在恢复创作现场…');

    const memoryMarkup = renderToStaticMarkup(
      createElement(MemoryPanel, { projectId: 'book-1' }),
    );
    expect(memoryMarkup).toContain('role="status" aria-live="polite" aria-atomic="true"');
    expect(memoryMarkup).toContain('加载记忆状态…');

    const settingsMarkup = renderInRouter(
      createElement(
        Routes,
        null,
        createElement(
          Route,
          {
            element: createElement(Outlet, {
              context: {
                project: {
                  project_id: 'book-1',
                  name: '测试书',
                  genre: 'xuanhuan',
                  db_path: '/tmp/book-1.db',
                  created_at: '2026-01-01T00:00:00Z',
                  chapter_count: 2,
                  canon_fact_count: 3,
                  archived: false,
                  content_language: 'zh-CN',
                },
                refetchProjects: () => undefined,
              },
            }),
          },
          createElement(Route, {
            path: '/studio/:projectId/settings',
            element: createElement(SettingsWorkspacePage),
          }),
        ),
      ),
      '/studio/book-1/settings',
    );
    expect(settingsMarkup).toContain('class="workspace-loading" role="status" aria-live="polite" aria-atomic="true"');
    expect(settingsMarkup).toContain('正在读取写作配置…');
  });
});

describe('Landmark preservation on error fallbacks (RootErrorFallback, WorkspaceShell)', () => {
  it('keeps <main> landmark intact without role="alert" while placing role="alert" on inner container', () => {
    const rootMarkup = renderToStaticMarkup(createElement(RootErrorFallback));
    expect(rootMarkup).toContain('<main class="root-error-fallback">');
    expect(rootMarkup).not.toMatch(/<main[^>]*role="alert"/);
    expect(rootMarkup).toContain('<div class="workspace-error-state" role="alert">');

    const shellMarkup = renderInRouter(
      createElement(WorkspaceShellRouteFallback, {
        error: '服务暂时开小差',
        errorKind: 'load_error',
        retrying: false,
        onRetry: () => undefined,
      }),
    );
    expect(shellMarkup).toContain('<main id="main-content" tabindex="-1" class="workspace-route-state">');
    expect(shellMarkup).not.toMatch(/<main[^>]*role="alert"/);
    expect(shellMarkup).toContain('<div class="workspace-route-alert" role="alert">');
  });
});
