import { afterEach, describe, expect, it, vi } from 'vitest';
import { ApiError, api } from '../../api/client';
import type {
  ChapterCard,
  ChapterContract,
  ProjectWritingProfileResponse,
  StoryMap,
} from '../../api/types';
import {
  FOCUS_MODE_STORAGE_KEY,
  readFocusModePreference,
  writeFocusModePreference,
} from '../../components/workspace/WorkspaceShell';
import {
  buildWritingExportOptions,
  isFocusModeShortcut,
  loadChapterWorkspaceData,
  prepareWritingExport,
  resolveTargetWords,
} from './WritingWorkspacePage';

const STORY_MAP: StoryMap = {
  plan: {
    id: 'plan-1',
    version: 2,
    title: '潮汐列车',
    premise: '深海列车载着失忆的乘客驶向时间尽头',
    ending_direction: '找回被抹去的姓名并重启潮汐钟',
    status: 'active',
  },
  arcs: [
    {
      id: 'arc-1',
      title: '潮汐迷局',
      arc_type: 'main',
      summary: '揭开潮汐列车背后的时间循环',
      priority: 1,
      start_chapter: 1,
      end_chapter: 10,
      status: 'active',
      milestones: [],
    },
  ],
  volumes: [
    {
      id: 'vol-1',
      volume_no: 1,
      title: '第一卷 · 无名站台',
      objective: '揭开第一封未来来信',
      key_results: [
        {
          id: 'kr-1',
          text: '确认寄件人身份',
          status: 'pending',
          evidence: '',
        },
      ],
      start_chapter: 1,
      end_chapter: 10,
      status: 'active',
      created_at: '2026-01-01T00:00:00Z',
    },
  ],
  chapters: [
    {
      chapter: 4,
      title: '潮汐钟',
      goal: '读懂来自未来的信',
      status: 'planned',
      plan_version: 2,
      locked: false,
    },
    {
      chapter: 5,
      title: '失名列车',
      goal: '找回被抹去的名字',
      status: 'planned',
      plan_version: 2,
      locked: false,
    },
  ],
};

