import { createElement, createRef } from 'react';
import type { JSX } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import {
  MemoryRouter,
  Outlet,
  Route,
  RouterProvider,
  Routes,
  createMemoryRouter,
} from 'react-router-dom';
import { describe, expect, it, vi } from 'vitest';
import StudioPage from '../pages/StudioPage';
import { ReviewWorkspaceBody } from '../pages/workspace/ReviewWorkspacePage';
import SettingsWorkspacePage, { SettingsExportStatus } from '../pages/workspace/SettingsWorkspacePage';
import { WorldWorkspaceBody } from '../pages/workspace/WorldWorkspacePage';
import WritingWorkspacePage, {
  WritingWorkspaceMainRegion,
} from '../pages/workspace/WritingWorkspacePage';
import CandidateProofs from './editor/CandidateProofs';
import ChapterEditor, {
  PassageDiffPopover,
  resolveManuscriptEscapeTarget,
} from './editor/ChapterEditor';
import { computeInlineDiff } from './editor/passageUtils';
import Hero from './Hero';
import { Modes } from './Modes';
import Nav from './Nav';
import AlignmentReportPanel from './planning/AlignmentReportPanel';
import { DraftRevisionPreviewTabs } from './planning/DraftRevisionDialog';
import AgentPanel from './studio/AgentPanel';
import MemoryPanel from './studio/MemoryPanel';
import ReferenceWorkbench from './studio/ReferenceWorkbench';
import VolumesPanel, { VolumeCard } from './studio/VolumesPanel';
import ScrollableRegion from './ui/ScrollableRegion';
import { computeDraftLineDiff } from '../utils/draftDiff';
import RootErrorFallback from './workspace/RootErrorFallback';
import StorySpine from './workspace/StorySpine';
import { WorkspaceShellRouteFallback, WorkspaceTopbar } from './workspace/WorkspaceShell';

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

  it('keeps <main id="main-content" tabindex="-1"> across loading, error, and loaded states in WritingWorkspacePage without nesting', () => {
    const dataRouter = createMemoryRouter(
      [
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
          children: [
            {
              path: '/studio/:projectId/write/:chapter',
              element: createElement(WritingWorkspacePage),
            },
          ],
        },
      ],
      { initialEntries: ['/studio/book-1/write/1'] },
    );
    const consoleError = vi.spyOn(console, 'error').mockImplementation(() => undefined);
    let pageMarkup: string;
    try {
      pageMarkup = renderToStaticMarkup(createElement(RouterProvider, { router: dataRouter }));
    } finally {
      consoleError.mockRestore();
    }
    expect(pageMarkup).toContain('<main id="main-content" tabindex="-1" class="writing-center">');
    expect(pageMarkup.match(/<main\b/g)).toHaveLength(1);

    const editorElement = createElement(ChapterEditor, {
      chapter: 1,
      title: '开篇',
      text: '正文内容',
      textareaRef: createRef<HTMLTextAreaElement>(),
      dirty: false,
      canSave: true,
      saving: false,
      saveMessage: '已保存',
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

    const loadingMarkup = renderInRouter(
      createElement(WritingWorkspaceMainRegion, {
        chapter: 1,
        loading: true,
        hasLoaded: false,
        loadError: null,
        actionError: null,
        onRetry: () => undefined,
        editor: editorElement,
        candidates: candidatesElement,
      }),
    );
    expect(loadingMarkup).toContain('<main id="main-content" tabindex="-1" class="writing-center">');
    expect(loadingMarkup).toContain('class="workspace-loading" role="status" aria-live="polite" aria-atomic="true"');
    expect(loadingMarkup.match(/<main\b/g)).toHaveLength(1);

    const errorMarkup = renderInRouter(
      createElement(WritingWorkspaceMainRegion, {
        chapter: 1,
        loading: false,
        hasLoaded: false,
        loadError: '加载失败',
        actionError: null,
        onRetry: () => undefined,
        editor: editorElement,
        candidates: candidatesElement,
      }),
    );
    expect(errorMarkup).toContain('<main id="main-content" tabindex="-1" class="writing-center">');
    expect(errorMarkup).toContain('role="alert"');
    expect(errorMarkup.match(/<main\b/g)).toHaveLength(1);

    const loadedMarkup = renderInRouter(
      createElement(WritingWorkspaceMainRegion, {
        chapter: 1,
        loading: false,
        hasLoaded: true,
        loadError: null,
        actionError: null,
        onRetry: () => undefined,
        editor: editorElement,
        candidates: candidatesElement,
      }),
    );
    expect(loadedMarkup).toContain('<main id="main-content" tabindex="-1" class="writing-center">');
    expect(loadedMarkup).toContain('<section class="manuscript-desk">');
    expect(loadedMarkup.match(/<main\b/g)).toHaveLength(1);
  });
});

