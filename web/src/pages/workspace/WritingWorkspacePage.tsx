import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { JSX } from 'react';
import {
  useBeforeUnload,
  useBlocker,
  useLocation,
  useNavigate,
  useParams,
} from 'react-router-dom';
import type { BlockerFunction } from 'react-router-dom';
import { ApiError, api } from '../../api/client';
import type {
  AlignmentReport,
  ChapterCard,
  ChapterContract,
  ChapterDraft,
  ChapterDraftRevisionSummary,
  ChapterPlanVersion,
  DraftReplaceResponse,
  PipelineRunDetail,
  PipelineRunRecord,
  ProjectWritingProfileResponse,
  SSEStageEvent,
  StoryMap,
  StoryMapChapter,
  VolumeInfo,
} from '../../api/types';
import CandidateProofs from '../../components/editor/CandidateProofs';
import type { AutosaveState } from '../../components/editor/ChapterEditor';
import DraftEditorBoundary from '../../components/editor/DraftEditorBoundary';
import ManuscriptSearchModal from '../../components/editor/ManuscriptSearchModal';
import type { ManuscriptMatchTarget } from '../../components/editor/ManuscriptSearchModal';
import AlignmentReportPanel from '../../components/planning/AlignmentReportPanel';
import ContractInspector from '../../components/planning/ContractInspector';
import DraftRevisionDialog from '../../components/planning/DraftRevisionDialog';
import DraftVersionTimeline from '../../components/planning/DraftVersionTimeline';
import PlanVersionTimeline from '../../components/planning/PlanVersionTimeline';
import ReplanDialog from '../../components/planning/ReplanDialog';
import AccessibleModal, {
  AccessibleModalDescription,
  AccessibleModalTitle,
} from '../../components/ui/AccessibleModal';
import ExportMenu from '../../components/ui/ExportMenu';
import type { ExportMenuOption } from '../../components/ui/ExportMenu';
import { LoadingStatus } from '../../components/ui/StatusBanner';
import StorySpine from '../../components/workspace/StorySpine';
import WorkspaceErrorState from '../../components/workspace/WorkspaceErrorState';
import { resolveWorkspaceViewState } from '../../components/workspace/workspaceLoadState';
import { useWorkspaceOutlet } from '../../components/workspace/WorkspaceShell';
import { useDocumentTitle } from '../../hooks/useDocumentTitle';
import {
  clearDraftBackup,
  createDebouncedDraftBackup,
  readDraftBackup,
  writeDraftBackup,
} from '../../utils/draftBackup';
import type { DebouncedDraftBackupController, LocalDraftBackup } from '../../utils/draftBackup';
import { sessionStatusLabel, userFacingError } from '../../utils/uiText';

export const INITIAL_WRITING_SAVE_MESSAGE = '正在同步章节状态…';
export const FAILED_WRITING_SAVE_MESSAGE = '章节加载失败，尚未与服务端同步';

const EMPTY_MAP: StoryMap = { plan: null, arcs: [], volumes: [], chapters: [] };
const AUTOSAVE_DEBOUNCE_MS = 2000;
const CHAPTER_RUNS_LIMIT = 10;
const DRAFT_REVISIONS_PAGE_SIZE = 20;
const CANDIDATE_EXCERPT_CHARS = 220;

function parseChapterWordRange(raw: unknown): [number, number] | null {
  if (!Array.isArray(raw) || raw.length < 2) return null;
  const min = Number(raw[0]);
  const max = Number(raw[1]);
  if (!Number.isFinite(min) || !Number.isFinite(max) || min <= 0 || max < min) {
    return null;
  }
  return [min, max];
}

export function resolveTargetWords(
  profile: ProjectWritingProfileResponse | null | undefined,
): number | null {
  if (!profile) return null;
  const overrideRange = parseChapterWordRange(profile.writing_profile_overrides?.chapter_word_range);
  const catalogRange = parseChapterWordRange(profile.profile?.quality_rules?.chapter_word_range);
  const range = overrideRange ?? catalogRange;
  if (!range) return null;
  const midpoint = Math.floor((range[0] + range[1]) / 2);
  return midpoint > 0 ? midpoint : null;
}

export function isFocusModeShortcut(
  event: Pick<KeyboardEvent, 'ctrlKey' | 'metaKey' | 'shiftKey' | 'altKey' | 'key' | 'code'>,
): boolean {
  if (!(event.metaKey || event.ctrlKey) || !event.shiftKey || event.altKey) {
    return false;
  }
  return event.code === 'Backslash' || event.key === '\\' || event.key === '|';
}

function isRunDetailHistorical(
  currentDraft: ChapterDraft | null,
  detail: PipelineRunDetail | null,
  afterSave = false,
): boolean {
  if (!detail || !currentDraft?.draft_text) return false;
  if (detail.draft_text) {
    return currentDraft.draft_text !== detail.draft_text;
  }
  if (currentDraft.sha256 && detail.draft_sha256) {
    return currentDraft.sha256 !== detail.draft_sha256;
  }
  if (!afterSave && detail.draft_matches_current != null) {
    return !detail.draft_matches_current;
  }
  if (currentDraft.revision_id && detail.draft_id) {
    return currentDraft.revision_id !== detail.draft_id;
  }
  return afterSave;
}

async function optional<T>(promise: Promise<T>): Promise<T | null> {
  try {
    return await promise;
  } catch (error) {
    if (error instanceof ApiError && [404, 405, 501].includes(error.status)) return null;
    throw error;
  }
}

function errorMessage(error: unknown, fallback: string): string {
  return userFacingError(error, fallback);
}

function wait(milliseconds: number): Promise<void> {
  return new Promise((resolve) => { window.setTimeout(resolve, milliseconds); });
}

function isTerminalRunStatus(status: string): boolean {
  return ['completed', 'crashed', 'failed', 'blocked', 'cancelled', 'canceled'].includes(status.toLowerCase());
}

type GenerationReconcileSource = 'stopped' | 'recovered';
type GenerationReconcile = (
  token: number,
  baselineRunIds: Set<string>,
  source: GenerationReconcileSource,
  targetRunId?: string,
) => Promise<void>;

function currentVolume(volumes: VolumeInfo[], chapter: number): VolumeInfo | null {
  return volumes.find((volume) => (
    volume.start_chapter != null
    && volume.start_chapter <= chapter
    && (volume.end_chapter == null || volume.end_chapter >= chapter)
  )) ?? null;
}

function fallbackContract(
  chapter: number,
  card: ChapterCard | null | undefined,
  map: StoryMap,
): ChapterContract | null {
  if (!card) return null;
  const volume = currentVolume(map.volumes, chapter);
  return {
    chapter,
    title: card.title,
    goal: card.goal,
    plan_version: card.plan_version ?? 1,
    locked: card.locked ?? false,
    premise: map.plan?.premise,
    ending_direction: map.plan?.ending_direction,
    volume: volume ? {
      volume_no: volume.volume_no,
      title: volume.title,
      objective: volume.objective,
      key_results: volume.key_results,
    } : null,
    arc_targets: map.arcs
      .filter((arc) => arc.start_chapter <= chapter && (arc.end_chapter == null || arc.end_chapter >= chapter))
      .map((arc) => ({ id: arc.id, text: arc.title })),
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
    target_emotion: card.target_emotion,
    opening_hook_type: card.opening_hook_type,
    hook_type: card.hook_type,
    expectation_score: card.expectation_score,
    beats: card.beats,
  };
}

function mapCards(cards: ChapterCard[]): StoryMapChapter[] {
  return cards.map((card) => ({
    chapter: card.chapter,
    title: card.title,
    goal: card.goal,
    hook_text: card.hook_text,
    status: card.status,
    plan_version: card.plan_version ?? 0,
    locked: card.locked ?? false,
    source_decision_id: card.source_decision_id,
  }));
}

export interface ChapterWorkspaceLoadResult {
  storyMap: StoryMap;
  activeCard: ChapterCard | null;
  serverDraft: ChapterDraft | null;
  draftRevisions: ChapterDraftRevisionSummary[];
  draftRevisionsTotal: number;
  contract: ChapterContract | null;
  alignment: AlignmentReport | null;
  versions: ChapterPlanVersion[];
  runs: PipelineRunRecord[];
}