const CONTRACT_CH4: ChapterContract = {
  chapter: 4,
  title: '潮汐钟',
  goal: '读懂来自未来的信',
  plan_version: 2,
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

const CARD_CH4: ChapterCard = {
  chapter: 4,
  title: '潮汐钟',
  goal: '读懂来自未来的信',
  hook_text: '钟摆在午夜逆转',
  status: 'planned',
  plan_version: 2,
  locked: false,
  target_emotion: '悬疑',
  beats: [],
};

function stubBaseWorkspaceCalls(options?: {
  storyMap?: StoryMap;
  contract?: ChapterContract | Error;
  chapterCards?: ChapterCard[] | Error;
}) {
  vi.spyOn(api, 'storyMap').mockResolvedValue(options?.storyMap ?? STORY_MAP);
  vi.spyOn(api, 'getChapterDraft').mockResolvedValue({
    chapter: 4,
    draft_text: '正文草稿',
    word_count: 4,
  });
  if (options?.contract instanceof Error) {
    vi.spyOn(api, 'getChapterContract').mockRejectedValue(options.contract);
  } else {
    vi.spyOn(api, 'getChapterContract').mockResolvedValue(options?.contract ?? CONTRACT_CH4);
  }
  vi.spyOn(api, 'getChapterAlignment').mockResolvedValue(null as never);
  vi.spyOn(api, 'getChapterPlanVersions').mockResolvedValue([]);
  vi.spyOn(api, 'listChapterDraftRevisions').mockResolvedValue({
    chapter: 4,
    total: 0,
    limit: 20,
    offset: 0,
    revisions: [],
  });
  vi.spyOn(api, 'listPipelineRuns').mockResolvedValue([]);
  const listCardsSpy = options?.chapterCards instanceof Error
    ? vi.spyOn(api, 'listChapterCards').mockRejectedValue(options.chapterCards)
    : vi.spyOn(api, 'listChapterCards').mockResolvedValue(options?.chapterCards ?? [CARD_CH4]);

  return { listCardsSpy };
}

describe('loadChapterWorkspaceData', () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('skips listChapterCards when getChapterContract succeeds', async () => {
    const { listCardsSpy } = stubBaseWorkspaceCalls({ contract: CONTRACT_CH4 });

    const result = await loadChapterWorkspaceData('proj-1', 4);

    expect(listCardsSpy).not.toHaveBeenCalled();
    expect(result).not.toBeNull();
    expect(result?.activeCard).toBeNull();
    expect(result?.contract).toEqual(CONTRACT_CH4);
    expect(result?.storyMap.chapters).toEqual(STORY_MAP.chapters);
  });

  it.each([404, 405, 501])(
    'fetches only the active chapter card when getChapterContract fails with %i',
    async (status) => {
      const { listCardsSpy } = stubBaseWorkspaceCalls({
        storyMap: { ...STORY_MAP, chapters: [] },
        contract: new ApiError(`HTTP ${status}`, status),
        chapterCards: [CARD_CH4],
      });

      const result = await loadChapterWorkspaceData('proj-1', 4);

      expect(listCardsSpy).toHaveBeenCalledTimes(1);
      expect(listCardsSpy).toHaveBeenCalledWith('proj-1', 4, 4);
      expect(listCardsSpy).not.toHaveBeenCalledWith('proj-1', 1, 9999);
      expect(result).not.toBeNull();
      expect(result?.activeCard).toEqual(CARD_CH4);
      expect(result?.contract).toMatchObject({
        chapter: 4,
        title: '潮汐钟',
        goal: '读懂来自未来的信',
        target_emotion: '悬疑',
      });
      expect(result?.storyMap.chapters).toEqual([
        {
          chapter: 4,
          title: '潮汐钟',
          goal: '读懂来自未来的信',
          hook_text: '钟摆在午夜逆转',
          status: 'planned',
          plan_version: 2,
          locked: false,
          source_decision_id: undefined,
        },
      ]);
    },
  );

  it('keeps storyMap.chapters intact when non-empty during contract fallback', async () => {
    const { listCardsSpy } = stubBaseWorkspaceCalls({
      storyMap: STORY_MAP,
      contract: new ApiError('Not Found', 404),
      chapterCards: [CARD_CH4],
    });

    const result = await loadChapterWorkspaceData('proj-1', 4);

    expect(listCardsSpy).toHaveBeenCalledWith('proj-1', 4, 4);
    expect(result?.storyMap.chapters).toEqual(STORY_MAP.chapters);
  });

  it('cancels stale requests after the fallback listChapterCards await', async () => {
    let resolveCards!: (cards: ChapterCard[]) => void;
    const pendingCards = new Promise<ChapterCard[]>((resolve) => {
      resolveCards = resolve;
    });

    vi.spyOn(api, 'storyMap').mockResolvedValue(STORY_MAP);
    vi.spyOn(api, 'getChapterDraft').mockResolvedValue({ chapter: 4, draft_text: '', word_count: 0 });
    vi.spyOn(api, 'getChapterContract').mockRejectedValue(new ApiError('Not Found', 404));
    vi.spyOn(api, 'getChapterAlignment').mockResolvedValue(null as never);
    vi.spyOn(api, 'getChapterPlanVersions').mockResolvedValue([]);
    vi.spyOn(api, 'listChapterDraftRevisions').mockResolvedValue({
      chapter: 4,
      total: 0,
      limit: 20,
      offset: 0,
      revisions: [],
    });
    vi.spyOn(api, 'listPipelineRuns').mockResolvedValue([]);
    const listCardsSpy = vi.spyOn(api, 'listChapterCards').mockReturnValue(pendingCards);

    let stale = false;
    const loadPromise = loadChapterWorkspaceData('proj-1', 4, () => stale);

    // Wait for Promise.all to settle and trigger the fallback call.
    await vi.waitFor(() => {
      expect(listCardsSpy).toHaveBeenCalledWith('proj-1', 4, 4);
    });

    stale = true;
    resolveCards([CARD_CH4]);

    const result = await loadPromise;
    expect(result).toBeNull();
  });

  it('propagates non-fallback server errors instead of swallowing them', async () => {
    const { listCardsSpy } = stubBaseWorkspaceCalls({
      contract: new ApiError('Internal Server Error', 500),
    });

    await expect(loadChapterWorkspaceData('proj-1', 4)).rejects.toThrow('Internal Server Error');
    expect(listCardsSpy).not.toHaveBeenCalled();
  });

  it('loads draft revisions and falls back to an empty list on 404', async () => {
    stubBaseWorkspaceCalls({ contract: CONTRACT_CH4 });
    vi.spyOn(api, 'listChapterDraftRevisions').mockResolvedValueOnce({
      chapter: 4,
      total: 2,
      limit: 20,
      offset: 0,
      revisions: [
        {
          revision_id: 'draft-2',
          revision_round: 1,
          word_count: 120,
          status: 'draft',
          sha256: 'abc',
          created_at: '2026-01-02T00:00:00Z',
          is_current: true,
        },
        {
          revision_id: 'draft-1',
          revision_round: 0,
          word_count: 90,
          status: 'draft',
          sha256: 'def',
          created_at: '2026-01-01T00:00:00Z',
          is_current: false,
        },
      ],
    });

    const loaded = await loadChapterWorkspaceData('proj-1', 4);
    expect(loaded?.draftRevisionsTotal).toBe(2);
    expect(loaded?.draftRevisions.map((item) => item.revision_id)).toEqual(['draft-2', 'draft-1']);

    vi.spyOn(api, 'listChapterDraftRevisions').mockRejectedValueOnce(new ApiError('Not Found', 404));
    const degraded = await loadChapterWorkspaceData('proj-1', 4);
    expect(degraded?.draftRevisions).toEqual([]);
    expect(degraded?.draftRevisionsTotal).toBe(0);
  });
});

