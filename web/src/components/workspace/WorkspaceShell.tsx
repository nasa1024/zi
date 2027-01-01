import { useCallback, useEffect, useRef, useState } from 'react';
import type { JSX } from 'react';
import { Link, NavLink, Outlet, useLocation, useOutletContext, useParams } from 'react-router-dom';
import { api } from '../../api/client';
import { type ProjectErrorKind, useHealth, useProject } from '../../api/hooks';
import type { ProjectResponse } from '../../api/types';
import {
  contentLanguageLabel,
  userFacingError,
  writingProfileLabel,
} from '../../utils/uiText';
import SkipLink from '../ui/SkipLink';
import StoryFlowRail, { type StoryFlowStepKey } from './StoryFlowRail';
import WorkspaceErrorBoundary from './WorkspaceErrorBoundary';

export const FOCUS_MODE_STORAGE_KEY = 'zi.writing.focusMode';

export function readFocusModePreference(
  storage?: Pick<Storage, 'getItem'> | null,
): boolean {
  try {
    const resolvedStorage = storage === undefined
      ? (typeof window !== 'undefined' ? window.localStorage : null)
      : storage;
    return resolvedStorage?.getItem(FOCUS_MODE_STORAGE_KEY) === 'true';
  } catch {
    return false;
  }
}

export function writeFocusModePreference(
  enabled: boolean,
  storage?: Pick<Storage, 'setItem'> | null,
): boolean {
  try {
    const resolvedStorage = storage === undefined
      ? (typeof window !== 'undefined' ? window.localStorage : null)
      : storage;
    if (!resolvedStorage) return false;
    resolvedStorage.setItem(FOCUS_MODE_STORAGE_KEY, enabled ? 'true' : 'false');
    return true;
  } catch {
    return false;
  }
}

export interface WorkspaceOutletContext {
  project: ProjectResponse;
  refetchProjects: () => void;
  focusMode: boolean;
  toggleFocusMode: () => void;
}

export function useWorkspaceOutlet(): WorkspaceOutletContext {
  return useOutletContext<WorkspaceOutletContext>();
}

const WORKSPACE_LINKS = [
  { suffix: 'write', label: '写作', short: '写' },
  { suffix: 'plan', label: '规划', short: '规' },
  { suffix: 'world', label: '世界', short: '世' },
  { suffix: 'review', label: '审核', short: '审' },
  { suffix: 'settings', label: '设置', short: '设' },
];

function projectProfileLabel(project: ProjectResponse): string {
  const summary = project.writing_profile_summary && typeof project.writing_profile_summary === 'object'
    ? project.writing_profile_summary
    : null;
  const displayName = summary?.display_name ?? project.writing_profile_name;
  const localizedDisplayName = displayName && /[\u3400-\u9fff]/u.test(displayName)
    ? displayName
    : null;
  return writingProfileLabel(project.writing_profile_id ?? summary?.id, localizedDisplayName);
}

export interface WorkspaceShellRouteFallbackProps {
  error: string | null;
  errorKind: ProjectErrorKind | null;
  retrying: boolean;
  onRetry: () => void;
}

export function WorkspaceShellRouteFallback({
  error,
  errorKind,
  retrying,
  onRetry,
}: WorkspaceShellRouteFallbackProps): JSX.Element {
  const isNotFound = errorKind === 'not_found' || !error;
  if (isNotFound) {
    return (
      <main id="main-content" tabIndex={-1} className="workspace-route-state">
        <span className="workspace-route-mark">未找到</span>
        <h1>这本书不在书架上</h1>
        <p>{error ?? '没有找到这本书，请返回书架重新选择。'}</p>
        <div className="workspace-route-actions">
          <Link className="nf-btn" to="/studio">返回项目书架</Link>
        </div>
      </main>
    );
  }

  return (
    <main id="main-content" tabIndex={-1} className="workspace-route-state">
      <div className="workspace-route-alert" role="alert">
        <span className="workspace-route-mark">加载失败</span>
        <h1>工作区暂时无法打开</h1>
        <p>{error}</p>
        <div className="workspace-route-actions">
          <button
            type="button"
            className="nf-btn"
            onClick={onRetry}
            disabled={retrying}
          >
            {retrying ? '正在重试…' : '重新加载'}
          </button>
          <Link className="nf-btn ghost" to="/studio">返回项目书架</Link>
        </div>
      </div>
    </main>
  );
}

export interface WorkspaceTopbarProps {
  project: ProjectResponse;
  currentChapter: number;
  workspaceSearch: string;
  pathname: string;
  online: boolean | null;
}

