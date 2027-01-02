import { act, createElement } from 'react';
import type { ComponentProps, ReactNode } from 'react';
import { createMemoryRouter, RouterProvider } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { api } from '../../api/client';
import type {
  ChapterContract,
  ChapterDraftRevisionSummary,
  StoryMap,
  StoryMapChapter,
  VolumeInfo,
} from '../../api/types';
import {
  FakeEvent,
  installMiniDom,
  setTextareaValueAndDispatchInput,
} from '../../test/miniDom';
import {
  DRAFT_BACKUP_DEBOUNCE_MS,
  readDraftBackup,
  writeDraftBackup,
} from '../../utils/draftBackup';

const renderCounts = {
  storySpine: 0,
  exportMenu: 0,
  candidateProofs: 0,
  contractInspector: 0,
  alignmentReportPanel: 0,
  draftVersionTimeline: 0,
  planVersionTimeline: 0,
};

let lastExportOptionsRef: unknown = null;
let capturedInspectRevision: ((revision: ChapterDraftRevisionSummary) => void) | null = null;

function resetRenderCounts(): void {
  renderCounts.storySpine = 0;
  renderCounts.exportMenu = 0;
  renderCounts.candidateProofs = 0;
  renderCounts.contractInspector = 0;
  renderCounts.alignmentReportPanel = 0;
  renderCounts.draftVersionTimeline = 0;
  renderCounts.planVersionTimeline = 0;
}

vi.mock('../../components/workspace/WorkspaceShell', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../components/workspace/WorkspaceShell')>();
  return {
    ...actual,
    useWorkspaceOutlet: () => ({
      project: {
        project_id: 'perf-book',
        name: '五百章长篇',
        genre: '玄幻',
        db_path: '/tmp/perf-book.db',
        created_at: '2026-01-01T00:00:00Z',
        chapter_count: 500,
        canon_fact_count: 10,
        archived: false,
        content_language: 'zh-CN',
      },
      focusMode: false,
      toggleFocusMode: vi.fn(),
    }),
  };
});

vi.mock('../../components/workspace/StorySpine', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../components/workspace/StorySpine')>();
  const OriginalMemo = actual.default;
  const OriginalInner = (OriginalMemo as unknown as { type: (p: ComponentProps<typeof OriginalMemo>) => ReactNode }).type;
  const { memo } = await import('react');
  const TrackedStorySpine = memo(function TrackedStorySpine(props: ComponentProps<typeof OriginalMemo>) {
    renderCounts.storySpine += 1;
    return createElement(OriginalInner, props);
  });
  return {
    ...actual,
    default: TrackedStorySpine,
  };
});

vi.mock('../../components/editor/CandidateProofs', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../components/editor/CandidateProofs')>();
  const Original = actual.default;
  function TrackedCandidateProofs(props: Parameters<typeof Original>[0]) {
    renderCounts.candidateProofs += 1;
    return createElement(Original, props);
  }
  return { ...actual, default: TrackedCandidateProofs };
});

vi.mock('../../components/planning/ContractInspector', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../components/planning/ContractInspector')>();
  const Original = actual.default;
  function TrackedContractInspector(props: Parameters<typeof Original>[0]) {
    renderCounts.contractInspector += 1;
    return createElement(Original, props);
  }
  return { ...actual, default: TrackedContractInspector };
});

vi.mock('../../components/planning/AlignmentReportPanel', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../components/planning/AlignmentReportPanel')>();
  const Original = actual.default;
  function TrackedAlignmentReportPanel(props: Parameters<typeof Original>[0]) {
    renderCounts.alignmentReportPanel += 1;
    return createElement(Original, props);
  }
  return { ...actual, default: TrackedAlignmentReportPanel };
});

vi.mock('../../components/planning/DraftVersionTimeline', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../components/planning/DraftVersionTimeline')>();
  const Original = actual.default;
  function TrackedDraftVersionTimeline(props: Parameters<typeof Original>[0]) {
    renderCounts.draftVersionTimeline += 1;
    capturedInspectRevision = props.onInspect;
    return createElement(Original, props);
  }
  return { ...actual, default: TrackedDraftVersionTimeline };
});

vi.mock('../../components/planning/PlanVersionTimeline', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../components/planning/PlanVersionTimeline')>();
  const Original = actual.default;
  function TrackedPlanVersionTimeline(props: Parameters<typeof Original>[0]) {
    renderCounts.planVersionTimeline += 1;
    return createElement(Original, props);
  }
  return { ...actual, default: TrackedPlanVersionTimeline };
});