function makeWritingProfile(
  overrides: Record<string, unknown>,
  catalogRange?: number[],
): ProjectWritingProfileResponse {
  return {
    project_id: 'proj-1',
    content_language: 'zh-CN',
    target_market: 'cn_web',
    publication_format: 'web_serial',
    story_tags: [],
    content_warnings: [],
    writing_profile_id: 'cn_web_novel_v1',
    writing_profile_version: 1,
    writing_profile_overrides: overrides,
    profile: {
      id: 'cn_web_novel_v1',
      version: '1.0.0',
      name: '中文网文',
      language: 'zh-CN',
      market: 'cn_web',
      format: 'web_serial',
      prompt_rules: {},
      quality_rules: catalogRange ? { chapter_word_range: catalogRange } : {},
    },
    history: [],
  };
}

describe('resolveTargetWords', () => {
  it('computes midpoint from profile quality_rules.chapter_word_range', () => {
    expect(resolveTargetWords(makeWritingProfile({}, [1000, 5000]))).toBe(3000);
    expect(resolveTargetWords(makeWritingProfile({}, [1500, 2500]))).toBe(2000);
    expect(resolveTargetWords(makeWritingProfile({}, [2000, 3500]))).toBe(2750);
  });

  it('prefers writing_profile_overrides.chapter_word_range over catalog defaults', () => {
    expect(resolveTargetWords(makeWritingProfile({ chapter_word_range: [2400, 3600] }, [1000, 5000]))).toBe(3000);
    expect(resolveTargetWords(makeWritingProfile({ chapter_word_range: [1800, 2200] }, [1000, 5000]))).toBe(2000);
  });

  it('falls back to catalog range when override is invalid and returns null when both are invalid or missing', () => {
    expect(resolveTargetWords(makeWritingProfile({ chapter_word_range: [0, 0] }, [1500, 2500]))).toBe(2000);
    expect(resolveTargetWords(makeWritingProfile({ chapter_word_range: [3000, 1000] }, [1500, 2500]))).toBe(2000);
    expect(resolveTargetWords(makeWritingProfile({ chapter_word_range: ['bad', 2000] }, []))).toBeNull();
    expect(resolveTargetWords(makeWritingProfile({}, [-100, 500]))).toBeNull();
    expect(resolveTargetWords(null)).toBeNull();
  });
});

