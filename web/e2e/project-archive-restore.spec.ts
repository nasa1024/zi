import { expect, test } from '@playwright/test';
import type { Page, Route } from '@playwright/test';

interface MockProject {
  project_id: string;
  name: string;
  genre: string;
  primary_genre?: string;
  premise: string;
  db_path: string;
  created_at: string;
  chapter_count: number;
  canon_fact_count: number;
  archived: boolean;
  content_language: string;
}

const emptyStoryMap = { plan: null, arcs: [], volumes: [], chapters: [] };

async function json(route: Route, body: unknown, status = 200): Promise<void> {
  await route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });
}

function makeProjects(): MockProject[] {
  return [
    {
      project_id: 'spotlight-book',
      name: '月海来信',
      genre: 'kehuan',
      primary_genre: 'kehuan',
      premise: '失忆的信使在月面城市收到一封来自未来的信。',
      db_path: '/tmp/spotlight-book.db',
      created_at: '2026-08-30T08:00:00Z',
      chapter_count: 5,
      canon_fact_count: 14,
      archived: false,
      content_language: 'zh-CN',
    },
    {
      project_id: 'working-book',
      name: '雾港长夜',
      genre: 'xuanyi',
      primary_genre: 'xuanyi',
      premise: '守夜人发现每场浓雾都在改写城市记忆。',
      db_path: '/tmp/working-book.db',
      created_at: '2026-08-29T08:00:00Z',
      chapter_count: 3,
      canon_fact_count: 8,
      archived: false,
      content_language: 'zh-CN',
    },
    {
      project_id: 'archived-book',
      name: '旧城测试稿',
      genre: 'wuxia',
      primary_genre: 'wuxia',
      premise: '一间边城酒馆等来了十年前失踪的掌柜。',
      db_path: '/tmp/archived-book.db',
      created_at: '2026-08-25T08:00:00Z',
      chapter_count: 9,
      canon_fact_count: 20,
      archived: true,
      content_language: 'zh-CN',
    },
  ];
}