describe('Polite live-region status and loading announcements (SC 4.1.3)', () => {
  it('announces status and loading regions politely across all seven previously unannounced sites', () => {
    const settingsExportMarkup = renderToStaticMarkup(
      createElement(SettingsExportStatus, {
        exportError: null,
        exportMessage: '已导出 全书.md',
      }),
    );
    expect(settingsExportMarkup).toContain('role="status"');
    expect(settingsExportMarkup).toContain('aria-live="polite"');
    expect(settingsExportMarkup).toContain('aria-atomic="true"');
    expect(settingsExportMarkup).toContain('已导出 全书.md');

    const referenceLoadingMarkup = renderInRouter(
      createElement(ReferenceWorkbench, {
        projectId: 'book-1',
        onChanged: () => undefined,
      }),
      '/studio/book-1/plan',
    );
    expect(referenceLoadingMarkup).toContain('class="nf-loading" role="status" aria-live="polite" aria-atomic="true"');
    expect(referenceLoadingMarkup).toContain('正在读取参考书记录…');

    const alignmentLoadingMarkup = renderToStaticMarkup(
      createElement(AlignmentReportPanel, {
        report: null,
        loading: true,
        onRevise: () => undefined,
        onReplan: () => undefined,
        onKeep: () => undefined,
      }),
    );
    expect(alignmentLoadingMarkup).toContain('class="inspector-loading" role="status" aria-live="polite" aria-atomic="true"');
    expect(alignmentLoadingMarkup).toContain('正在核对计划与实际…');

    const studioLoadingMarkup = renderInRouter(createElement(StudioPage), '/studio');
    expect(studioLoadingMarkup).toContain('class="workspace-loading" role="status" aria-live="polite" aria-atomic="true"');
    expect(studioLoadingMarkup).toContain('正在清点书架…');

    const reviewLoadingMarkup = renderInRouter(
      createElement(ReviewWorkspaceBody, {
        loading: true,
        hasLoaded: false,
        loadError: null,
        actionError: null,
        items: [],
        busy: null,
        onRetry: () => undefined,
        onDecide: () => undefined,
      }),
      '/studio/book-1/review',
    );
    expect(reviewLoadingMarkup).toContain('class="workspace-loading" role="status" aria-live="polite" aria-atomic="true"');
    expect(reviewLoadingMarkup).toContain('正在搬运待审校样…');

    const worldLoadingMarkup = renderInRouter(
      createElement(WorldWorkspaceBody, {
        asOf: 1,
        loading: true,
        hasLoaded: false,
        loadError: null,
        actionError: null,
        bible: null,
        state: null,
        search: null,
        onRetry: () => undefined,
      }),
      '/studio/book-1/world',
    );
    expect(worldLoadingMarkup).toContain('class="workspace-loading" role="status" aria-live="polite" aria-atomic="true"');
    expect(worldLoadingMarkup).toContain('正在读取该章状态…');
  });
});