describe('focus mode shortcut and localStorage fallback', () => {
  it('matches Cmd/Ctrl + Shift + \\ without Alt', () => {
    expect(isFocusModeShortcut({ ctrlKey: true, metaKey: false, shiftKey: true, altKey: false, key: '|', code: 'Backslash' })).toBe(true);
    expect(isFocusModeShortcut({ ctrlKey: false, metaKey: true, shiftKey: true, altKey: false, key: '\\', code: 'Backslash' })).toBe(true);
    expect(isFocusModeShortcut({ ctrlKey: true, metaKey: false, shiftKey: false, altKey: false, key: '\\', code: 'Backslash' })).toBe(false);
    expect(isFocusModeShortcut({ ctrlKey: true, metaKey: false, shiftKey: true, altKey: true, key: '|', code: 'Backslash' })).toBe(false);
    expect(isFocusModeShortcut({ ctrlKey: false, metaKey: false, shiftKey: true, altKey: false, key: '|', code: 'Backslash' })).toBe(false);
  });

  it('reads and writes focus mode preference safely and falls back when storage throws', () => {
    const store = new Map<string, string>();
    const memoryStorage = {
      getItem: (key: string) => store.get(key) ?? null,
      setItem: (key: string, value: string) => { store.set(key, value); },
    };

    expect(readFocusModePreference(memoryStorage)).toBe(false);
    expect(writeFocusModePreference(true, memoryStorage)).toBe(true);
    expect(store.get(FOCUS_MODE_STORAGE_KEY)).toBe('true');
    expect(readFocusModePreference(memoryStorage)).toBe(true);
    expect(writeFocusModePreference(false, memoryStorage)).toBe(true);
    expect(readFocusModePreference(memoryStorage)).toBe(false);

    const throwingStorage = {
      getItem: () => { throw new Error('SecurityError'); },
      setItem: () => { throw new Error('QuotaExceededError'); },
    };
    expect(readFocusModePreference(throwingStorage)).toBe(false);
    expect(writeFocusModePreference(true, throwingStorage)).toBe(false);
    expect(readFocusModePreference(null)).toBe(false);
    expect(writeFocusModePreference(true, null)).toBe(false);
  });
});