export async function loadChapterWorkspaceData(
  projectId: string,
  chapter: number,
  isStale: () => boolean = () => false,
): Promise<ChapterWorkspaceLoadResult | null> {
  const [map, serverDraft, revisionList, serverContract, report, planVersions, runs] = await Promise.all([
    api.storyMap(projectId),
    optional(api.getChapterDraft(projectId, chapter)),
    optional(api.listChapterDraftRevisions(projectId, chapter, {
      limit: DRAFT_REVISIONS_PAGE_SIZE,
      offset: 0,
    })),
    optional(api.getChapterContract(projectId, chapter)),
    optional(api.getChapterAlignment(projectId, chapter)),
    optional(api.getChapterPlanVersions(projectId, chapter)),
    api.listPipelineRuns(projectId, CHAPTER_RUNS_LIMIT, chapter),
  ]);
  if (isStale()) return null;

  let activeCard: ChapterCard | null = null;
  if (serverContract == null) {
    const chapterCards = await optional(api.listChapterCards(projectId, chapter, chapter));
    if (isStale()) return null;
    activeCard = chapterCards?.find((item) => item.chapter === chapter) ?? null;
  }

  const storyMap = map.chapters.length > 0 || !activeCard
    ? map
    : { ...map, chapters: mapCards([activeCard]) };

  return {
    storyMap,
    activeCard,
    serverDraft,
    draftRevisions: revisionList?.revisions ?? [],
    draftRevisionsTotal: revisionList?.total ?? 0,
    contract: serverContract ?? fallbackContract(chapter, activeCard, storyMap),
    alignment: report,
    versions: planVersions ?? [],
    runs,
  };
}

export interface WritingWorkspaceMainBodyProps {
  chapter: number;
  loading: boolean;
  hasLoaded: boolean;
  loadError: string | null;
  actionError: string | null;
  onRetry: () => void;
  editor: JSX.Element;
  candidates: JSX.Element;
}

export function WritingWorkspaceMainBody({
  chapter,
  loading,
  hasLoaded,
  loadError,
  actionError,
  onRetry,
  editor,
  candidates,
}: WritingWorkspaceMainBodyProps): JSX.Element {
  const viewState = resolveWorkspaceViewState({ loading, hasLoaded, loadError });
  const inlineError = actionError ?? (hasLoaded ? loadError : null);

  if (viewState === 'loading') {
    return <LoadingStatus className="workspace-loading">正在铺开第 {chapter} 章稿纸…</LoadingStatus>;
  }

  if (viewState === 'error' && loadError) {
    return (
      <WorkspaceErrorState
        title={`第 ${chapter} 章暂时无法打开`}
        message={loadError}
        retrying={loading}
        onRetry={onRetry}
        showStudioLink
      />
    );
  }

  return (
    <>
      {inlineError && <div className="workspace-banner" role="alert">{inlineError}</div>}
      {editor}
      {candidates}
    </>
  );
}

export function buildWritingExportOptions(chapter: number): ExportMenuOption[] {
  return [
    { id: 'ch-md', label: `导出第 ${chapter} 章 (.md)`, detail: '当前章节 Markdown', params: { format: 'md', scope: 'chapter', chapter_no: chapter } },
    { id: 'ch-txt', label: `导出第 ${chapter} 章 (.txt)`, detail: '当前章节纯文本', params: { format: 'txt', scope: 'chapter', chapter_no: chapter } },
    { id: 'ch-docx', label: `导出第 ${chapter} 章 (.docx)`, detail: '当前章节 Word 文档', params: { format: 'docx', scope: 'chapter', chapter_no: chapter } },
    { id: 'book-md', label: '导出全书 + 世界观 (.md)', detail: '全部章节 + 世界观设定集', params: { format: 'md', scope: 'book', include_bible: true } },
    { id: 'book-txt', label: '导出全书纯文本 (.txt)', detail: '全部章节纯文本', params: { format: 'txt', scope: 'book' } },
    { id: 'book-docx', label: '导出全书 + 世界观 (.docx)', detail: 'Word 文档（含分卷与附录）', params: { format: 'docx', scope: 'book', include_bible: true } },
    { id: 'book-epub', label: '导出全书电子书 (.epub)', detail: '电子书（含目录与世界观）', params: { format: 'epub', scope: 'book', include_bible: true } },
    { id: 'bible-md', label: '导出世界观 (.md)', detail: '仅导出已确认设定', params: { format: 'md', scope: 'bible' } },
  ];
}

export interface PrepareWritingExportArgs {
  dirty: boolean;
  latestText: string;
  lastSyncedText: string;
  autosaveConflict: boolean;
  generating: boolean;
  awaitingGenerationSettlement: boolean;
  selecting: number | null;
  saving: boolean;
  restoringRevision?: boolean;
  flushSave: () => Promise<boolean>;
  setActionError: (updater: string | null | ((existing: string | null) => string | null)) => void;
}

export async function prepareWritingExport({
  dirty,
  latestText,
  lastSyncedText,
  autosaveConflict,
  generating,
  awaitingGenerationSettlement,
  selecting,
  saving,
  restoringRevision = false,
  flushSave,
  setActionError,
}: PrepareWritingExportArgs): Promise<boolean> {
  if (generating || awaitingGenerationSettlement || selecting != null) {
    setActionError('正在生成或确认章节正文，请等待完成后再导出。');
    return false;
  }
  if (restoringRevision) {
    setActionError('正在恢复历史修订，请等待完成后再导出。');
    return false;
  }
  if (autosaveConflict) {
    setActionError('当前章节存在版本冲突，请先核对并手动保存正文后再导出。');
    return false;
  }
  if (saving) {
    setActionError('正在保存当前章节，请等待保存完成后再导出。');
    return false;
  }

  const hasUnsavedChanges = dirty || latestText !== lastSyncedText;
  if (hasUnsavedChanges) {
    if (!latestText.trim()) {
      setActionError('当前章节正文仅含空白，无法自动保存；请先恢复内容或保存后再导出。');
      return false;
    }
    const saved = await flushSave();
    if (!saved) {
      setActionError((existing) => existing ?? '保存未完成或期间检测到新修改，已取消导出，请重试。');
      return false;
    }
  }

  setActionError(null);
  return true;
}

export function WritingWorkspaceMainRegion(props: WritingWorkspaceMainBodyProps): JSX.Element {
  return (
    <main id="main-content" tabIndex={-1} className="writing-center">
      <WritingWorkspaceMainBody {...props} />
    </main>
  );
}

