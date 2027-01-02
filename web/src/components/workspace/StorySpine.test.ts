import { createElement } from 'react';
import type { ComponentProps } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router-dom';
import { describe, expect, it, vi } from 'vitest';
import type { StoryMapChapter, VolumeInfo } from '../../api/types';
import StorySpine, {
  filterSpineChapters,
  groupChaptersByVolume,
  parseChapterJumpTarget,
} from './StorySpine';

function makeChapters(count: number): StoryMapChapter[] {
  return Array.from({ length: count }, (_, idx) => {
    const chapter = idx + 1;
    return {
      chapter,
      title: `雾港第${chapter}节`,
      goal: null,
      hook_text: null,
      status: chapter <= 5 ? 'drafted' : 'planned',
      plan_version: 1,
      locked: false,
    };
  });
}

function makeVolume(overrides: Partial<VolumeInfo> & Pick<VolumeInfo, 'id' | 'volume_no' | 'title'>): VolumeInfo {
  return {
    synopsis: '',
    start_chapter: null,
    end_chapter: null,
    status: 'writing',
    created_at: '2026-01-01T00:00:00Z',
    objective: '',
    key_results: [],
    ...overrides,
  };
}

function renderStorySpine(props: ComponentProps<typeof StorySpine>): string {
  const consoleError = vi.spyOn(console, 'error').mockImplementation(() => undefined);
  try {
    return renderToStaticMarkup(
      createElement(
        MemoryRouter,
        { initialEntries: [`/studio/${props.projectId}/write/${props.currentChapter}${props.workspaceSearch ?? ''}`] },
        createElement(StorySpine, props),
      ),
    );
  } finally {
    consoleError.mockRestore();
  }
}

describe('StorySpine helpers', () => {
  it('parses valid chapter jump targets and rejects non-chapter inputs', () => {
    expect(parseChapterJumpTarget('120')).toBe(120);
    expect(parseChapterJumpTarget('  42 ')).toBe(42);
    expect(parseChapterJumpTarget('#15')).toBe(15);
    expect(parseChapterJumpTarget('第85章')).toBe(85);
    expect(parseChapterJumpTarget('第 7 章')).toBe(7);

    expect(parseChapterJumpTarget('')).toBeNull();
    expect(parseChapterJumpTarget('0')).toBeNull();
    expect(parseChapterJumpTarget('-5')).toBeNull();
    expect(parseChapterJumpTarget('伏笔')).toBeNull();
    expect(parseChapterJumpTarget('第85章 尾声')).toBeNull();
  });

  it('filters chapters by chapter number or title substring', () => {
    const rows: StoryMapChapter[] = [
      { chapter: 1, title: '山门初见', status: 'drafted', plan_version: 1, locked: false },
      { chapter: 12, title: '剑影重重', status: 'drafted', plan_version: 1, locked: false },
      { chapter: 85, title: '旧港伏笔', status: 'planned', plan_version: 1, locked: false },
      { chapter: 120, title: '终局序幕', status: 'planned', plan_version: 1, locked: false },
    ];

    expect(filterSpineChapters(rows, '')).toHaveLength(4);
    expect(filterSpineChapters(rows, '伏笔').map((c) => c.chapter)).toEqual([85]);
    expect(filterSpineChapters(rows, '12').map((c) => c.chapter)).toEqual([12, 120]);
    expect(filterSpineChapters(rows, '第85章').map((c) => c.chapter)).toEqual([85]);
    expect(filterSpineChapters(rows, '不存在的标题')).toEqual([]);
  });

  it('groups chapters by volume range and places out-of-range chapters in ungrouped section', () => {
    const chapters = makeChapters(10);
    const volumes = [
      makeVolume({ id: 'vol-2', volume_no: 2, title: '风起云涌', start_chapter: 5, end_chapter: 8 }),
      makeVolume({ id: 'vol-1', volume_no: 1, title: '初入江湖', start_chapter: 1, end_chapter: 3 }),
    ];

    const groups = groupChaptersByVolume(chapters, volumes);
    expect(groups.map((g) => g.id)).toEqual(['vol-1', 'vol-2', '__ungrouped__']);
    expect(groups[0].chapters.map((c) => c.chapter)).toEqual([1, 2, 3]);
    expect(groups[1].chapters.map((c) => c.chapter)).toEqual([5, 6, 7, 8]);
    expect(groups[2].chapters.map((c) => c.chapter)).toEqual([4, 9, 10]);
    expect(groups[2].label).toBe('未归卷章节');
  });

  it('returns empty group list when there are no ranged volumes so a flat list is rendered', () => {
    const chapters = makeChapters(5);
    expect(groupChaptersByVolume(chapters, [])).toEqual([]);
    expect(groupChaptersByVolume(chapters, [
      makeVolume({ id: 'vol-unranged', volume_no: 1, title: '未定范围' }),
    ])).toEqual([]);
  });
});

describe('StorySpine rendering', () => {
  it('renders all 150 chapters without hiding chapters beyond +/-12 and exposes jump/latest controls', () => {
    const markup = renderStorySpine({
      projectId: 'long-book',
      chapters: makeChapters(150),
      volumes: [],
      currentChapter: 1,
      workspaceSearch: '?session=agent-1',
    });

    expect(markup).toContain('href="/studio/long-book/write/1?session=agent-1"');
    expect(markup).toContain('href="/studio/long-book/write/50?session=agent-1"');
    expect(markup).toContain('href="/studio/long-book/write/150?session=agent-1"');
    expect(markup.match(/class="spine-chapter /g)).toHaveLength(150);
    expect(markup).not.toContain('class="spine-volume-toggle"');
    expect(markup).toContain('aria-label="跳转章号或筛选章节"');
    expect(markup).toContain('aria-label="跳至最新第 150 章"');
    expect(markup).toContain('<span class="spine-step disabled" aria-disabled="true">← 上一章</span>');
  });

  it('renders collapsible volume headers with aria-expanded and aria-controls when volumes exist', () => {
    const volumes = [
      makeVolume({ id: 'v1', volume_no: 1, title: '起航', start_chapter: 1, end_chapter: 20 }),
      makeVolume({ id: 'v2', volume_no: 2, title: '远征', start_chapter: 21, end_chapter: 40 }),
    ];
    const markup = renderStorySpine({
      projectId: 'multi-vol',
      chapters: makeChapters(45),
      volumes,
      currentChapter: 25,
    });

    expect(markup).toContain('第 1 卷 · 起航');
    expect(markup).toContain('第 2 卷 · 远征');
    expect(markup).toContain('未归卷章节');
    expect(markup.match(/aria-expanded="true" aria-controls="[^"]+"/g)).toHaveLength(3);
    expect(markup).toContain('aria-current="page"');
    expect(markup).toContain('aria-label="跳至最新第 45 章"');
  });

  it('omits latest-chapter shortcut when already on the highest chapter', () => {
    const markup = renderStorySpine({
      projectId: 'short-book',
      chapters: makeChapters(5),
      volumes: [],
      currentChapter: 5,
    });

    expect(markup).not.toContain('spine-step-latest');
    expect(markup).not.toContain('spine-compact-latest');
  });
});