describe('WritingWorkspacePage export options & pre-export flush', () => {
  it('exposes md, txt, docx, and epub formats without English Story Bible copy', () => {
    const options = buildWritingExportOptions(4);
    const formats = new Set(options.map((option) => option.params.format));
    expect(formats).toEqual(new Set(['md', 'txt', 'docx', 'epub']));
    expect(options.some((option) => option.params.scope === 'chapter' && option.params.chapter_no === 4)).toBe(true);
    for (const option of options) {
      expect(option.label).not.toContain('Story Bible');
      expect(option.detail ?? '').not.toContain('Story Bible');
    }
  });

  it('passes immediately without saving when editor is clean', async () => {
    const flushSave = vi.fn(async () => true);
    let actionError: string | null = 'previous error';
    const setActionError = vi.fn((updater: string | null | ((prev: string | null) => string | null)) => {
      actionError = typeof updater === 'function' ? updater(actionError) : updater;
    });

    const allowed = await prepareWritingExport({
      dirty: false,
      latestText: '已保存正文',
      lastSyncedText: '已保存正文',
      autosaveConflict: false,
      generating: false,
      awaitingGenerationSettlement: false,
      selecting: null,
      saving: false,
      flushSave,
      setActionError,
    });

    expect(allowed).toBe(true);
    expect(flushSave).not.toHaveBeenCalled();
    expect(actionError).toBeNull();
  });

  it('flushes unsaved edits before allowing export when dirty is true', async () => {
    const flushSave = vi.fn(async () => true);
    let actionError: string | null = null;
    const setActionError = vi.fn((updater: string | null | ((prev: string | null) => string | null)) => {
      actionError = typeof updater === 'function' ? updater(actionError) : updater;
    });

    const allowed = await prepareWritingExport({
      dirty: true,
      latestText: '刚写好的最新一段',
      lastSyncedText: '旧正文',
      autosaveConflict: false,
      generating: false,
      awaitingGenerationSettlement: false,
      selecting: null,
      saving: false,
      flushSave,
      setActionError,
    });

    expect(allowed).toBe(true);
    expect(flushSave).toHaveBeenCalledTimes(1);
    expect(actionError).toBeNull();
  });

  it('aborts export and keeps error banner when flushSave fails', async () => {
    let actionError: string | null = null;
    const setActionError = vi.fn((updater: string | null | ((prev: string | null) => string | null)) => {
      actionError = typeof updater === 'function' ? updater(actionError) : updater;
    });
    const flushSave = vi.fn(async () => {
      setActionError('正文保存失败');
      return false;
    });

    const allowed = await prepareWritingExport({
      dirty: true,
      latestText: '未保存正文',
      lastSyncedText: '旧正文',
      autosaveConflict: false,
      generating: false,
      awaitingGenerationSettlement: false,
      selecting: null,
      saving: false,
      flushSave,
      setActionError,
    });

    expect(allowed).toBe(false);
    expect(flushSave).toHaveBeenCalledTimes(1);
    expect(actionError).toBe('正文保存失败');
  });

  it('aborts export with fallback error when flushSave returns false without setting actionError', async () => {
    let actionError: string | null = null;
    const setActionError = vi.fn((updater: string | null | ((prev: string | null) => string | null)) => {
      actionError = typeof updater === 'function' ? updater(actionError) : updater;
    });
    const flushSave = vi.fn(async () => false);

    const allowed = await prepareWritingExport({
      dirty: true,
      latestText: '保存期间又打了字',
      lastSyncedText: '旧正文',
      autosaveConflict: false,
      generating: false,
      awaitingGenerationSettlement: false,
      selecting: null,
      saving: false,
      flushSave,
      setActionError,
    });

    expect(allowed).toBe(false);
    expect(actionError).toContain('取消导出');
  });

  it('blocks export without calling flushSave when autosaveConflict is active', async () => {
    const flushSave = vi.fn(async () => true);
    let actionError: string | null = null;
    const setActionError = vi.fn((updater: string | null | ((prev: string | null) => string | null)) => {
      actionError = typeof updater === 'function' ? updater(actionError) : updater;
    });

    const allowed = await prepareWritingExport({
      dirty: true,
      latestText: '冲突中的正文',
      lastSyncedText: '旧正文',
      autosaveConflict: true,
      generating: false,
      awaitingGenerationSettlement: false,
      selecting: null,
      saving: false,
      flushSave,
      setActionError,
    });

    expect(allowed).toBe(false);
    expect(flushSave).not.toHaveBeenCalled();
    expect(actionError).toContain('版本冲突');
  });

  it('blocks export without calling flushSave while generation is running', async () => {
    const flushSave = vi.fn(async () => true);
    let actionError: string | null = null;
    const setActionError = vi.fn((updater: string | null | ((prev: string | null) => string | null)) => {
      actionError = typeof updater === 'function' ? updater(actionError) : updater;
    });

    const allowed = await prepareWritingExport({
      dirty: true,
      latestText: '正文',
      lastSyncedText: '旧正文',
      autosaveConflict: false,
      generating: true,
      awaitingGenerationSettlement: false,
      selecting: null,
      saving: false,
      flushSave,
      setActionError,
    });

    expect(allowed).toBe(false);
    expect(flushSave).not.toHaveBeenCalled();
    expect(actionError).toContain('生成');
  });
});
