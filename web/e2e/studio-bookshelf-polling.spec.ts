import { expect, test } from '@playwright/test';
import type { Route } from '@playwright/test';

async function json(route: Route, body: unknown, status = 200): Promise<void> {
  await route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });
}

function makeSession(
  projectId: string,
  overrides: Record<string, unknown> = {},
) {
  return {
    session_id: `session-${projectId}`,
    project_id: projectId,
    interaction_mode: 'guided',
    stage: 'draft_choice',
    status: 'awaiting_choice',
    state: { current_chapter: 3 },
    error: null,
    running_in_background: false,
    ...overrides,
  };
}

function makeImportJob(
  projectId: string,
  overrides: Record<string, unknown> = {},
) {
  return {
    job_id: `csj-${projectId}`,
    project_id: projectId,
    status: 'running',
    chapters_total: 4,
    chapters_done: 1,
    proposals_extracted: 6,
    dedup_dropped: 0,
    candidates_created: 4,
    auto_promoted: 0,
    staged_low: 0,
    queued_review: 4,
    error: null,
    started_at: '2026-12-28T00:00:00Z',
    finished_at: null,
    ...overrides,
  };
}

function makeProject(
  index: number,
  overrides: Record<string, unknown> = {},
) {
  const projectId = `proj-${index}`;
  return {
    project_id: projectId,
    name: `作品 ${String(index + 1).padStart(2, '0')}`,
    genre: 'xuanhuan',
    primary_genre: 'xuanhuan',
    premise: `第 ${index + 1} 本作品的核心设定`,
    db_path: `/tmp/${projectId}.db`,
    created_at: `2026-08-${String(Math.min(28, (index % 28) + 1)).padStart(2, '0')}T08:00:00Z`,
    chapter_count: index % 5,
    canon_fact_count: index * 2,
    archived: false,
    latest_session: null,
    active_import_job: null,
    ...overrides,
  };
}

test('opening Studio with active and archived projects sends 1 GET /v1/projects and 0 per-project requests', async ({ page }) => {
  const requests: string[] = [];
  const projects = [
    makeProject(0, {
      name: '星海来信',
      chapter_count: 3,
      latest_session: makeSession('proj-0', { stage: 'draft_choice', status: 'awaiting_choice', state: { current_chapter: 4 } }),
    }),
    makeProject(1, { name: '长夜行舟', chapter_count: 5, latest_session: null }),
    makeProject(2, { name: '旧卷归档', chapter_count: 10, archived: true, latest_session: null }),
  ];

  await page.route('**/health', (route) => json(route, { status: 'ok', version: 'test' }));
  await page.route('**/v1/**', async (route) => {
    const path = new URL(route.request().url()).pathname;
    requests.push(`${route.request().method()} ${path}`);
    if (path === '/v1/projects') return json(route, projects);
    return json(route, []);
  });

  await page.goto('/studio');

  await expect(page.locator('.shelf-next-card').getByRole('heading', { name: '星海来信' })).toBeVisible();
  await expect(page.locator('.shelf-next-card').getByRole('button', { name: '比较候选' })).toBeEnabled();
  await expect(page.locator('.shelf-project-card')).toHaveCount(2);

  expect(requests.filter((r) => r === 'GET /v1/projects')).toHaveLength(1);
  expect(requests.filter((r) => r.includes('/agent/sessions'))).toHaveLength(0);
  expect(requests.filter((r) => r.includes('/cold_start/jobs'))).toHaveLength(0);
});

test('polling 1 running import across 50 projects sends 1 import poll per 3s tick and never flickers unrelated cards', async ({ page }) => {
  await page.clock.install();

  const requests: string[] = [];
  let pollStep = 0;

  const projects = Array.from({ length: 50 }, (_, i) => {
    if (i === 0) {
      return makeProject(0, {
        name: '正在导入的作品',
        chapter_count: 0,
        canon_fact_count: 0,
        latest_session: null,
        active_import_job: makeImportJob('proj-0', {
          status: 'running',
          chapters_done: 1,
          chapters_total: 4,
          proposals_extracted: 5,
        }),
      });
    }
    if (i === 1) {
      return makeProject(1, {
        name: '待决策作品',
        chapter_count: 3,
        latest_session: makeSession('proj-1', {
          stage: 'draft_choice',
          status: 'awaiting_choice',
          state: { current_chapter: 4 },
        }),
        active_import_job: null,
      });
    }
    return makeProject(i, {
      chapter_count: 2,
      latest_session: null,
      active_import_job: null,
    });
  });

  await page.route('**/health', (route) => json(route, { status: 'ok', version: 'test' }));
  await page.route('**/v1/**', async (route) => {
    const path = new URL(route.request().url()).pathname;
    requests.push(`${route.request().method()} ${path}`);

    if (path === '/v1/projects') {
      return json(route, projects);
    }
    if (path === '/v1/proj-0/cold_start/jobs/csj-proj-0') {
      pollStep += 1;
      if (pollStep === 1) {
        return json(route, makeImportJob('proj-0', {
          status: 'running',
          chapters_done: 2,
          chapters_total: 4,
          proposals_extracted: 11,
        }));
      }
      return json(route, makeImportJob('proj-0', {
        status: 'completed',
        chapters_done: 4,
        chapters_total: 4,
        proposals_extracted: 20,
        finished_at: '2026-12-28T00:01:00Z',
      }));
    }
    if (path === '/v1/projects/proj-0') {
      return json(route, makeProject(0, {
        name: '正在导入的作品',
        chapter_count: 4,
        canon_fact_count: 9,
        latest_session: null,
        active_import_job: null,
      }));
    }
    return json(route, []);
  });

  await page.goto('/studio');

  const importingCard = page.locator('.shelf-project-card', { hasText: '正在导入的作品' });
  const unrelatedCard = page.locator('.shelf-project-card', { hasText: '待决策作品' });

  await expect(importingCard.locator('.shelf-import-banner.status-running')).toContainText('正在导入：1/4 章');
  await expect(unrelatedCard.getByRole('button', { name: '比较候选' })).toBeEnabled();

  // Mount: 1 list request, 0 per-project requests.
  expect(requests).toEqual(['GET /v1/projects']);

  // Tick 1 (3s): exactly 1 import poll request for proj-0, 0 session requests, no loading flicker.
  requests.length = 0;
  await page.clock.runFor(3000);
  await expect(importingCard.locator('.shelf-import-banner.status-running')).toContainText('正在导入：2/4 章');
  await expect(page.getByText('正在同步')).toHaveCount(0);
  await expect(unrelatedCard.getByRole('button', { name: '比较候选' })).toBeEnabled();
  expect(requests).toEqual(['GET /v1/proj-0/cold_start/jobs/csj-proj-0']);

  // Tick 2 (3s): import completes -> refreshes only proj-0, updates chapter count, clears banner.
  requests.length = 0;
  await page.clock.runFor(3000);
  await expect(importingCard.locator('.shelf-import-banner')).toHaveCount(0);
  await expect(importingCard.locator('dd').first()).toHaveText('4');
  await expect(importingCard.getByRole('button', { name: '继续写作' })).toBeEnabled();
  await expect(page.getByText('正在同步')).toHaveCount(0);
  expect(requests).toEqual([
    'GET /v1/proj-0/cold_start/jobs/csj-proj-0',
    'GET /v1/projects/proj-0',
  ]);

  // No running imports remain -> timer stops (0 requests over the next 9 seconds).
  requests.length = 0;
  await page.clock.runFor(9000);
  expect(requests).toEqual([]);
});