export function WorkspaceTopbar({
  project,
  currentChapter,
  workspaceSearch,
  pathname,
  online,
}: WorkspaceTopbarProps): JSX.Element {
  return (
    <header className="workspace-topbar">
      <Link to="/" className="workspace-brand" aria-label="zi 创作台，返回主页">
        <span className="workspace-spark" aria-hidden="true">✦</span>
        <span>zi</span>
        <small>创作台</small>
      </Link>

      <Link className="workspace-project-switcher" to="/studio">
        <span className="workspace-project-name">{project.name}</span>
        <span className="workspace-project-meta">
          <span>
            {contentLanguageLabel(project.content_language)} · {projectProfileLabel(project)} · 书架{' '}
            <span aria-hidden="true">↗</span>
          </span>
        </span>
        <span className="sr-only">（返回书架切换项目）</span>
      </Link>

      <nav className="workspace-primary-nav" aria-label="工作区主导航">
        {WORKSPACE_LINKS.map((item) => (
          <NavLink
            key={item.suffix}
            to={`/studio/${encodeURIComponent(project.project_id)}/${item.suffix === 'write' ? `write/${currentChapter}` : item.suffix}${workspaceSearch}`}
            className={({ isActive }) => {
              const writingActive = item.suffix === 'write' && pathname.includes('/write/');
              return `workspace-nav-link${isActive || writingActive ? ' active' : ''}`;
            }}
          >
            <span className="workspace-nav-short" aria-hidden="true">{item.short}</span>
            <span className="workspace-nav-label">{item.label}</span>
          </NavLink>
        ))}
      </nav>

      <div className={`workspace-health${online ? ' online' : online === false ? ' offline' : ''}`}>
        <span className="workspace-health-dot" aria-hidden="true" />
        <span>{online === null ? '连接中' : online ? '引擎在线' : '引擎离线'}</span>
      </div>
    </header>
  );
}

export default function WorkspaceShell(): JSX.Element {
  const { projectId = '', chapter: chapterParam } = useParams();
  const location = useLocation();
  const { project, loading, error, errorKind, refetch } = useProject(projectId);
  const { online } = useHealth();
  const [restoring, setRestoring] = useState(false);
  const [restoreError, setRestoreError] = useState<string | null>(null);
  const [focusMode, setFocusMode] = useState<boolean>(() => readFocusModePreference());
  const isFirstFocusRenderRef = useRef(true);

  useEffect(() => {
    if (isFirstFocusRenderRef.current) {
      isFirstFocusRenderRef.current = false;
      return;
    }
    writeFocusModePreference(focusMode);
  }, [focusMode]);

  const toggleFocusMode = useCallback(() => {
    setFocusMode((previous) => !previous);
  }, []);

  if (loading && !project && !error) {
    return (
      <main id="main-content" tabIndex={-1} className="workspace-route-state" aria-live="polite">
        <span className="nf-spin" /> 正在装订创作现场…
      </main>
    );
  }

  if (error || !project) {
    return (
      <WorkspaceShellRouteFallback
        error={error}
        errorKind={errorKind}
        retrying={loading}
        onRetry={() => { refetch(); }}
      />
    );
  }

  const chapterFromPath = Number.parseInt(
    chapterParam ?? location.pathname.match(/\/write\/(\d+)/)?.[1] ?? '',
    10,
  );
  const currentChapter = Number.isFinite(chapterFromPath) && chapterFromPath > 0
    ? chapterFromPath
    : location.pathname.endsWith('/plan')
      ? Math.max(1, project.chapter_count + 1)
      : Math.max(1, project.chapter_count);
  const sessionId = new URLSearchParams(location.search).get('session');
  const workspaceSearch = sessionId ? `?session=${encodeURIComponent(sessionId)}` : '';
  const isWritingRoute = location.pathname.includes('/write/');
  const activeFocusMode = focusMode && isWritingRoute;
  let currentStep: StoryFlowStepKey | null = null;
  if (isWritingRoute) {
    currentStep = location.hash.includes('candidates')
      ? 'select'
      : location.hash.includes('proofread')
        ? 'proofread'
        : location.hash.includes('continue')
          ? 'continue'
          : 'write';
  } else if (location.pathname.endsWith('/plan')) {
    currentStep = location.hash.includes('future') ? 'future' : 'direction';
  }

  return (
    <div className={`workspace-shell${activeFocusMode ? ' is-focus-mode' : ''}`}>
      <SkipLink />
      <WorkspaceTopbar
        project={project}
        currentChapter={currentChapter}
        workspaceSearch={workspaceSearch}
        pathname={location.pathname}
        online={online}
      />

      {!activeFocusMode && (
        <StoryFlowRail
          projectId={project.project_id}
          currentChapter={currentChapter}
          currentStep={currentStep}
          workspaceSearch={workspaceSearch}
        />
      )}

      {project.archived && (
        <div className="workspace-archived-banner" role="status" aria-live="polite">
          <div className="workspace-archived-copy">
            <span className="workspace-archived-badge">已归档</span>
            <span>这部作品当前已从活跃书架隐藏，本地章节与设定仍完整保留。</span>
            {restoreError && <span className="workspace-archived-error" role="alert">{restoreError}</span>}
          </div>
          <button
            type="button"
            className="workspace-archived-restore"
            disabled={restoring}
            onClick={() => {
              if (restoring) return;
              setRestoring(true);
              setRestoreError(null);
              void api.restoreProject(project.project_id)
                .then(() => {
                  refetch();
                })
                .catch((err: unknown) => {
                  setRestoreError(userFacingError(err, '恢复作品失败，请稍后重试。'));
                })
                .finally(() => {
                  setRestoring(false);
                });
            }}
          >
            {restoring ? '恢复中…' : '恢复到书架'}
          </button>
        </div>
      )}

      <WorkspaceErrorBoundary resetKey={location.pathname}>
        <Outlet
          context={{
            project,
            refetchProjects: refetch,
            focusMode,
            toggleFocusMode,
          } satisfies WorkspaceOutletContext}
        />
      </WorkspaceErrorBoundary>
    </div>
  );
}