vi.mock('../../components/ui/ExportMenu', () => ({
  default: ({ options }: { options: unknown }) => {
    renderCounts.exportMenu += 1;
    lastExportOptionsRef = options;
    return createElement('button', { type: 'button', 'data-testid': 'export-menu' }, '导出');
  },
}));

vi.mock('../../components/planning/DraftRevisionDialog', () => ({
  default: ({ revision, currentText }: { revision: unknown; currentText: string }) => (
    createElement('div', {
      'data-testid': 'draft-revision-dialog',
      'data-open': revision ? 'true' : 'false',
      'data-current-text': currentText,
    })
  ),
}));

vi.mock('../../components/planning/ReplanDialog', () => ({
  default: () => null,
}));

vi.mock('../../components/editor/ManuscriptSearchModal', () => ({
  default: () => null,
}));

vi.mock('../../components/ui/AccessibleModal', () => ({
  default: ({ open, children }: { open: boolean; children: ReactNode }) => (
    open ? createElement('div', { role: 'dialog' }, children) : null
  ),
  AccessibleModalTitle: ({ children }: { children: ReactNode }) => createElement('div', null, children),
  AccessibleModalDescription: ({ children }: { children: ReactNode }) => createElement('div', null, children),
}));

import WritingWorkspacePage from './WritingWorkspacePage';

function make500ChapterStoryMap(): StoryMap {
  const volumes: VolumeInfo[] = Array.from({ length: 10 }, (_, idx) => ({
    id: `vol-${idx + 1}`,
    volume_no: idx + 1,
    title: `第${idx + 1}卷`,
    synopsis: '',
    start_chapter: idx * 50 + 1,
    end_chapter: (idx + 1) * 50,
    status: 'writing',
    created_at: '2026-01-01T00:00:00Z',
    objective: '',
    key_results: [],
  }));
  const chapters: StoryMapChapter[] = Array.from({ length: 500 }, (_, idx) => {
    const ch = idx + 1;
    return {
      chapter: ch,
      title: `第${ch}章 雾港风波`,
      goal: `推进第 ${ch} 章剧情`,
      hook_text: null,
      status: ch <= 250 ? 'drafted' : 'planned',
      plan_version: 1,
      locked: false,
    };
  });
  return { plan: null, arcs: [], volumes, chapters };
}

const CONTRACT_CH1: ChapterContract = {
  chapter: 1,
  title: '第1章 雾港风波',
  goal: '开篇建立冲突',
  plan_version: 1,
  locked: false,
  arc_targets: [],
  volume_kr_targets: [],
  milestone_targets: [],
  must_advance: [],
  must_resolve: [],
  must_include_entities: [],
  must_not_reveal: [],
  must_not_resolve: [],
  forbidden_state_changes: [],
  target_state: {},
  success_criteria: [],
  beats: [],
};

function stubWorkspaceApi(initialText = '起始正文内容。'): void {
  const storyMap = make500ChapterStoryMap();
  vi.spyOn(api, 'storyMap').mockResolvedValue(storyMap);
  vi.spyOn(api, 'getChapterDraft').mockImplementation(async (_projectId, chapter) => ({
    chapter,
    revision_id: `rev-${chapter}`,
    revision_round: 1,
    draft_text: chapter === 1 ? initialText : `第${chapter}章服务端正文`,
    word_count: initialText.length,
  }));
  vi.spyOn(api, 'getChapterContract').mockResolvedValue(CONTRACT_CH1);
  vi.spyOn(api, 'getChapterAlignment').mockResolvedValue(null as never);
  vi.spyOn(api, 'getChapterPlanVersions').mockResolvedValue([]);
  vi.spyOn(api, 'listChapterDraftRevisions').mockResolvedValue({
    chapter: 1,
    total: 1,
    limit: 20,
    offset: 0,
    revisions: [
      {
        revision_id: 'rev-1',
        revision_round: 1,
        word_count: 7,
        status: 'draft',
        sha256: 'abc',
        created_at: '2026-01-01T00:00:00Z',
        is_current: true,
      },
    ],
  });
  vi.spyOn(api, 'listPipelineRuns').mockResolvedValue([]);
  vi.spyOn(api, 'getWritingProfile').mockResolvedValue({
    project_id: 'perf-book',
    content_language: 'zh-CN',
    target_market: 'cn_web',
    publication_format: 'web_serial',
    story_tags: [],
    content_warnings: [],
    writing_profile_id: 'cn_web_novel_v1',
    writing_profile_version: 1,
    writing_profile_overrides: {},
    profile: {
      id: 'cn_web_novel_v1',
      version: '1.0.0',
      name: '中文网文',
      language: 'zh-CN',
      market: 'cn_web',
      format: 'web_serial',
      prompt_rules: {},
      quality_rules: { chapter_word_range: [2000, 4000] },
    },
    history: [],
  });
}

