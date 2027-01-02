import { memo, useEffect, useId, useMemo, useRef, useState } from 'react';
import type { FormEvent, JSX } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import type { StoryMapChapter, VolumeInfo } from '../../api/types';

export interface StorySpineProps {
  projectId: string;
  chapters: StoryMapChapter[];
  volumes: VolumeInfo[];
  currentChapter: number;
  workspaceSearch?: string;
}

export interface SpineVolumeGroup {
  id: string;
  kind: 'volume' | 'ungrouped';
  volumeNo: number | null;
  label: string;
  shortLabel: string;
  rangeLabel: string | null;
  chapters: StoryMapChapter[];
}

export function volumeForChapter(volumes: VolumeInfo[], chapter: number): VolumeInfo | null {
  return volumes.find((volume) => (
    volume.start_chapter != null
    && volume.start_chapter <= chapter
    && (volume.end_chapter == null || volume.end_chapter >= chapter)
  )) ?? null;
}

export function parseChapterJumpTarget(query: string): number | null {
  const trimmed = query.trim();
  if (!trimmed) return null;
  const match = /^(?:第\s*)?#?(\d+)(?:\s*章)?$/u.exec(trimmed);
  if (!match) return null;
  const parsed = Number.parseInt(match[1], 10);
  if (!Number.isSafeInteger(parsed) || parsed < 1) return null;
  return parsed;
}

export function filterSpineChapters(
  rows: StoryMapChapter[],
  query: string,
): StoryMapChapter[] {
  const trimmed = query.trim();
  if (!trimmed) return rows;

  const lower = trimmed.toLowerCase();
  const compact = lower.replace(/\s+/g, '');
  const jumpTarget = parseChapterJumpTarget(trimmed);

  return rows.filter((item) => {
    const chapterStr = String(item.chapter);
    if (jumpTarget != null && (item.chapter === jumpTarget || chapterStr.includes(String(jumpTarget)))) {
      return true;
    }
    if (chapterStr.includes(compact)) {
      return true;
    }
    const defaultLabel = `第${item.chapter}章`;
    if (defaultLabel.includes(compact)) {
      return true;
    }
    const title = (item.title ?? '').toLowerCase();
    return title.includes(lower);
  });
}

export function groupChaptersByVolume(
  rows: StoryMapChapter[],
  volumes: VolumeInfo[],
): SpineVolumeGroup[] {
  const rangedVolumes = volumes
    .filter((volume) => volume.start_chapter != null)
    .slice()
    .sort((a, b) => (a.volume_no - b.volume_no) || ((a.start_chapter ?? 0) - (b.start_chapter ?? 0)));

  if (rangedVolumes.length === 0) {
    return [];
  }

  const buckets = new Map<string, StoryMapChapter[]>();
  const ungrouped: StoryMapChapter[] = [];

  for (const item of rows) {
    const match = volumeForChapter(rangedVolumes, item.chapter);
    if (match) {
      const list = buckets.get(match.id) ?? [];
      list.push(item);
      buckets.set(match.id, list);
    } else {
      ungrouped.push(item);
    }
  }

  const groups: SpineVolumeGroup[] = [];
  for (const volume of rangedVolumes) {
    const list = buckets.get(volume.id);
    if (!list || list.length === 0) continue;
    const rangeLabel = volume.start_chapter != null
      ? (volume.end_chapter != null
        ? `第 ${volume.start_chapter}-${volume.end_chapter} 章`
        : `第 ${volume.start_chapter} 章起`)
      : null;
    groups.push({
      id: volume.id,
      kind: 'volume',
      volumeNo: volume.volume_no,
      label: volume.title ? `第 ${volume.volume_no} 卷 · ${volume.title}` : `第 ${volume.volume_no} 卷`,
      shortLabel: `卷${volume.volume_no}`,
      rangeLabel,
      chapters: list,
    });
  }

  if (ungrouped.length > 0) {
    groups.push({
      id: '__ungrouped__',
      kind: 'ungrouped',
      volumeNo: null,
      label: '未归卷章节',
      shortLabel: '未归卷',
      rangeLabel: null,
      chapters: ungrouped,
    });
  }

  return groups;
}

function buildChapterPath(projectId: string, chapter: number, workspaceSearch: string): string {
  return `/studio/${encodeURIComponent(projectId)}/write/${chapter}${workspaceSearch}`;
}