async function setupArchiveMocks(
  page: Page,
  options: {
    projects: MockProject[];
    holdArchive?: () => Promise<void>;
    failArchiveOnce?: { value: boolean };
  },
): Promise<{ archiveCalls: string[]; restoreCalls: string[] }> {
  const archiveCalls: string[] = [];
  const restoreCalls: string[] = [];

  await page.route('**/health', (route) => json(route, { status: 'ok', version: 'test' }));
  await page.route('**/v1/**', async (route) => {
    const url = new URL(route.request().url());
    const path = url.pathname;
    const method = route.request().method();

    if (path === '/v1/projects' && method === 'GET') {
      const includeArchived = url.searchParams.get('include_archived') === 'true';
      const list = includeArchived
        ? options.projects
        : options.projects.filter((project) => !project.archived);
      return json(route, list);
    }

    const restoreMatch = path.match(/^\/v1\/projects\/([^/]+)\/restore$/);
    if (restoreMatch && method === 'POST') {
      const id = decodeURIComponent(restoreMatch[1]);
      restoreCalls.push(id);
      const target = options.projects.find((item) => item.project_id === id);
      if (!target) return json(route, { detail: 'not found' }, 404);
      target.archived = false;
      return json(route, target);
    }

    const projectMatch = path.match(/^\/v1\/projects\/([^/]+)$/);
    if (projectMatch) {
      const id = decodeURIComponent(projectMatch[1]);
      const target = options.projects.find((item) => item.project_id === id);
      if (!target) return json(route, { detail: 'not found' }, 404);
      if (method === 'DELETE') {
        if (options.holdArchive) {
          await options.holdArchive();
        }
        if (options.failArchiveOnce?.value) {
          options.failArchiveOnce.value = false;
          return json(route, { detail: 'temporary archive failure' }, 500);
        }
        archiveCalls.push(id);
        target.archived = true;
        return route.fulfill({ status: 204 });
      }
      return json(route, target);
    }

    if (path === '/v1/spotlight-book/agent/sessions') {
      return json(route, [{
        session_id: 'session-spotlight',
        project_id: 'spotlight-book',
        interaction_mode: 'guided',
        stage: 'draft_choice',
        status: 'awaiting_choice',
        decision: null,
        last_decision: null,
        state: { current_chapter: 6 },
        story_map: emptyStoryMap,
        error: null,
      }]);
    }
    if (path === '/v1/working-book/agent/sessions') {
      return json(route, [{
        session_id: 'session-working',
        project_id: 'working-book',
        interaction_mode: 'guided',
        stage: 'chapter_action',
        status: 'running',
        decision: null,
        last_decision: null,
        state: { current_chapter: 4 },
        story_map: emptyStoryMap,
        error: null,
      }]);
    }
    if (path.endsWith('/agent/sessions')) return json(route, []);
    if (path.endsWith('/story-map')) return json(route, emptyStoryMap);
    if (path.endsWith('/writing-profile')) {
      return json(route, {
        project_id: 'spotlight-book',
        content_language: 'zh-CN',
        target_market: 'cn_web',
        publication_format: 'web_serial',
        primary_genre: 'kehuan',
        story_tags: [],
        audience_rating: 'general',
        content_warnings: [],
        writing_profile_id: 'cn_web_novel_v1',
        writing_profile_version: 1,
        writing_profile_overrides: {},
        writing_profile_effective_from_chapter: 1,
        history: [],
      });
    }
    if (path === '/v1/catalogs/writing-profiles') return json(route, { items: [] });
    if (path === '/v1/catalogs/genres') return json(route, { items: [{ id: 'kehuan', label: '科幻' }] });
    if (path.endsWith('/memory/settings')) {
      return json(route, {
        enable_l2: false,
        enable_vector: false,
        enable_l3: false,
        enable_summaries: false,
        l2_every_n_chapters: 2,
        l2_max_scenes_per_chapter: 8,
        vector_top_k: 6,
        summary_window_chapters: 5,
        embedding_provider: '',
        embedding_model: '',
        env_overrides: [],
      });
    }
    if (path.endsWith('/memory/health')) {
      const layer = { rows: 0, chapters: 0, completed_chapters: 0, coverage_pct: 100, details: {} };
      return json(route, {
        latest_chapter: 0,
        settings: {},
        layers: { l0: layer, l1: layer, l2: layer, summaries: layer },
        warnings: [],
      });
    }
    return json(route, []);
  });

  return { archiveCalls, restoreCalls };
}