describe('Inline rewrite accessibility fixes (WCAG 2.2 SC 2.4.3, SC 2.1.1, SC 1.4.11)', () => {
  it('places rewrite overlay container after textarea and exposes focusable diff panes with labels', () => {
    const editorMarkup = renderToStaticMarkup(createElement(ChapterEditor, {
      projectId: 'book-1',
      baseRevisionId: 'rev-1',
      chapter: 1,
      title: '开篇',
      text: '林默推开铁门，看见走廊尽头站着一个人。',
      textareaRef: createRef<HTMLTextAreaElement>(),
      dirty: false,
      canSave: true,
      canEdit: true,
      saving: false,
      saveMessage: '已保存',
      generating: false,
      generationStages: [],
      contentLanguage: 'zh-CN',
      onChange: () => undefined,
      onSave: () => undefined,
      onGenerate: () => undefined,
    }));

    expect(editorMarkup.indexOf('class="passage-overlay-anchor"')).toBeGreaterThan(
      editorMarkup.indexOf('</textarea>'),
    );
    expect(editorMarkup).not.toMatch(/tabindex="[1-9]/);

    const diffMarkup = renderToStaticMarkup(createElement(PassageDiffPopover, {
      snapshot: {
        start: 0,
        end: 6,
        selectedText: '林默推开铁门',
        fullText: '林默推开铁门，看见走廊尽头站着一个人。',
        action: 'rewrite',
        instruction: '',
      },
      streaming: false,
      stageText: '建议已就绪',
      proposedText: '林默猛地推开铁门',
      error: null,
      selectionStale: false,
      meta: null,
      numberLocale: 'zh-CN',
      diffSegments: computeInlineDiff('林默推开铁门', '林默猛地推开铁门'),
      onAccept: () => undefined,
      onRetry: () => undefined,
      onClose: () => undefined,
    }));

    expect(diffMarkup).toContain('class="passage-diff-popover" tabindex="-1"');
    expect(diffMarkup).toContain('class="passage-diff-text" tabindex="0" role="region" aria-label="原文内容"');
    expect(diffMarkup).toContain('class="passage-diff-text" tabindex="0" role="region" aria-label="建议改写内容"');
    expect(resolveManuscriptEscapeTarget({ hasPopover: true, hasSelection: false, hasUndo: false })).toBe('popover');
    expect(resolveManuscriptEscapeTarget({ hasPopover: false, hasSelection: true, hasUndo: false })).toBe('toolbar');
  });

  it('enforces >= 3:1 border tokens and preserves global focus-visible outline on passage rewrite controls', async () => {
    interface NodeFsModule {
      readFileSync(path: URL, encoding: 'utf8'): string;
    }
    const nodeFsSpecifier = 'node:fs';
    const nodeFs = (await import(/* @vite-ignore */ nodeFsSpecifier)) as unknown as NodeFsModule;
    const css = nodeFs.readFileSync(new URL('../styles/writing-redesign.css', import.meta.url), 'utf8');

    const dismissRule = css.match(/\.passage-toolbar-dismiss\s*\{([^}]*)\}/);
    expect(dismissRule).not.toBeNull();
    expect(dismissRule![1]).toContain('var(--ink-soft)');
    expect(dismissRule![1]).not.toContain('35%');

    const inputRule = css.match(/\.passage-instruction-input\s*\{([^}]*)\}/);
    expect(inputRule).not.toBeNull();
    expect(inputRule![1]).toContain('var(--ink-soft)');
    expect(inputRule![1]).not.toContain('38%');

    const inputFocusRule = css.match(/\.passage-instruction-input:focus\s*\{([^}]*)\}/);
    expect(inputFocusRule).not.toBeNull();
    expect(inputFocusRule![1]).not.toMatch(/outline\s*:\s*none/);
  });
});

