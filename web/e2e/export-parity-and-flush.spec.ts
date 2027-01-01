import { expect, test } from '@playwright/test';
import type { Page, Route } from '@playwright/test';

const activeProject = {
  project_id: 'active-book',
  name: '山海长歌',
  genre: '仙侠',
  primary_genre: '仙侠',
  premise: '少年持剑渡海，寻找失落星图。',
  db_path: '/tmp/active-book.db',
  created_at: '2026-08-30T08:00:00Z',
  chapter_count: 4,
  canon_fact_count: 12,
  archived: false,
  content_language: 'zh-CN',
};

const archivedProject = {
  project_id: 'archived-book',
  name: '旧城手记',
  genre: '悬疑',
  primary_genre: '悬疑',
  premise: '一封尘封十年的旧信重现人间。',
  db_path: '/tmp/archived-book.db',
  created_at: '2026-08-20T08:00:00Z',
  chapter_count: 6,
  canon_fact_count: 15,
  archived: true,
  content_language: 'zh-CN',
};

const emptyStoryMap = {
  plan: {
    id: 'plan-1',
    version: 1,
    title: '山海长歌',
    premise: activeProject.premise,
    ending_direction: '归海点灯',
    status: 'active',
  },
  arcs: [],
  volumes: [],
  chapters: [
    {
      chapter: 4,
      title: '灯塔来客',
      goal: '接过海图',
      status: 'drafted',
      plan_version: 1,
      locked: false,
    },
  ],
};

const chapterContract = {
  chapter: 4,
  title: '灯塔来客',
  goal: '接过海图',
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

async function json(route: Route, body: unknown, status = 200): Promise<void> {
  await route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });
}

test('bookshelf active and archived cards expose DOCX/EPUB and show success/error banners', async ({ page }) => {
  let exportFail = false;
  const exportRequests: string[] = [];

  await page.route('**/health', (route) => json(route, { status: 'ok', version: 'test' }));
  await page.route('**/v1/**', async (route) => {
    const url = new URL(route.request().url());
    const path = url.pathname;
    if (path === '/v1/projects') return json(route, [activeProject, archivedProject]);
    if (path.endsWith('/agent/sessions')) return json(route, []);
    if (path.endsWith('/cold_start/jobs')) return json(route, []);
    if (path.endsWith('/export')) {
      exportRequests.push(`${path}${url.search}`);
      if (exportFail) {
        return json(route, { detail: '导出服务暂不可用' }, 500);
      }
      const format = url.searchParams.get('format') ?? 'docx';
      return route.fulfill({
        status: 200,
        headers: {
          'Content-Type': format === 'epub'
            ? 'application/epub+zip'
            : 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
          'Content-Disposition': `attachment; filename="book.${format}"; filename*=UTF-8''%E5%B1%B1%E6%B5%B7%E9%95%BF%E6%AD%8C.${format}`,
        },
        body: 'PK\x03\x04',
      });
    }
    return json(route, []);
  });

  await page.goto('/studio');

  const activeCard = page.locator('article.project-book', { hasText: '山海长歌' });
  await activeCard.getByRole('button', { name: '导出', exact: true }).click();

  const menu = page.getByRole('menu');
  await expect(menu.getByRole('menuitem', { name: /全书 Markdown \(\.md\)/ })).toBeVisible();
  await expect(menu.getByRole('menuitem', { name: /全书纯文本 \(\.txt\)/ })).toBeVisible();
  await expect(menu.getByRole('menuitem', { name: /全书 Word 文档 \(\.docx\)/ })).toBeVisible();
  await expect(menu.getByRole('menuitem', { name: /全书电子书 \(\.epub\)/ })).toBeVisible();
  await expect(menu).not.toContainText('Story Bible');

  await menu.getByRole('menuitem', { name: /全书 Word 文档 \(\.docx\)/ }).click();
  await expect(page.locator('.shelf-status-banner[role="status"]')).toContainText('已开始下载：山海长歌.docx');
  expect(exportRequests[0]).toContain('/v1/active-book/export?format=docx&scope=book&include_bible=true');

  // Switch to archived filter and verify archived card has EPUB + error alert
  await page.getByLabel('筛选作品状态').selectOption('archived');
  const archivedCard = page.locator('article.project-book', { hasText: '旧城手记' });
  await archivedCard.getByRole('button', { name: '导出', exact: true }).click();
  const archivedMenu = page.getByRole('menu');
  await expect(archivedMenu.getByRole('menuitem', { name: /全书 Word 文档 \(\.docx\)/ })).toBeVisible();
  await expect(archivedMenu.getByRole('menuitem', { name: /全书电子书 \(\.epub\)/ })).toBeVisible();
  await expect(archivedMenu).not.toContainText('Story Bible');

  exportFail = true;
  await archivedMenu.getByRole('menuitem', { name: /全书电子书 \(\.epub\)/ }).click();
  await page.keyboard.press('Escape');
  await expect(page.locator('.shelf-session-warning[role="alert"]')).toContainText('服务暂时开小差');
});

