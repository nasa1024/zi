import { expect, test } from '@playwright/test';
import type { Page, Route } from '@playwright/test';

async function json(route: Route, body: unknown, status = 200): Promise<void> {
  await route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });
}

const longBookProject = {
  project_id: 'long-book',
  name: '百章长卷',
  genre: 'xuanhuan',
  primary_genre: 'xuanhuan',
  content_language: 'zh-CN',
  db_path: '/tmp/long-book.db',
  created_at: '2026-08-30T08:00:00Z',
  chapter_count: 150,
  canon_fact_count: 42,
  archived: false,
};

const volumes = [
  {
    id: 'vol-1',
    volume_no: 1,
    title: '起航雾港',
    synopsis: '',
    start_chapter: 1,
    end_chapter: 40,
    status: 'completed',
    created_at: '2026-08-30T08:00:00Z',
    objective: '走出旧港',
    key_results: [],
  },
  {
    id: 'vol-2',
    volume_no: 2,
    title: '风起云涌',
    synopsis: '',
    start_chapter: 41,
    end_chapter: 90,
    status: 'writing',
    created_at: '2026-08-30T08:00:00Z',
    objective: '追查失落记忆',
    key_results: [],
  },
  {
    id: 'vol-3',
    volume_no: 3,
    title: '终局序幕',
    synopsis: '',
    start_chapter: 91,
    end_chapter: 140,
    status: 'planning',
    created_at: '2026-08-30T08:00:00Z',
    objective: '直面真相',
    key_results: [],
  },
];

function buildChapters(total: number) {
  return Array.from({ length: total }, (_, idx) => {
    const chapter = idx + 1;
    const title = chapter === 12
      ? '旧港伏笔'
      : chapter === 85
        ? '钟楼回声'
        : chapter === 120
          ? '星门重燃'
          : `海雾纪事第${chapter}章`;
    return {
      chapter,
      title,
      goal: `推进第 ${chapter} 章剧情`,
      hook_text: null,
      status: chapter <= 100 ? 'drafted' : 'planned',
      plan_version: 1,
      locked: false,
    };
  });
}

async function mockLongBookApi(page: Page, withVolumes = true): Promise<void> {
  const chapters = buildChapters(150);

  await page.route('**/health', (route) => json(route, { status: 'ok', version: 'test' }));
  await page.route('**/v1/**', async (route) => {
    const path = new URL(route.request().url()).pathname;

    if (path === '/v1/projects/long-book') return json(route, longBookProject);
    if (path === '/v1/long-book/story-map') {
      return json(route, {
        plan: null,
        arcs: [],
        volumes: withVolumes ? volumes : [],
        chapters,
      });
    }
    if (path === '/v1/long-book/chapter-cards') return json(route, []);
    if (path === '/v1/long-book/agent/sessions') return json(route, []);
    if (path === '/v1/long-book/pipeline/runs') return json(route, []);

    const draftMatch = /^\/v1\/long-book\/chapters\/(\d+)\/draft$/.exec(path);
    if (draftMatch) {
      const ch = Number.parseInt(draftMatch[1], 10);
      return json(route, {
        chapter: ch,
        draft_text: `第 ${ch} 章正文内容。`,
        word_count: 10,
        revision_id: `rev-${ch}`,
        revision_round: 1,
      });
    }
    if (/^\/v1\/long-book\/chapters\/\d+\/(contract|alignment)$/.test(path)) {
      return json(route, { detail: 'not found' }, 404);
    }
    if (/^\/v1\/long-book\/chapters\/\d+\/plan-versions$/.test(path)) {
      return json(route, []);
    }

    return json(route, []);
  });
}