describe('DraftRevisionDialog tabs & ScrollableRegion accessibility (SC 4.1.2, SC 2.1.1)', () => {
  it('exposes Radix tabpanel linkage and keyboard-focusable ScrollableRegion without nested regions', () => {
    const diff = computeDraftLineDiff('旧段落', '新段落');
    const markup = renderToStaticMarkup(
      createElement(DraftRevisionPreviewTabs, {
        viewMode: 'diff',
        onViewModeChange: () => undefined,
        loading: false,
        loadError: null,
        detail: {
          chapter: 1,
          revision_id: 'rev-1',
          revision_round: 1,
          draft_text: '新段落',
          word_count: 3,
          status: 'draft',
          sha256: 'sha-1',
          created_at: '2026-08-30T08:10:00Z',
          is_current: false,
        },
        diff,
      }),
    );

    expect(markup).toContain('role="tablist"');
    expect(markup).toContain('aria-label="修订预览模式"');
    expect(markup).toContain('role="tabpanel"');
    expect(markup).toContain('tabindex="-1"');
    expect(markup).toContain('class="scrollable-region draft-revision-preview-box"');
    expect(markup.match(/role="region"/g)).toHaveLength(1);

    const scrollMarkup = renderToStaticMarkup(
      createElement(
        ScrollableRegion,
        { className: 'nf-import-preview-list', label: '切章预览列表' },
        createElement('table', null),
      ),
    );
    expect(scrollMarkup).toContain('role="region"');
    expect(scrollMarkup).toContain('tabindex="0"');
    expect(scrollMarkup).toContain('aria-label="切章预览列表"');
  });
});

describe('Workspace header link accessible names (SC 2.5.3 Label in Name)', () => {
  const sampleProject = {
    project_id: 'book-1',
    name: '演示长篇',
    genre: 'xuanhuan',
    db_path: '/tmp/book-1.db',
    created_at: '2026-01-01T00:00:00Z',
    chapter_count: 3,
    canon_fact_count: 5,
    archived: false,
    content_language: 'zh-CN' as const,
  };

  it('starts .workspace-brand aria-label with visible text "zi 创作台" and derives .workspace-project-switcher name from visible text plus sr-only context', () => {
    const markup = renderInRouter(
      createElement(WorkspaceTopbar, {
        project: sampleProject,
        currentChapter: 1,
        workspaceSearch: '',
        pathname: '/studio/book-1/write/1',
        online: true,
      }),
    );

    const brandMatch = markup.match(/<a[^>]*class="workspace-brand"[^>]*>/);
    expect(brandMatch?.[0]).toBeTruthy();
    const brandAriaLabel = brandMatch?.[0].match(/aria-label="([^"]+)"/)?.[1];
    expect(brandAriaLabel).toBe('zi 创作台，返回主页');
    expect(brandAriaLabel?.startsWith('zi 创作台')).toBe(true);

    const switcherMatch = markup.match(/<a[^>]*class="workspace-project-switcher"[^>]*>[\s\S]*?<\/a>/);
    expect(switcherMatch?.[0]).toBeTruthy();
    expect(switcherMatch?.[0]).not.toContain('aria-label=');
    expect(switcherMatch?.[0]).toContain('<span class="workspace-project-name">演示长篇</span>');
    expect(switcherMatch?.[0]).toContain('<span aria-hidden="true">↗</span>');
    expect(switcherMatch?.[0]).toContain('<span class="sr-only">（返回书架切换项目）</span>');
  });

  it('preserves sr-only destination context on .workspace-project-switcher even when project.name is blank', () => {
    const markup = renderInRouter(
      createElement(WorkspaceTopbar, {
        project: { ...sampleProject, name: '' },
        currentChapter: 1,
        workspaceSearch: '',
        pathname: '/studio/book-1/plan',
        online: null,
      }),
      '/studio/book-1/plan',
    );

    const switcherMatch = markup.match(/<a[^>]*class="workspace-project-switcher"[^>]*>[\s\S]*?<\/a>/);
    expect(switcherMatch?.[0]).toBeTruthy();
    expect(switcherMatch?.[0]).not.toContain('aria-label=');
    expect(switcherMatch?.[0]).toContain('<span class="sr-only">（返回书架切换项目）</span>');
  });
});