test('closing ImportManuscriptModal without starting an import does not flicker cards or fire session requests', async ({ page }) => {
  const requests: string[] = [];
  const projects = [
    makeProject(0, {
      name: '稳定作品',
      chapter_count: 5,
      latest_session: makeSession('proj-0', { stage: 'draft_choice', status: 'awaiting_choice' }),
      active_import_job: null,
    }),
  ];

  await page.route('**/health', (route) => json(route, { status: 'ok', version: 'test' }));
  await page.route('**/v1/**', async (route) => {
    const path = new URL(route.request().url()).pathname;
    requests.push(`${route.request().method()} ${path}`);
    if (path === '/v1/projects') return json(route, projects);
    return json(route, []);
  });

  await page.goto('/studio');
  const card = page.locator('.shelf-project-card', { hasText: '稳定作品' });
  await expect(card.getByRole('button', { name: '比较候选' })).toBeEnabled();

  requests.length = 0;
  await page.getByRole('button', { name: '导入存量稿件' }).first().click();
  await page.getByRole('button', { name: '关闭导入窗口' }).click();

  await expect(page.getByText('正在同步')).toHaveCount(0);
  await expect(card.getByRole('button', { name: '比较候选' })).toBeEnabled();
  expect(requests).toEqual([]);
});

test('running import transitioning to error updates banner, refreshes only that project, and stops polling', async ({ page }) => {
  await page.clock.install();
  const requests: string[] = [];
  const projects = [
    makeProject(0, {
      name: '导入出错作品',
      chapter_count: 1,
      latest_session: null,
      active_import_job: makeImportJob('proj-0', {
        status: 'running',
        chapters_done: 1,
        chapters_total: 3,
      }),
    }),
    makeProject(1, {
      name: '正常作品',
      chapter_count: 6,
      latest_session: makeSession('proj-1', { stage: 'post_chapter', status: 'awaiting_choice' }),
      active_import_job: null,
    }),
  ];

  const errorJob = makeImportJob('proj-0', {
    status: 'error',
    chapters_done: 1,
    chapters_total: 3,
    error: 'RuntimeError: extraction failed',
    finished_at: '2026-12-28T00:01:00Z',
  });

  await page.route('**/health', (route) => json(route, { status: 'ok', version: 'test' }));
  await page.route('**/v1/**', async (route) => {
    const path = new URL(route.request().url()).pathname;
    requests.push(`${route.request().method()} ${path}`);
    if (path === '/v1/projects') return json(route, projects);
    if (path === '/v1/proj-0/cold_start/jobs/csj-proj-0') return json(route, errorJob);
    if (path === '/v1/projects/proj-0') {
      return json(route, makeProject(0, {
        name: '导入出错作品',
        chapter_count: 1,
        latest_session: null,
        active_import_job: errorJob,
      }));
    }
    return json(route, []);
  });

  await page.goto('/studio');
  const failingCard = page.locator('.shelf-project-card', { hasText: '导入出错作品' });
  const healthyCard = page.locator('.shelf-project-card', { hasText: '正常作品' });
  await expect(failingCard.locator('.shelf-import-banner.status-running')).toBeVisible();
  await expect(healthyCard.getByRole('button', { name: '核对本章' })).toBeEnabled();

  requests.length = 0;
  await page.clock.runFor(3000);

  await expect(failingCard.locator('.shelf-import-banner.status-error')).toBeVisible();
  await expect(healthyCard.getByRole('button', { name: '核对本章' })).toBeEnabled();
  await expect(page.getByText('正在同步')).toHaveCount(0);
  expect(requests).toEqual([
    'GET /v1/proj-0/cold_start/jobs/csj-proj-0',
    'GET /v1/projects/proj-0',
  ]);

  // No running imports left -> timer stops.
  requests.length = 0;
  await page.clock.runFor(9000);
  expect(requests).toEqual([]);
});