export default function WritingWorkspacePage(): JSX.Element {
  const { project, focusMode, toggleFocusMode } = useWorkspaceOutlet();
  const { chapter: chapterParam = '1' } = useParams();
  const navigate = useNavigate();
  const location = useLocation();
  const chapter = Math.max(1, Number.parseInt(chapterParam, 10) || 1);
  useDocumentTitle(`写作台 · 第 ${chapter} 章 · ${project.name} · zi`);
  const chapterKey = `${project.project_id}:${chapter}`;
  const editorRef = useRef<HTMLTextAreaElement>(null);
  const generationAbortRef = useRef<AbortController | null>(null);
  const knownRunIdsRef = useRef<Set<string>>(new Set());
  const generationBaselineRunIdsRef = useRef<Set<string>>(new Set());
  const generationReconcileTokenRef = useRef(0);
  const generationReconcileRef = useRef<GenerationReconcile | null>(null);
  const loadRequestIdRef = useRef(0);
  const currentDraftRef = useRef<ChapterDraft | null>(null);
  const fullDetailInFlightRef = useRef<string | null>(null);

  const [storyMap, setStoryMap] = useState<StoryMap>(EMPTY_MAP);
  const [activeCard, setActiveCard] = useState<ChapterCard | null>(null);
  const [contract, setContract] = useState<ChapterContract | null>(null);
  const [alignment, setAlignment] = useState<AlignmentReport | null>(null);
  const [versions, setVersions] = useState<ChapterPlanVersion[]>([]);
  const [draftRevisions, setDraftRevisions] = useState<ChapterDraftRevisionSummary[]>([]);
  const [draftRevisionsTotal, setDraftRevisionsTotal] = useState(0);
  const [loadingMoreRevisions, setLoadingMoreRevisions] = useState(false);
  const [previewRevision, setPreviewRevision] = useState<ChapterDraftRevisionSummary | null>(null);
  const [restoringRevision, setRestoringRevision] = useState(false);
  const [draft, setDraft] = useState<ChapterDraft | null>(null);
  const [externalTextSync, setExternalTextSync] = useState<{ text: string; version: number }>({
    text: '',
    version: 0,
  });
  const [hasNonEmptyText, setHasNonEmptyText] = useState(false);
  const [dirty, setDirty] = useState(false);
  const [loadedKey, setLoadedKey] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [saveMessage, setSaveMessage] = useState(INITIAL_WRITING_SAVE_MESSAGE);
  const [autosaveState, setAutosaveState] = useState<AutosaveState>('idle');
  const [autosaveConflict, setAutosaveConflict] = useState(false);
  const [pendingBackup, setPendingBackup] = useState<LocalDraftBackup | null>(null);
  const hasLoaded = loadedKey === chapterKey;
  const [generating, setGenerating] = useState(false);
  const [awaitingGenerationSettlement, setAwaitingGenerationSettlement] = useState(false);
  const [generationFinished, setGenerationFinished] = useState(false);
  const [generationStages, setGenerationStages] = useState<SSEStageEvent[]>([]);
  const [generationError, setGenerationError] = useState<string | null>(null);
  const [runDetail, setRunDetail] = useState<PipelineRunDetail | null>(null);
  const [candidatesHistorical, setCandidatesHistorical] = useState(false);
  const [selecting, setSelecting] = useState<number | null>(null);
  const [inspectorTab, setInspectorTab] = useState<'contract' | 'alignment'>('contract');
  const [replanOpen, setReplanOpen] = useState(false);
  const [passageOpen, setPassageOpen] = useState(false);
  const [targetWords, setTargetWords] = useState<number | null>(null);
  const [manuscriptSearchOpen, setManuscriptSearchOpen] = useState(false);
  const [manuscriptSearchInitialQuery, setManuscriptSearchInitialQuery] = useState('');
  const [pendingMatchTarget, setPendingMatchTarget] = useState<ManuscriptMatchTarget | null>(null);
  const stayButtonRef = useRef<HTMLButtonElement | null>(null);
  const autosaveTimerRef = useRef<number | null>(null);
  const lastSyncedTextRef = useRef('');
  const latestTextRef = useRef('');
  const revisionIdRef = useRef<string | null>(null);
  const savingRef = useRef(false);
  const restoringRevisionRef = useRef(false);
  const autosaveConflictRef = useRef(false);
  const unmountedRef = useRef(false);
  const debouncedBackupRef = useRef<DebouncedDraftBackupController | null>(null);
  if (debouncedBackupRef.current == null) {
    debouncedBackupRef.current = createDebouncedDraftBackup();
  }
  const chapterKeyRef = useRef(`${project.project_id}:${chapter}`);
  const saveRef = useRef<(options?: { manual?: boolean }) => Promise<boolean>>(async () => false);

  chapterKeyRef.current = `${project.project_id}:${chapter}`;
  revisionIdRef.current = draft?.revision_id ?? null;
  autosaveConflictRef.current = autosaveConflict;

  const syncEditorText = useCallback((nextText: string): void => {
    latestTextRef.current = nextText;
    setHasNonEmptyText(nextText.trim().length > 0);
    setExternalTextSync((prev) => ({ text: nextText, version: prev.version + 1 }));
  }, []);

  const clearChapterDraftBackup = useCallback((projectId: string, chapterNo: number): void => {
    debouncedBackupRef.current?.cancel(projectId, chapterNo);
    clearDraftBackup(projectId, chapterNo);
  }, []);

  const flushPendingDraftBackup = useCallback((): void => {
    debouncedBackupRef.current?.flush();
  }, []);

  const clearAutosaveTimer = useCallback((): void => {
    if (autosaveTimerRef.current != null) {
      window.clearTimeout(autosaveTimerRef.current);
      autosaveTimerRef.current = null;
    }
  }, []);

  const scheduleAutosave = useCallback((): void => {
    clearAutosaveTimer();
    autosaveTimerRef.current = window.setTimeout(() => {
      autosaveTimerRef.current = null;
      void saveRef.current({ manual: false });
    }, AUTOSAVE_DEBOUNCE_MS);
  }, [clearAutosaveTimer]);

  const load = useCallback(async (): Promise<boolean> => {
    clearAutosaveTimer();
    const requestId = loadRequestIdRef.current + 1;
    loadRequestIdRef.current = requestId;
    fullDetailInFlightRef.current = null;
    setLoading(true);
    setRunDetail(null);
    setPreviewRevision(null);
    setAutosaveConflict(false);
    setPendingBackup(null);
    try {
      const data = await loadChapterWorkspaceData(
        project.project_id,
        chapter,
        () => loadRequestIdRef.current !== requestId,
      );
      if (!data) return false;
      const {
        storyMap: mapWithChapters,
        activeCard: resolvedCard,
        serverDraft,
        draftRevisions: loadedDraftRevisions,
        draftRevisionsTotal: loadedDraftRevisionsTotal,
        contract: resolvedContract,
        alignment: report,
        versions: planVersions,
        runs,
      } = data;
      knownRunIdsRef.current = new Set(runs.map((run) => run.run_id));

      const activeRun = runs.find((run) => (
        run.chapter === chapter && !isTerminalRunStatus(run.status)
      ));
      // A persisted non-terminal run means a previous page/SSE session ended
      // before the backend did. Recover fail-closed and follow that exact run;
      // the shared token ensures this replaces, rather than duplicates, any
      // older stop/recovery poller.
      if (activeRun && generationAbortRef.current == null) {
        const token = generationReconcileTokenRef.current + 1;
        generationReconcileTokenRef.current = token;
        const baselineRunIds = new Set(runs.map((run) => run.run_id));
        baselineRunIds.delete(activeRun.run_id);
        setAwaitingGenerationSettlement(true);
        setGenerationFinished(false);
        setSaveMessage('已恢复后台生成对账；本章暂不可重复运行');
        setGenerationError('检测到刷新前尚未结束的后台任务，正在持续核对结果。');
        void generationReconcileRef.current?.(
          token,
          baselineRunIds,
          'recovered',
          activeRun.run_id,
        );
      }

      let recoveredDraft = serverDraft;
      const latestRun = runs.find((run) => run.chapter === chapter && run.status === 'completed');
      const shouldDeferRunDetail = Boolean(latestRun && recoveredDraft?.draft_text);
      if (latestRun && !shouldDeferRunDetail) {
        const detail = await api.getPipelineRun(project.project_id, latestRun.run_id, {
          includeDraftText: true,
          candidateExcerptChars: CANDIDATE_EXCERPT_CHARS,
        });
        if (loadRequestIdRef.current !== requestId) return false;
        if (!recoveredDraft?.draft_text && detail.draft_text) {
          recoveredDraft = {
            chapter,
            draft_text: detail.draft_text,
            word_count: detail.word_count,
            sha256: detail.draft_sha256,
          };
        }
        setRunDetail(detail);
        setCandidatesHistorical(isRunDetailHistorical(recoveredDraft, detail));
      } else {
        setCandidatesHistorical(false);
      }

      const serverText = recoveredDraft?.draft_text ?? '';
      const localBackup = readDraftBackup(project.project_id, chapter);
      if (localBackup && localBackup.text.trim().length > 0 && localBackup.text !== serverText) {
        setPendingBackup(localBackup);
      } else {
        if (localBackup && localBackup.text === serverText) {
          clearChapterDraftBackup(project.project_id, chapter);
        }
        setPendingBackup(null);
      }
      currentDraftRef.current = recoveredDraft;
      setStoryMap(mapWithChapters);
      setActiveCard(resolvedCard);
      setDraft(recoveredDraft);
      revisionIdRef.current = recoveredDraft?.revision_id ?? null;
      lastSyncedTextRef.current = serverText;
      syncEditorText(serverText);
      setContract(resolvedContract);
      setAlignment(report);
      setVersions(planVersions);
      setDraftRevisions(loadedDraftRevisions);
      setDraftRevisionsTotal(loadedDraftRevisionsTotal);
      setDirty(false);
      setAutosaveState(recoveredDraft?.revision_id ? 'saved' : 'idle');
      setLoadError(null);
      setLoadedKey(chapterKey);
      setSaveMessage(
        activeRun
          ? '已恢复后台生成对账；本章暂不可重复运行'
          : recoveredDraft?.revision_id
            ? '正文已与服务端同步'
            : recoveredDraft?.draft_text
              ? '已恢复旧稿；继续编辑并停顿 2 秒后将建立可编辑修订'
              : '空白章节已解锁，可直接写作，停顿 2 秒后自动保存',
      );

      if (latestRun && shouldDeferRunDetail) {
        void api.getPipelineRun(project.project_id, latestRun.run_id, {
          includeDraftText: false,
          candidateExcerptChars: CANDIDATE_EXCERPT_CHARS,
        }).then((detail) => {
          if (loadRequestIdRef.current !== requestId) return;
          setRunDetail(detail);
          setCandidatesHistorical(isRunDetailHistorical(currentDraftRef.current, detail));
        }).catch(() => {
          // Keep the chapter editor interactive if optional candidate metadata fails.
        });
      }
      return true;
    } catch (err) {
      if (loadRequestIdRef.current !== requestId) return false;
      setLoadError(errorMessage(err, '写作工作区加载失败，请稍后重试。'));
      setSaveMessage(FAILED_WRITING_SAVE_MESSAGE);
      return false;
    } finally {
      if (loadRequestIdRef.current === requestId) {
        setLoading(false);
      }
    }
  }, [chapter, chapterKey, clearAutosaveTimer, clearChapterDraftBackup, project.project_id, syncEditorText]);

  useEffect(() => {
    setLoadError(null);
    setActionError(null);
    setSaveMessage(INITIAL_WRITING_SAVE_MESSAGE);
    void load();
  }, [load]);

  useEffect(() => {
    let cancelled = false;
    setTargetWords(null);
    void api.getWritingProfile(project.project_id)
      .then((profile) => {
        if (!cancelled) {
          setTargetWords(resolveTargetWords(profile));
        }
      })
      .catch(() => {
        if (!cancelled) {
          setTargetWords(null);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [project.project_id]);

  useEffect(() => {
    const handleKeyDown = (event: KeyboardEvent): void => {
      if (!isFocusModeShortcut(event)) return;
      event.preventDefault();
      toggleFocusMode();
    };
    window.addEventListener('keydown', handleKeyDown);
    return () => {
      window.removeEventListener('keydown', handleKeyDown);
    };
  }, [toggleFocusMode]);

  useEffect(() => {
    if (
      generating
      || awaitingGenerationSettlement
      || selecting != null
      || restoringRevision
      || autosaveConflict
      || loading
    ) {
      clearAutosaveTimer();
    }
  }, [
    awaitingGenerationSettlement,
    autosaveConflict,
    clearAutosaveTimer,
    generating,
    loading,
    restoringRevision,
    selecting,
  ]);

  useEffect(() => {
    if (location.hash === '#proofread' || location.hash === '#continue') {
      setInspectorTab('alignment');
    }
  }, [location.hash]);

  useEffect(() => () => {
    flushPendingDraftBackup();
  }, [chapterKey, flushPendingDraftBackup]);

  useEffect(() => {
    const handlePageHide = (): void => {
      flushPendingDraftBackup();
    };
    window.addEventListener('pagehide', handlePageHide);
    return () => {
      window.removeEventListener('pagehide', handlePageHide);
    };
  }, [flushPendingDraftBackup]);

  useEffect(() => {
    unmountedRef.current = false;
    return () => {
      unmountedRef.current = true;
      flushPendingDraftBackup();
      clearAutosaveTimer();
      loadRequestIdRef.current += 1;
      generationReconcileTokenRef.current += 1;
      generationAbortRef.current?.abort();
    };
  }, [clearAutosaveTimer, flushPendingDraftBackup]);

  const refreshDraftRevisions = useCallback(async (): Promise<void> => {
    const requestChapterKey = chapterKeyRef.current;
    try {
      const list = await optional(api.listChapterDraftRevisions(project.project_id, chapter, {
        limit: DRAFT_REVISIONS_PAGE_SIZE,
        offset: 0,
      }));
      if (chapterKeyRef.current !== requestChapterKey || !list) return;
      setDraftRevisions(list.revisions);
      setDraftRevisionsTotal(list.total);
    } catch {
      // Keep the editor responsive if history refresh fails.
    }
  }, [chapter, project.project_id]);

  const loadMoreDraftRevisions = useCallback(async (): Promise<void> => {
    if (loadingMoreRevisions) return;
    const requestChapterKey = chapterKeyRef.current;
    setLoadingMoreRevisions(true);
    try {
      const list = await optional(api.listChapterDraftRevisions(project.project_id, chapter, {
        limit: DRAFT_REVISIONS_PAGE_SIZE,
        offset: draftRevisions.length,
      }));
      if (chapterKeyRef.current !== requestChapterKey || !list) return;
      setDraftRevisionsTotal(list.total);
      setDraftRevisions((previous) => {
        const seen = new Set(previous.map((item) => item.revision_id));
        const next = list.revisions.filter((item) => !seen.has(item.revision_id));
        return [...previous, ...next];
      });
    } catch {
      // Keep existing loaded timeline intact on pagination failure.
    } finally {
      if (chapterKeyRef.current === requestChapterKey) {
        setLoadingMoreRevisions(false);
      }
    }
  }, [chapter, draftRevisions.length, loadingMoreRevisions, project.project_id]);

  const syncLatestDraft = useCallback(async (fallbackText = ''): Promise<ChapterDraft> => {
    clearAutosaveTimer();
    const latest = await api.getChapterDraft(project.project_id, chapter);
    const nextText = latest.draft_text || fallbackText;
    currentDraftRef.current = latest;
    setDraft(latest);
    revisionIdRef.current = latest.revision_id ?? null;
    lastSyncedTextRef.current = nextText;
    syncEditorText(nextText);
    setDirty(false);
    setAutosaveConflict(false);
    setPendingBackup(null);
    clearChapterDraftBackup(project.project_id, chapter);
    setAutosaveState(latest.revision_id ? 'saved' : 'idle');
    setSaveMessage(
      latest.revision_id
        ? `已同步修订 ${latest.revision_round ?? ''}`.trim()
        : '正文已落盘，但服务端尚未返回可编辑修订版本',
    );
    void refreshDraftRevisions();
    return latest;
  }, [chapter, clearAutosaveTimer, clearChapterDraftBackup, project.project_id, refreshDraftRevisions, syncEditorText]);

  const revisionId = draft?.revision_id ?? null;
  const workspaceSearch = new URLSearchParams(location.search).get('session') ? location.search : '';
  const navigationUnsafe = (
    dirty
    || generating
    || awaitingGenerationSettlement
    || selecting != null
    || restoringRevision
  );
  const shouldBlockNavigation = useCallback<BlockerFunction>(({ currentLocation, nextLocation }) => {
    const sameDocument = currentLocation.pathname === nextLocation.pathname
      && currentLocation.search === nextLocation.search;
    return navigationUnsafe && !sameDocument;
  }, [navigationUnsafe]);
  const blocker = useBlocker(shouldBlockNavigation);

  useBeforeUnload(useCallback((event) => {
    flushPendingDraftBackup();
    if (!navigationUnsafe) return;
    event.preventDefault();
    event.returnValue = '';
  }, [flushPendingDraftBackup, navigationUnsafe]));

  const navigateToStage = useCallback((hash: '' | '#candidates' | '#proofread' | '#continue'): void => {
    navigate({ pathname: location.pathname, search: location.search, hash }, { replace: true });
  }, [location.pathname, location.search, navigate]);

  const save = useCallback(async ({ manual = false }: { manual?: boolean } = {}): Promise<boolean> => {
    clearAutosaveTimer();
    if (savingRef.current || restoringRevisionRef.current) return false;
    if (generating || awaitingGenerationSettlement || selecting != null || loading) return false;
    if (!manual && autosaveConflict) return false;

    const textToSave = latestTextRef.current;
    if (!textToSave.trim()) {
      return textToSave === lastSyncedTextRef.current && !autosaveConflict;
    }
    if (textToSave === lastSyncedTextRef.current) {
      setDirty(false);
      clearChapterDraftBackup(project.project_id, chapter);
      setAutosaveState(revisionIdRef.current ? 'saved' : 'idle');
      setSaveMessage(revisionIdRef.current ? '正文已与服务端同步' : '空白章节已解锁，可直接写作，停顿 2 秒后自动保存');
      return !autosaveConflict;
    }

    const requestChapterKey = chapterKeyRef.current;
    savingRef.current = true;
    setSaving(true);
    setAutosaveState('saving');
    setActionError(null);
    setSaveMessage(manual ? '正在保存修订…' : '正在自动保存到服务端…');
    try {
      const saved = await api.updateChapterDraft(project.project_id, chapter, {
        draft_text: textToSave,
        base_revision_id: revisionIdRef.current,
      });
      if (chapterKeyRef.current !== requestChapterKey) return false;
      currentDraftRef.current = saved;
      setDraft(saved);
      revisionIdRef.current = saved.revision_id ?? null;
      lastSyncedTextRef.current = saved.draft_text;
      setAutosaveConflict(false);
      setPendingBackup(null);
      setCandidatesHistorical(isRunDetailHistorical(saved, runDetail, true));

      const synced = latestTextRef.current === saved.draft_text;
      if (synced) {
        syncEditorText(saved.draft_text);
        setDirty(false);
        clearChapterDraftBackup(project.project_id, chapter);
        setAutosaveState('saved');
        setSaveMessage(
          saved.revision_round == null
            ? '正文修订已保存'
            : manual
              ? `第 ${saved.revision_round} 次修订已保存`
              : `第 ${saved.revision_round} 次修订已自动同步`,
        );
      } else {
        setDirty(true);
        debouncedBackupRef.current?.cancel(project.project_id, chapter);
        const backedUp = writeDraftBackup(project.project_id, chapter, {
          text: latestTextRef.current,
          updatedAt: new Date().toISOString(),
          baseRevisionId: saved.revision_id ?? null,
        });
        setAutosaveState('dirty');
        setSaveMessage(
          backedUp
            ? '已保存前序改动；最新输入已写入本地备份，停顿 2 秒后继续自动保存…'
            : '已保存前序改动；最新输入将在停顿 2 秒后继续自动保存…',
        );
        if (latestTextRef.current.trim()) {
          scheduleAutosave();
        }
      }
      const [nextAlignment, nextVersions, nextRevisions] = await Promise.all([
        optional(api.getChapterAlignment(project.project_id, chapter)),
        optional(api.getChapterPlanVersions(project.project_id, chapter)),
        optional(api.listChapterDraftRevisions(project.project_id, chapter, {
          limit: DRAFT_REVISIONS_PAGE_SIZE,
          offset: 0,
        })),
      ]);
      if (chapterKeyRef.current !== requestChapterKey) return false;
      setAlignment(nextAlignment);
      setVersions(nextVersions ?? []);
      if (nextRevisions) {
        setDraftRevisions(nextRevisions.revisions);
        setDraftRevisionsTotal(nextRevisions.total);
      }
      return synced && latestTextRef.current === saved.draft_text;
    } catch (saveError) {
      if (chapterKeyRef.current !== requestChapterKey) return false;
      debouncedBackupRef.current?.cancel(project.project_id, chapter);
      const backedUp = writeDraftBackup(project.project_id, chapter, {
        text: latestTextRef.current,
        updatedAt: new Date().toISOString(),
        baseRevisionId: revisionIdRef.current,
      });
      let hint = saveError instanceof ApiError && saveError.status === 404
        ? '正文保存接口尚未启用；生成流水线仍可落盘正文。'
        : errorMessage(saveError, '正文保存失败');
      if (saveError instanceof ApiError && saveError.status === 409) {
        setAutosaveConflict(true);
        setAutosaveState('conflict');
        clearAutosaveTimer();
        hint = '服务端已产生更新的正文修订，自动保存已暂停。当前修改仍保留在编辑器中，请核对后手动保存。';
        try {
          const latest = await api.getChapterDraft(project.project_id, chapter);
          if (chapterKeyRef.current === requestChapterKey) {
            currentDraftRef.current = latest;
            setDraft(latest);
            revisionIdRef.current = latest.revision_id ?? null;
            lastSyncedTextRef.current = latest.draft_text;
            void refreshDraftRevisions();
          }
        } catch {
          if (chapterKeyRef.current === requestChapterKey) {
            currentDraftRef.current = null;
            setDraft(null);
            revisionIdRef.current = null;
            hint += ' 最新修订版本同步失败，请刷新页面。';
          }
        }
        setActionError(hint);
        setSaveMessage('版本冲突：自动保存已暂停，本地正文已保留');
      } else {
        setAutosaveState(backedUp ? 'offline_backup' : 'dirty');
        setActionError(hint);
        setSaveMessage(
          backedUp
            ? '服务端保存失败，已保留本地离线备份'
            : '保存失败，正文仍保留在当前页面',
        );
      }
      return false;
    } finally {
      savingRef.current = false;
      setSaving(false);
    }
  }, [
    awaitingGenerationSettlement,
    autosaveConflict,
    chapter,
    clearAutosaveTimer,
    clearChapterDraftBackup,
    generating,
    loading,
    project.project_id,
    refreshDraftRevisions,
    runDetail,
    scheduleAutosave,
    selecting,
    syncEditorText,
  ]);

  saveRef.current = save;

  const handleBeforeExport = useCallback(async (): Promise<boolean> => prepareWritingExport({
    dirty,
    latestText: latestTextRef.current,
    lastSyncedText: lastSyncedTextRef.current,
    autosaveConflict,
    generating,
    awaitingGenerationSettlement,
    selecting,
    saving: saving || savingRef.current,
    restoringRevision: restoringRevision || restoringRevisionRef.current,
    flushSave: () => save({ manual: true }),
    setActionError,
  }), [
    autosaveConflict,
    awaitingGenerationSettlement,
    dirty,
    generating,
    restoringRevision,
    save,
    saving,
    selecting,
  ]);

  const handleTextChange = useCallback((value: string): void => {
    latestTextRef.current = value;
    const nonEmpty = value.trim().length > 0;
    setHasNonEmptyText(nonEmpty);
    setPendingBackup((prev) => (prev ? null : prev));

    if (value === lastSyncedTextRef.current && !autosaveConflict) {
      clearAutosaveTimer();
      setDirty(false);
      clearChapterDraftBackup(project.project_id, chapter);
      setAutosaveState(revisionIdRef.current ? 'saved' : 'idle');
      setSaveMessage(
        revisionIdRef.current
          ? '正文已与服务端同步'
          : '空白章节已解锁，可直接写作，停顿 2 秒后自动保存',
      );
      return;
    }

    setDirty(true);
    const backupPayload: LocalDraftBackup = {
      text: value,
      updatedAt: new Date().toISOString(),
      baseRevisionId: revisionIdRef.current,
    };

    if (autosaveConflict) {
      clearAutosaveTimer();
      debouncedBackupRef.current?.cancel(project.project_id, chapter);
      writeDraftBackup(project.project_id, chapter, backupPayload);
      setAutosaveState('conflict');
      setSaveMessage(
        !nonEmpty
          ? '正文仅含空白，暂不自动保存'
          : '版本冲突：自动保存已暂停，本地正文已更新备份',
      );
      return;
    }

    const scheduledKey = `${project.project_id}:${chapter}`;
    debouncedBackupRef.current?.schedule(
      project.project_id,
      chapter,
      backupPayload,
      (backedUp) => {
        if (
          unmountedRef.current
          || chapterKeyRef.current !== scheduledKey
          || !latestTextRef.current.trim()
          || latestTextRef.current === lastSyncedTextRef.current
          || savingRef.current
          || autosaveConflictRef.current
        ) {
          return;
        }
        setSaveMessage(
          backedUp
            ? '已写入本地备份，停顿 2 秒后自动保存…'
            : '有未保存修改，停顿 2 秒后自动保存…',
        );
      },
    );

    if (!nonEmpty) {
      clearAutosaveTimer();
      setAutosaveState('dirty');
      setSaveMessage('正文仅含空白，暂不自动保存');
      return;
    }

    setAutosaveState('dirty');
    setSaveMessage((prev) => (
      prev === '已写入本地备份，停顿 2 秒后自动保存…'
        ? prev
        : '有未保存修改，停顿 2 秒后自动保存…'
    ));
    if (!generating && !awaitingGenerationSettlement && selecting == null && !restoringRevision) {
      scheduleAutosave();
    }
  }, [
    awaitingGenerationSettlement,
    autosaveConflict,
    chapter,
    clearAutosaveTimer,
    clearChapterDraftBackup,
    generating,
    project.project_id,
    restoringRevision,
    scheduleAutosave,
    selecting,
  ]);

  const handleRestoreDraftRevision = useCallback(async (
    target: ChapterDraftRevisionSummary,
  ): Promise<void> => {
    if (
      generating
      || awaitingGenerationSettlement
      || selecting != null
      || restoringRevisionRef.current
    ) {
      return;
    }
    clearAutosaveTimer();
    const requestChapterKey = chapterKeyRef.current;
    restoringRevisionRef.current = true;
    setRestoringRevision(true);
    setActionError(null);
    setSaveMessage(`正在恢复第 ${target.revision_round} 次修订…`);
    try {
      const restored = await api.restoreChapterDraftRevision(
        project.project_id,
        chapter,
        target.revision_id,
        { base_revision_id: revisionIdRef.current },
      );
      if (chapterKeyRef.current !== requestChapterKey) return;
      currentDraftRef.current = restored;
      setDraft(restored);
      revisionIdRef.current = restored.revision_id ?? null;
      lastSyncedTextRef.current = restored.draft_text;
      syncEditorText(restored.draft_text);
      setDirty(false);
      setAutosaveConflict(false);
      setPendingBackup(null);
      clearChapterDraftBackup(project.project_id, chapter);
      setAutosaveState('saved');
      setCandidatesHistorical(isRunDetailHistorical(restored, runDetail, true));
      setSaveMessage(
        restored.revision_round == null
          ? `已恢复第 ${target.revision_round} 次修订`
          : `已恢复第 ${target.revision_round} 次修订，当前为第 ${restored.revision_round} 次修订`,
      );
      setPreviewRevision(null);

      const [nextAlignment, nextVersions, nextRevisions] = await Promise.all([
        optional(api.getChapterAlignment(project.project_id, chapter)),
        optional(api.getChapterPlanVersions(project.project_id, chapter)),
        optional(api.listChapterDraftRevisions(project.project_id, chapter, {
          limit: DRAFT_REVISIONS_PAGE_SIZE,
          offset: 0,
        })),
      ]);
      if (chapterKeyRef.current !== requestChapterKey) return;
      setAlignment(nextAlignment);
      setVersions(nextVersions ?? []);
      if (nextRevisions) {
        setDraftRevisions(nextRevisions.revisions);
        setDraftRevisionsTotal(nextRevisions.total);
      }
    } catch (restoreError) {
      if (chapterKeyRef.current !== requestChapterKey) return;
      if (restoreError instanceof ApiError && restoreError.status === 409) {
        flushPendingDraftBackup();
        setAutosaveConflict(true);
        setAutosaveState('conflict');
        try {
          const latest = await api.getChapterDraft(project.project_id, chapter);
          if (chapterKeyRef.current === requestChapterKey) {
            currentDraftRef.current = latest;
            setDraft(latest);
            revisionIdRef.current = latest.revision_id ?? null;
            lastSyncedTextRef.current = latest.draft_text;
            void refreshDraftRevisions();
          }
        } catch {
          // Preserve conflict message even if refresh fails.
        }
      }
      throw restoreError;
    } finally {
      restoringRevisionRef.current = false;
      setRestoringRevision(false);
    }
  }, [
    awaitingGenerationSettlement,
    chapter,
    clearAutosaveTimer,
    clearChapterDraftBackup,
    flushPendingDraftBackup,
    generating,
    project.project_id,
    refreshDraftRevisions,
    runDetail,
    selecting,
    syncEditorText,
  ]);

  const restoreLocalBackup = useCallback((): void => {
    if (!pendingBackup) return;
    const restoredText = pendingBackup.text;
    setPendingBackup(null);
    syncEditorText(restoredText);
    setDirty(true);
    setActionError(null);
    setAutosaveState('dirty');
    setSaveMessage('已恢复本地草稿，停顿 2 秒后自动保存到服务端…');
    if (restoredText.trim() && !autosaveConflict && !generating && !awaitingGenerationSettlement && selecting == null) {
      scheduleAutosave();
    }
  }, [
    awaitingGenerationSettlement,
    autosaveConflict,
    generating,
    pendingBackup,
    scheduleAutosave,
    selecting,
    syncEditorText,
  ]);

  const discardLocalBackup = useCallback((): void => {
    clearChapterDraftBackup(project.project_id, chapter);
    setPendingBackup(null);
    setSaveMessage(
      revisionIdRef.current
        ? '已忽略本地备份，当前显示服务端正文'
        : '已忽略本地备份，可直接开始写作',
    );
  }, [chapter, clearChapterDraftBackup, project.project_id]);

  const reconcileGeneration = useCallback<GenerationReconcile>(async (
    token: number,
    baselineRunIds: Set<string>,
    source: GenerationReconcileSource,
    targetRunId?: string,
  ): Promise<void> => {
    let sawBackendRun = targetRunId != null;
    let attempt = 0;
    while (generationReconcileTokenRef.current === token) {
      await wait(1500);
      if (generationReconcileTokenRef.current !== token) return;
      try {
        const runs = await api.listPipelineRuns(project.project_id, CHAPTER_RUNS_LIMIT, chapter);
        const newRun = targetRunId
          ? runs.find((run) => run.chapter === chapter && run.run_id === targetRunId)
          : runs.find((run) => run.chapter === chapter && !baselineRunIds.has(run.run_id));
        if (newRun) {
          sawBackendRun = true;
          setSaveMessage(
            isTerminalRunStatus(newRun.status)
              ? '后台生成已结束，正在同步本章…'
              : source === 'recovered'
                ? '刷新后已恢复对账；后台仍在生成，本章暂不可重复运行'
                : '页面已停止等待；后台仍在生成，本章暂不可重复运行',
          );
          if (isTerminalRunStatus(newRun.status)) {
            knownRunIdsRef.current = new Set(runs.map((run) => run.run_id));
            const synced = await load();
            if (generationReconcileTokenRef.current !== token) return;
            if (!synced) {
              setGenerationError('后台任务已结束，但最新结果同步失败；本章保持锁定并继续重试。');
              attempt += 1;
              continue;
            }
            setAwaitingGenerationSettlement(false);
            if (newRun.status.toLowerCase() === 'completed') {
              setGenerationFinished(true);
              setGenerationError(
                source === 'recovered'
                  ? '刷新前的后台任务已完成，最新结果已同步。'
                  : '已停止等待页面进度；后台任务随后完成，最新结果已同步。',
              );
              navigateToStage('#candidates');
            } else {
              setGenerationFinished(false);
              setGenerationError(`后台任务已结束（${sessionStatusLabel(newRun.status)}），当前正文未被新结果替换。`);
            }
            return;
          }
        } else if (!targetRunId && !sawBackendRun && attempt >= 3) {
          const synced = await load();
          if (generationReconcileTokenRef.current !== token) return;
          if (!synced) {
            setGenerationError('后台生成状态暂时无法核对，正在重试。');
            attempt += 1;
            continue;
          }
          setAwaitingGenerationSettlement(false);
          setGenerationFinished(false);
          setGenerationError('生成请求没有进入后台运行队列，可以重新尝试。');
          return;
        }
      } catch (reconcileError) {
        setGenerationError(errorMessage(reconcileError, '后台生成状态暂时无法核对，正在重试。'));
      }
      attempt += 1;
      if (attempt === 40) {
        setGenerationError('后台任务仍未返回终态。为避免重复生成，本章继续保持锁定，页面会持续核对。');
      }
    }
  }, [chapter, load, navigateToStage, project.project_id]);

  generationReconcileRef.current = reconcileGeneration;

  const generate = async (): Promise<void> => {
    if (dirty) {
      setGenerationError('请先保存当前正文修改，再生成新的候选稿。');
      return;
    }
    if (generating || awaitingGenerationSettlement || passageOpen) return;
    setGenerating(true);
    const abortController = new AbortController();
    generationAbortRef.current = abortController;
    generationBaselineRunIdsRef.current = new Set(knownRunIdsRef.current);
    generationReconcileTokenRef.current += 1;
    setGenerationFinished(false);
    setGenerationStages([]);
    setGenerationError(null);
    try {
      await api.runPipelineStream(
        project.project_id,
        {
          chapter_no: chapter,
          chapter_goal: contract?.goal ?? undefined,
          mode: 'human_gate',
          n_candidates: 3,
          quality_check: true,
        },
        {
          onStage: (stage) => setGenerationStages((previous) => [...previous, stage]),
          onDone: (done) => {
            if (done.error) {
              setGenerationFinished(false);
              setGenerationError(userFacingError(new Error(done.error), '生成失败，请稍后重试。'));
              return;
            }
            setGenerationFinished(true);
            // The pipeline has persisted a new revision. Invalidate the old
            // optimistic-lock token until the authoritative draft is fetched.
            setDraft(null);
            revisionIdRef.current = null;
            const generatedText = done.draft_text ?? '';
            lastSyncedTextRef.current = generatedText;
            syncEditorText(generatedText);
            setDirty(false);
            setPendingBackup(null);
            clearChapterDraftBackup(project.project_id, chapter);
            setSaveMessage('生成稿已落盘，正在同步最新修订版本…');
            if (done.alignment_report) setAlignment(done.alignment_report);
            const syncRun = async (): Promise<void> => {
              loadRequestIdRef.current += 1;
              try {
                let fallbackText = done.draft_text ?? '';
                if (done.run_id) {
                  const detail = await api.getPipelineRun(project.project_id, done.run_id, {
                    includeDraftText: !fallbackText,
                    candidateExcerptChars: CANDIDATE_EXCERPT_CHARS,
                  });
                  setRunDetail(detail);
                  knownRunIdsRef.current.add(done.run_id);
                  fallbackText = detail.draft_text || fallbackText;
                  if (detail.alignment_report) setAlignment(detail.alignment_report);
                }
                await syncLatestDraft(fallbackText);
                setCandidatesHistorical(false);
                navigateToStage('#candidates');
              } catch (syncError) {
                currentDraftRef.current = null;
                setDraft(null);
                setSaveMessage('生成稿已落盘，但最新修订版本同步失败；刷新后再编辑保存');
                setGenerationError(errorMessage(syncError, '生成完成，但正文修订同步失败'));
              }
            };
            void syncRun();
          },
          onError: (streamError) => {
            setGenerationFinished(false);
            setGenerationError(
              userFacingError(new Error(streamError.message || '生成失败'), '生成失败，请稍后重试。'),
            );
          },
        },
        abortController.signal,
      );
    } catch (generateError) {
      if (generateError instanceof DOMException && generateError.name === 'AbortError') {
        setGenerationFinished(false);
        setGenerationError('已停止等待页面进度；后台任务若已开始仍会继续，本章正在对账。');
      } else {
        setGenerationFinished(false);
        setGenerationError(errorMessage(generateError, '生成失败'));
      }
    } finally {
      generationAbortRef.current = null;
      setGenerating(false);
    }
  };

  const cancelGeneration = (): void => {
    if (!generationAbortRef.current || awaitingGenerationSettlement) return;
    const token = generationReconcileTokenRef.current + 1;
    generationReconcileTokenRef.current = token;
    setAwaitingGenerationSettlement(true);
    setSaveMessage('已停止等待页面进度；正在核对后台任务状态');
    generationAbortRef.current?.abort();
    void reconcileGeneration(
      token,
      new Set(generationBaselineRunIdsRef.current),
      'stopped',
    );
  };

  const selectCandidate = async (index: number): Promise<void> => {
    if (
      !runDetail
      || dirty
      || candidatesHistorical
      || generating
      || awaitingGenerationSettlement
      || selecting != null
    ) return;
    setSelecting(index);
    setGenerationError(null);
    try {
      const latestDraft = await api.getChapterDraft(project.project_id, chapter);
      if (latestDraft.revision_id !== revisionId) {
        setDraft(latestDraft);
        revisionIdRef.current = latestDraft.revision_id ?? null;
        lastSyncedTextRef.current = latestDraft.draft_text;
        syncEditorText(latestDraft.draft_text);
        setDirty(false);
        setPendingBackup(null);
        clearChapterDraftBackup(project.project_id, chapter);
        setAutosaveState(latestDraft.revision_id ? 'saved' : 'idle');
        setCandidatesHistorical(true);
        setSaveMessage('检测到更新的服务端修订；历史候选已切换为只读');
        throw new Error('服务端正文已更新，未采用旧候选。请先核对最新正文。');
      }
      const detail = await api.selectCandidate(project.project_id, runDetail.run_id, index);
      setRunDetail(detail);
      setCandidatesHistorical(false);
      setDraft(null);
      revisionIdRef.current = null;
      lastSyncedTextRef.current = detail.draft_text;
      syncEditorText(detail.draft_text);
      setDirty(false);
      setPendingBackup(null);
      clearChapterDraftBackup(project.project_id, chapter);
      setSaveMessage('人工选稿已落盘，正在同步最新修订版本…');
      try {
        await syncLatestDraft(detail.draft_text);
      } catch (syncError) {
        setDraft(null);
        setSaveMessage('选稿已落盘，但最新修订版本同步失败；刷新后再编辑保存');
        setGenerationError(errorMessage(syncError, '选稿成功，但正文修订同步失败'));
      }
      if (detail.alignment_report) {
        setAlignment(detail.alignment_report);
      } else {
        try {
          setAlignment(await optional(api.getChapterAlignment(project.project_id, chapter)));
        } catch (alignmentError) {
          setGenerationError(errorMessage(alignmentError, '选稿已落盘，但偏航报告同步失败'));
        }
      }
      setInspectorTab('alignment');
      navigateToStage('#proofread');
    } catch (selectError) {
      setGenerationError(errorMessage(selectError, '候选稿校验失败'));
    } finally {
      setSelecting(null);
    }
  };

  const ensureFullRunDetail = useCallback(async (): Promise<void> => {
    if (!runDetail) return;
    const needsFull = Boolean(
      runDetail.candidates_truncated
      || runDetail.candidates.some((candidate) => candidate.length > candidate.draft_text.length),
    );
    if (!needsFull) return;
    const targetRunId = runDetail.run_id;
    if (fullDetailInFlightRef.current === targetRunId) return;
    fullDetailInFlightRef.current = targetRunId;
    const requestId = loadRequestIdRef.current;
    try {
      const fullDetail = await api.getPipelineRun(project.project_id, targetRunId, {
        includeDraftText: false,
      });
      if (loadRequestIdRef.current !== requestId) return;
      setRunDetail((previous) => (
        previous?.run_id === targetRunId ? fullDetail : previous
      ));
    } catch {
      // Keep excerpt view interactive if full candidate expansion fails.
    } finally {
      if (fullDetailInFlightRef.current === targetRunId) {
        fullDetailInFlightRef.current = null;
      }
    }
  }, [project.project_id, runDetail]);

  const openManuscriptSearch = useCallback((): void => {
    const el = editorRef.current;
    if (el && el.selectionStart !== el.selectionEnd) {
      const selected = el.value.slice(el.selectionStart, el.selectionEnd).trim();
      if (selected && !selected.includes('\n') && selected.length <= 120) {
        setManuscriptSearchInitialQuery(selected);
      }
    }
    setManuscriptSearchOpen(true);
  }, []);

  const selectEditorRange = useCallback((startOffset: number, endOffset: number): void => {
    window.requestAnimationFrame(() => {
      const el = editorRef.current;
      if (!el) return;
      const maxLen = el.value.length;
      const clampedStart = Math.max(0, Math.min(startOffset, maxLen));
      const clampedEnd = Math.max(clampedStart, Math.min(endOffset, maxLen));
      el.focus();
      el.setSelectionRange(clampedStart, clampedEnd);
      if (el.scrollHeight > el.clientHeight && maxLen > 0) {
        const ratio = clampedStart / maxLen;
        el.scrollTop = Math.max(0, Math.floor(el.scrollHeight * ratio - el.clientHeight * 0.35));
      }
    });
  }, []);

  const handleJumpToMatch = useCallback((target: ManuscriptMatchTarget): void => {
    if (target.chapter === chapter) {
      selectEditorRange(target.startOffset, target.endOffset);
      return;
    }
    setPendingMatchTarget(target);
    navigate(`/studio/${encodeURIComponent(project.project_id)}/write/${target.chapter}${workspaceSearch}`);
  }, [chapter, navigate, project.project_id, selectEditorRange, workspaceSearch]);

  useEffect(() => {
    if (!pendingMatchTarget) return;
    if (loading || !hasLoaded || chapter !== pendingMatchTarget.chapter) return;
    const { startOffset, endOffset } = pendingMatchTarget;
    setPendingMatchTarget(null);
    selectEditorRange(startOffset, endOffset);
  }, [chapter, hasLoaded, loading, pendingMatchTarget, selectEditorRange]);

  useEffect(() => {
    const onWindowKeyDown = (event: KeyboardEvent): void => {
      if ((event.metaKey || event.ctrlKey) && event.shiftKey && event.key.toLowerCase() === 'f') {
        event.preventDefault();
        openManuscriptSearch();
      }
    };
    window.addEventListener('keydown', onWindowKeyDown);
    return () => window.removeEventListener('keydown', onWindowKeyDown);
  }, [openManuscriptSearch]);

  const handleReplaceCompleted = useCallback(async (result: DraftReplaceResponse): Promise<void> => {
    await load();
    setSaveMessage(
      `已完成批量替换：更新 ${result.affected_chapters} 章，共 ${result.total_replacements} 处`,
    );
  }, [load]);

  const card = activeCard?.chapter === chapter ? activeCard : null;
  const title = contract?.title || card?.title || `第 ${chapter} 章`;
  const candidateReadOnlyReason = generating
    ? '新候选生成中；上一轮候选仅供对照，完成前不可采用。'
    : awaitingGenerationSettlement
      ? '后台对账中；上一轮候选仅供对照，结果确认前不可采用。'
      : dirty
        ? '当前正文有未保存修改。保存或放弃修改后，才能采用候选稿。'
        : candidatesHistorical
          ? '这些候选来自较早的生成记录；当前正文已有更新修订，为避免覆盖只保留对照阅读。'
          : null;
  const restoreBlockedReason = generating
    ? '新候选生成中，完成前暂不可恢复历史修订。'
    : awaitingGenerationSettlement
      ? '后台生成仍在对账，结果确认前暂不可恢复历史修订。'
      : selecting != null
        ? '正在采用候选稿，请等待同步完成后再恢复。'
        : null;
  const canEdit = !generating && !awaitingGenerationSettlement && selecting == null && !restoringRevision;
  const canSave = canEdit && hasNonEmptyText;
  const canContinue = Boolean(
    revisionId
    && hasNonEmptyText
    && !dirty
    && !generating
    && !awaitingGenerationSettlement
    && selecting == null,
  );
  const exportOptions = useMemo(() => buildWritingExportOptions(chapter), [chapter]);

  return (
    <div className={`writing-workspace${focusMode ? ' is-focus-mode' : ''}`}>
      <StorySpine
        projectId={project.project_id}
        chapters={storyMap.chapters}
        volumes={storyMap.volumes}
        currentChapter={chapter}
        workspaceSearch={workspaceSearch}
      />

      <WritingWorkspaceMainRegion
        chapter={chapter}
        loading={loading}
        hasLoaded={hasLoaded}
        loadError={loadError}
        actionError={actionError}
        onRetry={() => { void load(); }}
        editor={(
          <DraftEditorBoundary
            projectId={project.project_id}
            baseRevisionId={revisionId}
            chapter={chapter}
            title={title}
            goal={contract?.goal ?? card?.goal}
            externalText={externalTextSync.text}
            externalTextVersion={externalTextSync.version}
            textareaRef={editorRef}
            dirty={dirty}
            canSave={canSave}
            saving={saving}
            saveMessage={saveMessage}
            autosaveState={autosaveState}
            pendingBackup={pendingBackup}
            onRestoreBackup={restoreLocalBackup}
            onDiscardBackup={discardLocalBackup}
            generating={generating}
            awaitingGenerationSettlement={awaitingGenerationSettlement}
            generationFinished={generationFinished}
            generationStages={generationStages}
            generationError={generationError}
            contentLanguage={project.content_language}
            onCancelGeneration={cancelGeneration}
            passageOpen={passageOpen}
            onPassageOpenChange={setPassageOpen}
            targetWords={targetWords}
            focusMode={focusMode}
            onToggleFocusMode={toggleFocusMode}
            canContinue={canContinue}
            canEdit={canEdit}
            onContinue={() => navigate(`/studio/${encodeURIComponent(project.project_id)}/write/${chapter + 1}${workspaceSearch}`)}
            onTextChange={handleTextChange}
            onSave={() => void save({ manual: true })}
            onGenerate={() => void generate()}
            onOpenManuscriptSearch={openManuscriptSearch}
            exportSlot={(
              <ExportMenu
                projectId={project.project_id}
                buttonLabel="导出"
                buttonClassName="desk-button secondary"
                align="right"
                onBeforeExport={handleBeforeExport}
                onSuccess={(filename) => {
                  setActionError(null);
                  setSaveMessage(`已开始下载：${filename}`);
                }}
                onError={(msg) => setActionError(msg)}
                options={exportOptions}
              />
            )}
          />
        )}
        candidates={(
          <CandidateProofs
            detail={runDetail}
            contentLanguage={project.content_language}
            selecting={selecting}
            readOnlyReason={candidateReadOnlyReason}
            onEnsureFullCandidates={ensureFullRunDetail}
            onSelect={(index) => void selectCandidate(index)}
          />
        )}
      />

      <aside className="chapter-inspector" id="proofread" aria-label="章节契约与偏航检查">
        <div className="inspector-tabs" aria-label="章节检查面板">
          <button
            type="button"
            aria-pressed={inspectorTab === 'contract'}
            className={inspectorTab === 'contract' ? 'active' : ''}
            onClick={() => {
              setInspectorTab('contract');
              navigateToStage('');
            }}
          >
            接下来 · 章节契约
          </button>
          <button
            type="button"
            aria-pressed={inspectorTab === 'alignment'}
            className={inspectorTab === 'alignment' ? 'active' : ''}
            onClick={() => {
              setInspectorTab('alignment');
              navigateToStage('#proofread');
            }}
          >
            已发生 · 偏航检查
            {alignment && <span>{Math.round(alignment.divergence_score * 100)}%</span>}
          </button>
        </div>
        <div className="inspector-scroll">
          {inspectorTab === 'contract' ? (
            <ContractInspector contract={contract} loading={loading} />
          ) : (
            <AlignmentReportPanel
              report={alignment}
              loading={loading}
              onRevise={() => {
                navigateToStage('');
                editorRef.current?.focus();
              }}
              onReplan={() => setReplanOpen(true)}
              onKeep={() => {
                setSaveMessage('校对完成：保持原计划，可以继续下一章');
                navigateToStage('#continue');
              }}
            />
          )}
          <DraftVersionTimeline
            revisions={draftRevisions}
            total={draftRevisionsTotal}
            contentLanguage={project.content_language}
            loadingMore={loadingMoreRevisions}
            onInspect={(revision) => setPreviewRevision(revision)}
            onLoadMore={() => void loadMoreDraftRevisions()}
          />
          <PlanVersionTimeline versions={versions} />
        </div>
      </aside>

      <DraftRevisionDialog
        projectId={project.project_id}
        chapter={chapter}
        contentLanguage={project.content_language}
        revision={previewRevision}
        currentText={previewRevision ? latestTextRef.current : ''}
        currentRevisionRound={draft?.revision_round ?? null}
        dirty={dirty}
        restoreBlockedReason={restoreBlockedReason}
        restoring={restoringRevision}
        onClose={() => setPreviewRevision(null)}
        onSaveLocalFirst={() => save({ manual: true })}
        onRestore={handleRestoreDraftRevision}
      />

      <ReplanDialog
        projectId={project.project_id}
        chapter={chapter}
        open={replanOpen}
        onClose={() => setReplanOpen(false)}
        onApplied={() => void load()}
      />

      <ManuscriptSearchModal
        projectId={project.project_id}
        open={manuscriptSearchOpen}
        currentChapter={chapter}
        currentChapterDirty={dirty}
        initialQuery={manuscriptSearchInitialQuery}
        onClose={() => setManuscriptSearchOpen(false)}
        onJumpToMatch={handleJumpToMatch}
        onSaveCurrentChapter={() => save({ manual: true })}
        onReplaceCompleted={handleReplaceCompleted}
      />

      <AccessibleModal
        open={blocker.state === 'blocked'}
        onClose={() => {
          if (blocker.state === 'blocked') blocker.reset();
        }}
        dismissible
        closeOnBackdropClick={false}
        overlayClassName="writing-navigation-guard"
        contentClassName="writing-navigation-guard-card"
        initialFocusRef={stayButtonRef}
      >
        <span>确认离开本章？</span>
        <AccessibleModalTitle asChild>
          <h2>当前工作还没有安全落盘</h2>
        </AccessibleModalTitle>
        <AccessibleModalDescription asChild>
          <p>
            {dirty
              ? '正文还有未保存修改。直接离开会丢失这些内容。'
              : awaitingGenerationSettlement
                ? '后台生成仍在对账。现在离开不会取消任务，稍后回来会重新同步。'
                : generating
                  ? '本章正在生成。离开页面不会可靠地取消后台任务。'
                  : '候选稿正在采用并同步，请等这一轮完成。'}
          </p>
        </AccessibleModalDescription>
        <div className="writing-navigation-guard-actions">
          <button
            ref={stayButtonRef}
            type="button"
            onClick={() => {
              if (blocker.state === 'blocked') blocker.reset();
            }}
          >
            留在本章
          </button>
          <button
            type="button"
            className="danger"
            onClick={() => {
              if (blocker.state === 'blocked') blocker.proceed();
            }}
          >
            仍然离开
          </button>
        </div>
      </AccessibleModal>
    </div>
  );
}