async function setupWritingMock(
  page: Page,
  options: { saveStatus?: number } = {},
) {
  let savedDraftText = '旧正文内容';
  const callOrder: string[] = [];

  await page.route('**/health', (route) => json(route, { status: 'ok', version: 'test' }));
  await page.route('**/v1/**', async (route) => {
    const req = route.request();
    const url = new URL(req.url());
    const path = url.pathname;

    if (path === '/v1/projects/active-book') return json(route, activeProject);
    if (path === '/v1/active-book/story-map') return json(route, emptyStoryMap);
    if (path === '/v1/active-book/chapters/4/contract') return json(route, chapterContract);
    if (path === '/v1/active-book/chapters/4/alignment') return json(route, null);
    if (path === '/v1/active-book/chapters/4/plan-versions') return json(route, []);
    if (path === '/v1/active-book/chapters/4/draft/revisions') {
      return json(route, { chapter: 4, total: 0, limit: 20, offset: 0, revisions: [] });
    }
    if (path === '/v1/active-book/pipeline/runs') return json(route, []);
    if (path === '/v1/active-book/agent/sessions') return json(route, []);
    if (path === '/v1/active-book/chapters/4/draft') {
      if (req.method() === 'PATCH') {
        callOrder.push('save');
        const status = options.saveStatus ?? 200;
        if (status === 409) {
          return json(route, { detail: 'revision conflict' }, 409);
        }
        if (status >= 400) {
          return json(route, { detail: '磁盘写入失败' }, status);
        }
        const payload = req.postDataJSON() as { draft_text: string };
        savedDraftText = payload.draft_text;
        return json(route, {
          chapter: 4,
          draft_text: savedDraftText,
          word_count: savedDraftText.length,
          revision_id: 'rev-2',
          revision_round: 2,
        });
      }
      return json(route, {
        chapter: 4,
        draft_text: savedDraftText,
        word_count: savedDraftText.length,
        revision_id: 'rev-1',
        revision_round: 1,
      });
    }
    if (path === '/v1/active-book/export') {
      callOrder.push('export');
      return route.fulfill({
        status: 200,
        headers: {
          'Content-Type': 'text/markdown; charset=utf-8',
          'Content-Disposition': "attachment; filename=\"ch4.md\"; filename*=UTF-8''%E5%B1%B1%E6%B5%B7%E9%95%BF%E6%AD%8C-ch4.md",
        },
        body: `# 第 4 章\n\n${savedDraftText}`,
      });
    }
    return json(route, []);
  });

  return {
    callOrder,
    getSavedDraftText: () => savedDraftText,
  };
}

test('writing workspace flushes dirty edits before exporting and confirms download', async ({ page }) => {
  const mock = await setupWritingMock(page);

  await page.goto('/studio/active-book/write/4');
  const textarea = page.getByLabel('第 4 章正文');
  await expect(textarea).toHaveValue('旧正文内容');

  // Edit and immediately export before the 2-second autosave debounce fires.
  await textarea.fill('最新修订的第四章正文');
  await page.getByRole('button', { name: '导出', exact: true }).click();
  const menu = page.getByRole('menu');
  await expect(menu).not.toContainText('Story Bible');
  await menu.getByRole('menuitem', { name: /导出第 4 章 \(\.md\)/ }).click();

  await expect(page.locator('#writing-edit-lock-note')).toContainText('已开始下载：山海长歌-ch4.md');
  expect(mock.callOrder).toEqual(['save', 'export']);
  expect(mock.getSavedDraftText()).toBe('最新修订的第四章正文');
});

test('writing workspace aborts export and shows alert banner when save fails with 409 conflict', async ({ page }) => {
  const mock = await setupWritingMock(page, { saveStatus: 409 });

  await page.goto('/studio/active-book/write/4');
  const textarea = page.getByLabel('第 4 章正文');
  await expect(textarea).toHaveValue('旧正文内容');

  await textarea.fill('存在冲突的未保存修改');
  await page.getByRole('button', { name: '导出', exact: true }).click();
  await page.getByRole('menuitem', { name: /导出第 4 章 \(\.md\)/ }).click();

  await expect(page.locator('.workspace-banner[role="alert"]')).toContainText('服务端已产生更新的正文修订');
  expect(mock.callOrder).toEqual(['save']);
});