test('renders all 150 chapters with collapsible volume groups, jump/filter, auto-scroll, and latest shortcut', async ({ page }) => {
  await mockLongBookApi(page, true);
  await page.goto('/studio/long-book/write/1?session=agent-42');

  const spine = page.locator('.story-spine');
  await expect(spine).toBeVisible();
  await expect(spine.locator('.spine-chapter')).toHaveCount(150);

  // Volume headers + ungrouped section (chapters 141-150) are rendered.
  await expect(spine.getByRole('button', { name: /第 1 卷 · 起航雾港/ })).toBeVisible();
  await expect(spine.getByRole('button', { name: /第 2 卷 · 风起云涌/ })).toBeVisible();
  await expect(spine.getByRole('button', { name: /第 3 卷 · 终局序幕/ })).toBeVisible();
  await expect(spine.getByRole('button', { name: /未归卷章节/ })).toBeVisible();

  // Collapse Volume 3, then jump directly to Chapter 120 (inside Volume 3) via Enter.
  const vol3Toggle = spine.getByRole('button', { name: /第 3 卷 · 终局序幕/ });
  await vol3Toggle.click();
  await expect(vol3Toggle).toHaveAttribute('aria-expanded', 'false');
  await expect(spine.locator('.spine-chapter')).toHaveCount(100);

  const jumpInput = spine.getByLabel('跳转章号或筛选章节');
  await jumpInput.fill('120');
  await jumpInput.press('Enter');

  // Route preserves workspaceSearch, Volume 3 auto-expands, and Chapter 120 is scrolled into view.
  await expect(page).toHaveURL(/\/studio\/long-book\/write\/120\?session=agent-42$/);
  await expect(vol3Toggle).toHaveAttribute('aria-expanded', 'true');
  const activeChapter = spine.locator('.spine-chapter.active');
  await expect(activeChapter).toHaveAttribute('aria-current', 'page');
  await expect(activeChapter).toContainText('星门重燃');

  const isInTrackViewport = await page.evaluate(() => {
    const track = document.querySelector('.story-spine-track');
    const active = document.querySelector('.spine-chapter.active');
    if (!track || !active) return false;
    const t = track.getBoundingClientRect();
    const a = active.getBoundingClientRect();
    return a.top >= t.top - 4 && a.bottom <= t.bottom + 4 && track.scrollTop > 0;
  });
  expect(isInTrackViewport).toBe(true);

  // Filter by title substring immediately narrows list; unmatched query displays empty state.
  await jumpInput.fill('伏笔');
  await expect(spine.locator('.spine-chapter')).toHaveCount(1);
  await expect(spine.locator('.spine-chapter').first()).toContainText('旧港伏笔');

  await jumpInput.fill('不存在的章节名');
  await expect(spine.locator('.spine-chapter')).toHaveCount(0);
  await expect(spine.locator('.spine-empty')).toContainText('未找到匹配“不存在的章节名”的章节');
  await spine.getByRole('button', { name: '清空筛选' }).click();
  await expect(spine.locator('.spine-chapter')).toHaveCount(150);

  // Latest-chapter footer shortcut jumps directly to Chapter 150 preserving workspaceSearch.
  await spine.getByRole('link', { name: '跳至最新第 150 章' }).last().click();
  await expect(page).toHaveURL(/\/studio\/long-book\/write\/150\?session=agent-42$/);
  await expect(spine.locator('.spine-chapter.active')).toContainText('150');
});

test('renders a clean flat scrollable list when project has zero volumes and auto-scrolls on initial load', async ({ page }) => {
  await mockLongBookApi(page, false);
  await page.goto('/studio/long-book/write/120');

  const spine = page.locator('.story-spine');
  await expect(spine.locator('.spine-chapter')).toHaveCount(150);
  await expect(spine.locator('.spine-volume-toggle')).toHaveCount(0);

  const isInTrackViewport = await page.evaluate(() => {
    const track = document.querySelector('.story-spine-track');
    const active = document.querySelector('.spine-chapter.active');
    if (!track || !active) return false;
    const t = track.getBoundingClientRect();
    const a = active.getBoundingClientRect();
    return a.top >= t.top - 4 && a.bottom <= t.bottom + 4 && track.scrollTop > 0;
  });
  expect(isInTrackViewport).toBe(true);
});