test('Studio archive modal handles running-session warning, Escape, busy lock, API errors, hero totals, spotlight, and restore', async ({ page }) => {
  const projects = makeProjects();
  let releaseArchive!: () => void;
  let holdNext = false;
  let archiveGate = Promise.resolve();
  const failArchiveOnce = { value: true };

  const { archiveCalls, restoreCalls } = await setupArchiveMocks(page, {
    projects,
    holdArchive: () => (holdNext ? archiveGate : Promise.resolve()),
    failArchiveOnce,
  });

  await page.goto('/studio');

  // Hero totals exclude the pre-archived book (5 + 3 = 8 chapters, 2 active projects, 1 decision).
  await expect(page.locator('.shelf-eyebrow')).toContainText('2 本作品');
  await expect(page.locator('.shelf-hero-stats')).toContainText('8 已写章节');
  await expect(page.locator('.shelf-hero-stats')).toContainText('1 待你决定');
  await expect(page.locator('.shelf-next-card h2')).toHaveText('月海来信');

  // Opening archive on a running-session book shows the running-session warning and closes on Escape.
  const workingArchiveBtn = page.getByRole('button', { name: '归档：雾港长夜' });
  await workingArchiveBtn.click();
  const warningDialog = page.getByRole('dialog', { name: '归档《雾港长夜》？' });
  await expect(warningDialog).toBeVisible();
  await expect(warningDialog.getByText('创作助手正在生成内容')).toBeVisible();
  await expect(warningDialog.getByRole('button', { name: '取消' })).toBeFocused();
  await page.keyboard.press('Escape');
  await expect(warningDialog).toBeHidden();
  await expect(workingArchiveBtn).toBeFocused();

  // Archive the spotlight book: first attempt fails with inline alert, second attempt holds while busy.
  await page.getByRole('button', { name: '归档：月海来信' }).click();
  const dialog = page.getByRole('dialog', { name: '归档《月海来信》？' });
  await expect(dialog).toBeVisible();
  await dialog.getByRole('button', { name: '确认归档' }).click();
  await expect(dialog.getByRole('alert')).toBeVisible();
  await expect(dialog).toBeVisible();

  holdNext = true;
  archiveGate = new Promise<void>((resolve) => {
    releaseArchive = resolve;
  });
  await dialog.getByRole('button', { name: '确认归档' }).click();
  await expect(dialog.getByRole('button', { name: '归档中…' })).toBeDisabled();
  // Busy state locks Escape and backdrop click.
  await page.keyboard.press('Escape');
  await expect(dialog).toBeVisible();
  await page.mouse.click(5, 5);
  await expect(dialog).toBeVisible();

  releaseArchive();
  await expect(dialog).toBeHidden();
  expect(archiveCalls).toEqual(['spotlight-book']);

  // Hero totals and spotlight immediately update to exclude archived book.
  await expect(page.locator('.shelf-status-banner')).toContainText('已将《月海来信》移至归档。');
  await expect(page.locator('.shelf-eyebrow')).toContainText('1 本作品');
  await expect(page.locator('.shelf-hero-stats')).toContainText('3 已写章节');
  await expect(page.locator('.shelf-hero-stats')).toContainText('0 待你决定');
  await expect(page.locator('.shelf-next-card h2')).toHaveText('雾港长夜');

  // Switch filter to 已归档 and restore 月海来信.
  await page.getByLabel('筛选作品状态').selectOption('archived');
  await expect(page.locator('.shelf-next-card')).toHaveCount(0);
  await expect(page.locator('.shelf-project-card')).toHaveCount(2);
  await expect(page.locator('.shelf-project-card').first().locator('.shelf-status-pill.archived')).toHaveText('已归档');

  await page.getByRole('button', { name: '恢复到书架：月海来信' }).click();
  expect(restoreCalls).toEqual(['spotlight-book']);
  await expect(page.locator('.shelf-status-banner')).toContainText('已将《月海来信》恢复到书架。');
  await expect(page.locator('.shelf-eyebrow')).toContainText('2 本作品');
  await expect(page.locator('.shelf-hero-stats')).toContainText('8 已写章节');
});

test('Settings archives project and redirects to /studio; deep-linked archived workspace shows restore banner', async ({ page }) => {
  const projects = makeProjects();
  const { archiveCalls, restoreCalls } = await setupArchiveMocks(page, { projects });

  // Archive from Project Settings
  await page.goto('/studio/spotlight-book/settings');
  await expect(page.getByRole('heading', { name: '归档作品' })).toBeVisible();
  await page.getByRole('button', { name: '归档作品' }).click();

  const dialog = page.getByRole('dialog', { name: '归档《月海来信》？' });
  await expect(dialog).toBeVisible();
  await dialog.getByRole('button', { name: '确认归档' }).click();

  await expect(page).toHaveURL('/studio');
  expect(archiveCalls).toEqual(['spotlight-book']);
  await expect(page.locator('.shelf-status-banner')).toContainText('已将《月海来信》移至归档。');

  // Deep link to archived project displays non-blocking archived notice with direct restore
  await page.goto('/studio/archived-book/plan');
  const archivedBanner = page.locator('.workspace-archived-banner');
  await expect(archivedBanner).toBeVisible();
  await expect(archivedBanner).toContainText('已归档');
  await archivedBanner.getByRole('button', { name: '恢复到书架' }).click();

  expect(restoreCalls).toEqual(['archived-book']);
  await expect(archivedBanner).toBeHidden();
});