async function mountWorkspace(initialPath = '/studio/perf-book/write/1') {
  const dom = installMiniDom();
  const { createRoot } = await import('react-dom/client');
  const router = createMemoryRouter(
    [
      {
        path: '/studio/:projectId/write/:chapter',
        element: createElement(WritingWorkspacePage),
      },
    ],
    { initialEntries: [initialPath] },
  );
  const root = createRoot(dom.container as unknown as HTMLElement);
  await act(async () => {
    root.render(createElement(RouterProvider, { router }));
  });
  await act(async () => {
    await Promise.resolve();
    await Promise.resolve();
  });
  return { dom, root, router };
}

describe('WritingWorkspacePage editor text boundary & debounced backup', () => {
  let domCleanup: (() => void) | null = null;

  afterEach(() => {
    vi.useRealTimers();
    domCleanup?.();
    domCleanup = null;
    capturedInspectRevision = null;
    lastExportOptionsRef = null;
    vi.restoreAllMocks();
  });

  it('causes zero re-renders of StorySpine and sibling panels across 20 consecutive keystrokes on 500 chapters', async () => {
    stubWorkspaceApi();
    resetRenderCounts();
    const { dom, root } = await mountWorkspace();
    domCleanup = dom.cleanup;

    const textarea = dom.container.querySelector('textarea');
    expect(textarea).not.toBeNull();
    if (!textarea) return;

    const exportOptionsBeforeTyping = lastExportOptionsRef;
    resetRenderCounts();

    // First keystroke transitions clean -> dirty; StorySpine is React.memo'd so it must not re-render
    await act(async () => {
      setTextareaValueAndDispatchInput(textarea, `${textarea.value}初`);
    });
    expect(renderCounts.storySpine).toBe(0);
    expect(lastExportOptionsRef).toBe(exportOptionsBeforeTyping);

    // Steady-state typing: 20 consecutive characters into a dirty chapter
    resetRenderCounts();
    let current = textarea.value;
    for (let i = 0; i < 20; i += 1) {
      current += String.fromCharCode(0x4e00 + i);
      await act(async () => {
        setTextareaValueAndDispatchInput(textarea, current);
      });
    }

    expect(textarea.value).toBe(current);
    expect(renderCounts.storySpine).toBe(0);
    expect(renderCounts.exportMenu).toBe(0);
    expect(renderCounts.candidateProofs).toBe(0);
    expect(renderCounts.contractInspector).toBe(0);
    expect(renderCounts.alignmentReportPanel).toBe(0);
    expect(renderCounts.draftVersionTimeline).toBe(0);
    expect(renderCounts.planVersionTimeline).toBe(0);

    await act(async () => {
      root.unmount();
    });
  });

  it('also keeps AlignmentReportPanel idle during steady-state typing when alignment tab is active', async () => {
    stubWorkspaceApi();
    resetRenderCounts();
    const { dom, root } = await mountWorkspace('/studio/perf-book/write/1#proofread');
    domCleanup = dom.cleanup;

    const textarea = dom.container.querySelector('textarea');
    expect(textarea).not.toBeNull();
    if (!textarea) return;

    await act(async () => {
      setTextareaValueAndDispatchInput(textarea, `${textarea.value}改`);
    });

    resetRenderCounts();
    let current = textarea.value;
    for (let i = 0; i < 20; i += 1) {
      current += String.fromCharCode(0x4e20 + i);
      await act(async () => {
        setTextareaValueAndDispatchInput(textarea, current);
      });
    }

    expect(renderCounts.alignmentReportPanel).toBe(0);
    expect(renderCounts.storySpine).toBe(0);

    await act(async () => {
      root.unmount();
    });
  });

  it('coalesces rapid localStorage backups, flushes on pagehide/beforeunload, and cancels on clear', async () => {
    vi.useFakeTimers();
    stubWorkspaceApi('原始正文');
    const { dom, root } = await mountWorkspace();
    domCleanup = dom.cleanup;

    const textarea = dom.container.querySelector('textarea');
    expect(textarea).not.toBeNull();
    if (!textarea) return;

    const setItemSpy = vi.spyOn(dom.window.localStorage, 'setItem');

    // Type 20 rapid characters within the debounce window
    let current = textarea.value;
    for (let i = 0; i < 20; i += 1) {
      current += String.fromCharCode(0x4e00 + i);
      await act(async () => {
        setTextareaValueAndDispatchInput(textarea, current);
      });
      await act(async () => {
        vi.advanceTimersByTime(10);
      });
    }
    expect(setItemSpy).toHaveBeenCalledTimes(0);

    // Advance past debounce window -> exactly 1 write with latest text
    await act(async () => {
      vi.advanceTimersByTime(DRAFT_BACKUP_DEBOUNCE_MS);
    });
    expect(setItemSpy).toHaveBeenCalledTimes(1);
    expect(readDraftBackup('perf-book', 1, dom.window.localStorage)?.text).toBe(current);

    // Type more and fire pagehide -> flushes immediately
    current += '页面隐藏';
    await act(async () => {
      setTextareaValueAndDispatchInput(textarea, current);
    });
    expect(setItemSpy).toHaveBeenCalledTimes(1);

    await act(async () => {
      dom.window.dispatchEvent(new FakeEvent('pagehide'));
    });
    expect(setItemSpy).toHaveBeenCalledTimes(2);
    expect(readDraftBackup('perf-book', 1, dom.window.localStorage)?.text).toBe(current);

    // Type more and fire beforeunload -> flushes immediately
    current += '关闭标签';
    await act(async () => {
      setTextareaValueAndDispatchInput(textarea, current);
    });
    expect(setItemSpy).toHaveBeenCalledTimes(2);

    await act(async () => {
      dom.window.dispatchEvent(new FakeEvent('beforeunload', { cancelable: true }));
    });
    expect(setItemSpy).toHaveBeenCalledTimes(3);
    expect(readDraftBackup('perf-book', 1, dom.window.localStorage)?.text).toBe(current);

    // Type and then revert back to synced server text -> cancels pending backup and clears storage
    await act(async () => {
      setTextareaValueAndDispatchInput(textarea, `${current}临时`);
    });
    await act(async () => {
      setTextareaValueAndDispatchInput(textarea, '原始正文');
    });
    await act(async () => {
      vi.advanceTimersByTime(DRAFT_BACKUP_DEBOUNCE_MS * 2);
    });
    expect(setItemSpy).toHaveBeenCalledTimes(3);
    expect(readDraftBackup('perf-book', 1, dom.window.localStorage)).toBeNull();

    await act(async () => {
      root.unmount();
    });
  });

  it('passes latestTextRef.current to DraftRevisionDialog only when previewRevision is active and syncs restored backups', async () => {
    stubWorkspaceApi('服务端正文');
    const dom = installMiniDom();
    domCleanup = dom.cleanup;

    // Seed a local backup before mounting so restore banner appears
    writeDraftBackup(
      'perf-book',
      1,
      { text: '本地恢复草稿内容', updatedAt: '2026-01-01T00:01:00Z', baseRevisionId: 'rev-1' },
      dom.window.localStorage,
    );

    const { createRoot } = await import('react-dom/client');
    const router = createMemoryRouter(
      [
        {
          path: '/studio/:projectId/write/:chapter',
          element: createElement(WritingWorkspacePage),
        },
      ],
      { initialEntries: ['/studio/perf-book/write/1'] },
    );
    const root = createRoot(dom.container as unknown as HTMLElement);
    await act(async () => {
      root.render(createElement(RouterProvider, { router }));
    });
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });

    const dialog = dom.container.querySelector('[data-testid="draft-revision-dialog"]')
      ?? dom.container.querySelectorAll('div').find((el) => el.getAttribute('data-testid') === 'draft-revision-dialog');
    expect(dialog?.getAttribute('data-open')).toBe('false');
    expect(dialog?.getAttribute('data-current-text')).toBe('');

    // Click restore local backup button
    const restoreBtn = dom.container.querySelectorAll('button').find((btn) => btn.textContent.includes('恢复本地草稿'));
    expect(restoreBtn).toBeDefined();
    await act(async () => {
      restoreBtn?.dispatchEvent(new FakeEvent('click', { bubbles: true }));
    });

    const textarea = dom.container.querySelector('textarea');
    expect(textarea?.value).toBe('本地恢复草稿内容');

    // Type additional live text without re-rendering page, then open revision preview
    if (textarea) {
      await act(async () => {
        setTextareaValueAndDispatchInput(textarea, '本地恢复草稿内容+新输入');
      });
    }

    expect(capturedInspectRevision).not.toBeNull();
    await act(async () => {
      capturedInspectRevision?.({
        revision_id: 'rev-1',
        revision_round: 1,
        word_count: 5,
        status: 'draft',
        sha256: 'abc',
        created_at: '2026-01-01T00:00:00Z',
        is_current: true,
      });
    });

    expect(dialog?.getAttribute('data-open')).toBe('true');
    expect(dialog?.getAttribute('data-current-text')).toBe('本地恢复草稿内容+新输入');

    await act(async () => {
      root.unmount();
    });
  });
});