test('exposes working compact jump controls on tablet (<1120px) and mobile (<560px) viewports', async ({ page }) => {
  await mockLongBookApi(page, true);

  // Tablet viewport (< 1120px)
  await page.setViewportSize({ width: 1000, height: 760 });
  await page.goto('/studio/long-book/write/1?session=tablet');
  const jumpInput = page.locator('.story-spine').getByLabel('跳转章号或筛选章节');
  await expect(jumpInput).toBeVisible();
  await jumpInput.fill('85');
  await jumpInput.press('Enter');
  await expect(page).toHaveURL(/\/studio\/long-book\/write\/85\?session=tablet$/);

  // Mobile viewport (< 560px)
  await page.setViewportSize({ width: 430, height: 840 });
  await expect(jumpInput).toBeVisible();
  await jumpInput.fill('120');
  await jumpInput.press('Enter');
  await expect(page).toHaveURL(/\/studio\/long-book\/write\/120\?session=tablet$/);
  await expect(page.locator('.spine-chapter.active')).toHaveAttribute('aria-current', 'page');
});

test('offers Go to latest chapter alongside Chapter 1 when multi-chapter import completes', async ({ page }) => {
  await page.route('**/health', (route) => json(route, { status: 'ok', version: 'test' }));
  await page.route('**/v1/**', async (route) => {
    const req = route.request();
    const path = new URL(req.url()).pathname;

    if (path === '/v1/projects' && req.method() === 'GET') return json(route, []);
    if (path === '/v1/projects' && req.method() === 'POST') {
      return json(route, {
        ...longBookProject,
        project_id: 'proj_imported_120',
        name: '百章导入书',
        chapter_count: 120,
      }, 201);
    }
    if (path === '/v1/projects/proj_imported_120') {
      return json(route, {
        ...longBookProject,
        project_id: 'proj_imported_120',
        name: '百章导入书',
        chapter_count: 120,
      });
    }
    if (path === '/v1/cold_start/preview' && req.method() === 'POST') {
      return json(route, {
        chapters_total: 120,
        chapters: [
          { chapter_no: 1, title: '第一章 初见', chars: 2000 },
          { chapter_no: 120, title: '第一百二十章 终局', chars: 2400 },
        ],
      });
    }
    if (path === '/v1/proj_imported_120/cold_start/import' && req.method() === 'POST') {
      return json(route, {
        job_id: 'csj_120',
        project_id: 'proj_imported_120',
        status: 'completed',
        chapters_total: 120,
        chapters_done: 120,
        proposals_extracted: 40,
        dedup_dropped: 2,
        candidates_created: 38,
        auto_promoted: 20,
        staged_low: 0,
        queued_review: 18,
        error: null,
        started_at: '2026-12-28T00:00:00Z',
        finished_at: '2026-12-28T00:01:00Z',
      }, 202);
    }
    if (path === '/v1/proj_imported_120/story-map') {
      return json(route, { plan: null, arcs: [], volumes: [], chapters: buildChapters(120) });
    }
    if (/^\/v1\/proj_imported_120\/chapters\/\d+\/draft$/.test(path)) {
      return json(route, {
        chapter: 120,
        draft_text: '第一百二十章正文。',
        word_count: 9,
        revision_id: 'rev-120',
        revision_round: 1,
      });
    }
    if (/^\/v1\/proj_imported_120\/chapters\/\d+\/(contract|alignment)$/.test(path)) {
      return json(route, { detail: 'not found' }, 404);
    }
    return json(route, []);
  });

  await page.goto('/studio');
  await page.getByRole('button', { name: '导入存量稿件' }).first().click();
  await page.getByLabel('作品名称').fill('百章导入书');
  await page.getByLabel('正文内容（可直接粘贴或编辑）').fill('第一章 初见\n正文一。\n\n第一百二十章 终局\n正文二。');
  await page.getByRole('button', { name: '下一步：预览切章 →' }).click();
  await page.getByRole('button', { name: '确认导入全部 120 章' }).click();

  await expect(page.getByText('导入完成')).toBeVisible();
  await expect(page.getByRole('button', { name: '从第 1 章开始' })).toBeVisible();
  const latestBtn = page.getByRole('button', { name: '前往最新第 120 章 →' });
  await expect(latestBtn).toBeVisible();

  await latestBtn.click();
  await expect(page).toHaveURL(/\/studio\/proj_imported_120\/write\/120$/);
});