function StorySpine({
  projectId,
  chapters,
  volumes,
  currentChapter,
  workspaceSearch = '',
}: StorySpineProps): JSX.Element {
  const navigate = useNavigate();
  const baseId = useId();
  const trackRef = useRef<HTMLElement>(null);
  const activeLinkRef = useRef<HTMLAnchorElement>(null);

  const [query, setQuery] = useState('');
  const [collapsedAtChapter, setCollapsedAtChapter] = useState<Record<string, number>>({});

  const rows = useMemo(() => {
    const sorted = chapters.slice().sort((a, b) => a.chapter - b.chapter);
    if (!sorted.some((item) => item.chapter === currentChapter)) {
      sorted.push({
        chapter: currentChapter,
        title: null,
        goal: null,
        hook_text: null,
        status: 'unplanned',
        plan_version: 0,
        locked: false,
      });
      sorted.sort((a, b) => a.chapter - b.chapter);
    }
    return sorted;
  }, [chapters, currentChapter]);

  const currentVolume = useMemo(
    () => volumeForChapter(volumes, currentChapter),
    [volumes, currentChapter],
  );

  const latestChapter = rows[rows.length - 1]?.chapter ?? currentChapter;
  const trimmedQuery = query.trim();
  const isFiltering = trimmedQuery.length > 0;
  const jumpTarget = useMemo(() => parseChapterJumpTarget(query), [query]);
  const filteredRows = useMemo(() => filterSpineChapters(rows, query), [rows, query]);
  const volumeGroups = useMemo(
    () => groupChaptersByVolume(filteredRows, volumes),
    [filteredRows, volumes],
  );
  const hasVolumeGroups = volumeGroups.length > 0;

  const isGroupCollapsed = (group: SpineVolumeGroup): boolean => {
    if (isFiltering) return false;
    const collapsedAt = collapsedAtChapter[group.id];
    if (collapsedAt == null) return false;
    const containsCurrent = group.chapters.some((item) => item.chapter === currentChapter);
    if (containsCurrent && collapsedAt !== currentChapter) {
      return false;
    }
    return true;
  };

  const toggleGroup = (group: SpineVolumeGroup): void => {
    const currentlyCollapsed = isGroupCollapsed(group);
    setCollapsedAtChapter((prev) => {
      if (currentlyCollapsed) {
        const next = { ...prev };
        delete next[group.id];
        return next;
      }
      return { ...prev, [group.id]: currentChapter };
    });
  };

  const handleJumpSubmit = (event: FormEvent<HTMLFormElement>): void => {
    event.preventDefault();
    if (jumpTarget != null) {
      setQuery('');
      void navigate(buildChapterPath(projectId, jumpTarget, workspaceSearch));
      return;
    }
    if (filteredRows.length === 1) {
      const target = filteredRows[0].chapter;
      setQuery('');
      void navigate(buildChapterPath(projectId, target, workspaceSearch));
    }
  };

  useEffect(() => {
    const track = trackRef.current;
    const activeLink = activeLinkRef.current;
    if (!track || !activeLink || typeof track.scrollTo !== 'function') return;

    const trackRect = track.getBoundingClientRect();
    const linkRect = activeLink.getBoundingClientRect();

    if (track.scrollHeight > track.clientHeight) {
      const requestedTop = track.scrollTop
        + linkRect.top
        - trackRect.top
        - ((trackRect.height - linkRect.height) / 2);
      const nextTop = Math.max(0, Math.min(requestedTop, track.scrollHeight - track.clientHeight));
      track.scrollTo({ top: nextTop, behavior: 'auto' });
    }

    if (track.scrollWidth > track.clientWidth) {
      const requestedLeft = track.scrollLeft
        + linkRect.left
        - trackRect.left
        - ((trackRect.width - linkRect.width) / 2);
      const nextLeft = Math.max(0, Math.min(requestedLeft, track.scrollWidth - track.clientWidth));
      track.scrollTo({ left: nextLeft, behavior: 'auto' });
    }
  }, [currentChapter, isFiltering, rows.length, volumeGroups.length]);

  const renderChapterLink = (item: StoryMapChapter): JSX.Element => {
    const active = item.chapter === currentChapter;
    const status = item.status || 'planned';
    return (
      <Link
        key={item.chapter}
        ref={active ? activeLinkRef : undefined}
        to={buildChapterPath(projectId, item.chapter, workspaceSearch)}
        aria-current={active ? 'page' : undefined}
        className={`spine-chapter ${status}${active ? ' active' : ''}`}
      >
        <span className="spine-node" aria-hidden="true" />
        <span className="spine-number">{String(item.chapter).padStart(2, '0')}</span>
        <span className="spine-copy">
          <b>{item.title || `第 ${item.chapter} 章`}</b>
          <small>
            {status === 'drafted' ? '正文已落盘' : status === 'planned' ? '等待写作' : '等待规划'}
            {item.plan_version > 0 && ` · 计划第 ${item.plan_version} 版`}
          </small>
        </span>
        {Boolean(item.locked) && <span className="spine-lock" title="已锁定章节契约">已锁定</span>}
      </Link>
    );
  };

  return (
    <aside className="story-spine" aria-label="故事脊柱">
      <div className="story-spine-head">
        <span>全书章节路线 · 共 {rows.length} 章</span>
        <h2>故事脊柱</h2>
        <p>{currentVolume ? `第 ${currentVolume.volume_no} 卷 · ${currentVolume.title}` : '尚未归入卷'}</p>
      </div>

      <div className="story-spine-controls">
        <form className="spine-jump-form" onSubmit={handleJumpSubmit} role="search" aria-label="章节跳转与筛选">
          <input
            type="search"
            className="spine-jump-input"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="跳章号 / 筛标题"
            aria-label="跳转章号或筛选章节"
          />
          <button
            type="submit"
            className="spine-jump-btn"
            aria-label={jumpTarget != null ? `跳转至第 ${jumpTarget} 章` : '跳转章节'}
          >
            跳转
          </button>
        </form>
        {latestChapter > currentChapter && (
          <Link
            className="spine-compact-latest"
            to={buildChapterPath(projectId, latestChapter, workspaceSearch)}
            aria-label={`跳至最新第 ${latestChapter} 章`}
            title={`跳至最新第 ${latestChapter} 章`}
          >
            最新 {latestChapter}
          </Link>
        )}
      </div>

      <nav ref={trackRef} className="story-spine-track" aria-label="章节导航">
        {filteredRows.length === 0 ? (
          <div className="spine-empty" role="status" aria-live="polite">
            <p>未找到匹配“{trimmedQuery}”的章节</p>
            {jumpTarget != null && (
              <Link
                className="spine-empty-jump"
                to={buildChapterPath(projectId, jumpTarget, workspaceSearch)}
                onClick={() => setQuery('')}
              >
                直接前往第 {jumpTarget} 章 →
              </Link>
            )}
            <button
              type="button"
              className="spine-empty-clear"
              onClick={() => setQuery('')}
            >
              清空筛选
            </button>
          </div>
        ) : (
          <div className="story-spine-list">
            {hasVolumeGroups
              ? volumeGroups.map((group) => {
                const collapsed = isGroupCollapsed(group);
                const panelId = `${baseId}-vol-${group.id}`;
                return (
                  <section
                    key={group.id}
                    className={`spine-volume-group${collapsed ? ' is-collapsed' : ''}`}
                    aria-label={group.label}
                  >
                    <button
                      type="button"
                      className="spine-volume-toggle"
                      aria-expanded={!collapsed}
                      aria-controls={panelId}
                      aria-label={`${collapsed ? '展开' : '折叠'}${group.label}（${group.chapters.length} 章）`}
                      title={group.rangeLabel ? `${group.label}（${group.rangeLabel}）` : group.label}
                      onClick={() => toggleGroup(group)}
                    >
                      <span className="spine-volume-caret" aria-hidden="true">
                        {collapsed ? '▸' : '▾'}
                      </span>
                      <span className="spine-volume-title">{group.label}</span>
                      <span className="spine-volume-short" aria-hidden="true">{group.shortLabel}</span>
                      <span className="spine-volume-count">{group.chapters.length} 章</span>
                    </button>
                    {!collapsed && (
                      <div id={panelId} className="spine-volume-list">
                        {group.chapters.map(renderChapterLink)}
                      </div>
                    )}
                  </section>
                );
              })
              : filteredRows.map(renderChapterLink)}
          </div>
        )}
      </nav>

      <div className="story-spine-actions">
        {currentChapter <= 1 ? (
          <span className="spine-step disabled" aria-disabled="true">
            ← 上一章
          </span>
        ) : (
          <Link
            className="spine-step"
            to={buildChapterPath(projectId, currentChapter - 1, workspaceSearch)}
          >
            ← 上一章
          </Link>
        )}
        <Link
          className="spine-step"
          to={buildChapterPath(projectId, currentChapter + 1, workspaceSearch)}
        >
          下一章 →
        </Link>
        {latestChapter > currentChapter && (
          <Link
            className="spine-step spine-step-latest"
            to={buildChapterPath(projectId, latestChapter, workspaceSearch)}
            aria-label={`跳至最新第 ${latestChapter} 章`}
          >
            跳至最新 · 第 {latestChapter} 章 ⇥
          </Link>
        )}
      </div>
    </aside>
  );
}

export default memo(StorySpine);
