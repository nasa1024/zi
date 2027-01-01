import { expect, test } from '@playwright/test';
import type { Route } from '@playwright/test';

async function json(route: Route, body: unknown, status = 200): Promise<void> {
  await route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });
}

function makeJob(overrides: Record<string, unknown> = {}) {
  return {
    job_id: 'csj_e2e_1',
    project_id: 'proj_imported',
    status: 'running',
    chapters_total: 2,
    chapters_done: 0,
    proposals_extracted: 0,
    dedup_dropped: 0,
    candidates_created: 0,
    auto_promoted: 0,
    staged_low: 0,
    queued_review: 0,
    error: null,
    started_at: '2026-12-28T00:00:00Z',
    finished_at: null,
    ...overrides,
  };
}

function toNodeBuffer(bytes: number[]): never {
  const nodeBuffer = (globalThis as unknown as { Buffer: { from(data: number[]): never } }).Buffer;
  return nodeBuffer.from(bytes);
}

// GB18030 / GBK bytes for "第一章 剑影\n陆天步入山门。\n\n第二章 试炼\n考核开始。"
const GBK_MANUSCRIPT_BYTES = toNodeBuffer([
  0xb5, 0xda, 0xd2, 0xbb, 0xd5, 0xc2, 0x20, 0xbd, 0xa3, 0xd3, 0xb0, 0x0a,
  0xc2, 0xbd, 0xcc, 0xec, 0xb2, 0xbd, 0xc8, 0xeb, 0xc9, 0xbd, 0xc3, 0xc5, 0xa1, 0xa3, 0x0a, 0x0a,
  0xb5, 0xda, 0xb6, 0xfe, 0xd5, 0xc2, 0x20, 0xca, 0xd4, 0xc1, 0xb6, 0x0a,
  0xbf, 0xbc, 0xba, 0xcb, 0xbf, 0xaa, 0xca, 0xbc, 0xa1, 0xa3,
]);

test('stateless preview creates zero projects on cancel, keeps metadata editable on back, and reuses project on import retry', async ({ page }) => {
  const createdPayloads: Record<string, unknown>[] = [];
  let previewCalls = 0;
  let importCalls = 0;
  const projects: Record<string, unknown>[] = [];

  await page.route('**/health', (route) => json(route, { status: 'ok', version: 'test' }));
  await page.route('**/v1/**', async (route) => {
    const req = route.request();
    const path = new URL(req.url()).pathname;

    if (path === '/v1/projects' && req.method() === 'GET') {
      return json(route, projects);
    }
    if (path === '/v1/projects' && req.method() === 'POST') {
      const payload = req.postDataJSON() as Record<string, unknown>;
      createdPayloads.push(payload);
      const created = {
        project_id: 'proj_imported',
        name: payload.name,
        genre: payload.genre,
        primary_genre: payload.primary_genre,
        content_language: payload.content_language,
        premise: '',
        db_path: '/tmp/proj_imported.db',
        created_at: '2026-12-28T00:00:00Z',
        chapter_count: 0,
        canon_fact_count: 0,
        archived: false,
      };
      projects.push(created);
      return json(route, created, 201);
    }
    if (path === '/v1/cold_start/preview' && req.method() === 'POST') {
      previewCalls += 1;
      return json(route, {
        chapters_total: 2,
        chapters: [
          { chapter_no: 1, title: '第一章 初入山门', chars: 120 },
          { chapter_no: 2, title: '第二章 试炼', chars: 150 },
        ],
      });
    }
    if (path === '/v1/proj_imported/cold_start/import' && req.method() === 'POST') {
      importCalls += 1;
      if (importCalls === 1) {
        return json(route, { detail: 'Internal Server Error' }, 500);
      }
      return json(route, makeJob({ status: 'completed', chapters_done: 2 }), 202);
    }
    if (path.endsWith('/cold_start/jobs')) return json(route, []);
    if (path.endsWith('/agent/sessions')) return json(route, []);
    return json(route, []);
  });

  await page.goto('/studio');

  // 1. Open modal, preview, and cancel -> zero projects created.
  await page.getByRole('button', { name: '导入存量稿件' }).first().click();
  await page.getByLabel('作品名称').fill('初稿标题');
  await page.getByLabel('正文内容（可直接粘贴或编辑）').fill('第一章 初入山门\n正文一。\n\n第二章 试炼\n正文二。');
  await page.getByRole('button', { name: '下一步：预览切章 →' }).click();

  await expect(page.getByRole('heading', { name: '确认切章预览' })).toBeVisible();
  expect(previewCalls).toBe(1);
  expect(createdPayloads).toHaveLength(0);

  // Cancel during preview -> zero projects on bookshelf.
  await page.getByRole('button', { name: '关闭导入窗口' }).click();
  await expect(page.locator('.shelf-project-card')).toHaveCount(0);
  expect(createdPayloads).toHaveLength(0);

  // 2. Open modal again, preview, click back, edit title/language/genre, preview again, and confirm.
  await page.getByRole('button', { name: '导入存量稿件' }).first().click();
  await page.getByLabel('作品名称').fill('旧书名');
  await page.getByLabel('正文内容（可直接粘贴或编辑）').fill('第一章 初入山门\n正文一。\n\n第二章 试炼\n正文二。');
  await page.getByRole('button', { name: '下一步：预览切章 →' }).click();
  await expect(page.getByRole('heading', { name: '确认切章预览' })).toBeVisible();

  await page.getByRole('button', { name: '← 返回修改' }).click();
  const titleInput = page.getByLabel('作品名称');
  const langSelect = page.getByLabel('作品语言');
  const genreSelect = page.getByLabel('作品类型');
  await expect(titleInput).toBeEnabled();
  await expect(langSelect).toBeEnabled();
  await expect(genreSelect).toBeEnabled();

  await titleInput.fill('Starlight Chronicle');
  await langSelect.selectOption('en-US');
  await genreSelect.selectOption('science_fiction');

  await page.getByRole('button', { name: '下一步：预览切章 →' }).click();
  await expect(page.getByRole('heading', { name: '确认切章预览' })).toBeVisible();
  expect(createdPayloads).toHaveLength(0);

  // First confirm: createProject succeeds, coldStartImport fails with 500.
  await page.getByRole('button', { name: '确认导入全部 2 章' }).click();
  await expect(page.getByRole('alert')).toBeVisible();
  expect(createdPayloads).toHaveLength(1);
  expect(createdPayloads[0]).toMatchObject({
    name: 'Starlight Chronicle',
    content_language: 'en-US',
    genre: 'science_fiction',
  });

  // Second confirm (retry): reuses created projectId without creating a second project.
  await page.getByRole('button', { name: '确认导入全部 2 章' }).click();
  await expect(page.getByText('导入完成')).toBeVisible();
  expect(createdPayloads).toHaveLength(1);
  expect(importCalls).toBe(2);
});

test('decodes GBK/GB18030 manuscripts cleanly and blocks binary/corrupted files with encoding alert', async ({ page }) => {
  let previewCalls = 0;
  await page.route('**/health', (route) => json(route, { status: 'ok', version: 'test' }));
  await page.route('**/v1/**', async (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path === '/v1/projects') return json(route, []);
    if (path === '/v1/cold_start/preview') {
      previewCalls += 1;
      return json(route, { chapters_total: 2, chapters: [] });
    }
    return json(route, []);
  });

  await page.goto('/studio');
  await page.getByRole('button', { name: '导入存量稿件' }).first().click();

  const fileInput = page.locator('input[type="file"]');

  // Upload GBK/GB18030 encoded Chinese novel.
  await fileInput.setInputFiles({
    name: '剑影.txt',
    mimeType: 'text/plain',
    buffer: GBK_MANUSCRIPT_BYTES,
  });

  const textarea = page.getByLabel('正文内容（可直接粘贴或编辑）');
  await expect(textarea).toHaveValue(/第一章 剑影/);
  await expect(textarea).toHaveValue(/第二章 试炼/);
  await expect(page.getByRole('alert')).toHaveCount(0);

  // Upload corrupted/binary bytes -> shows referenceEncodingIssue alert and blocks preview.
  await fileInput.setInputFiles({
    name: 'broken.txt',
    mimeType: 'text/plain',
    buffer: toNodeBuffer([0x00, 0x01, 0x02, 0xff, 0xfe, 0x00, 0x00, 0x89, 0x50, 0x4e, 0x47]),
  });

  await expect(page.getByRole('alert')).toContainText('文件编码无法识别，请另存为 UTF-8 后重试。');
  await expect(page.getByRole('button', { name: '下一步：预览切章 →' })).toBeDisabled();
  expect(previewCalls).toBe(0);
});

test('polling recovers from transient errors, exposes inline retry when exhausted, and sanitizes raw job errors', async ({ page }) => {
  await page.clock.install();

  let pollCount = 0;
  const failedProject = {
    project_id: 'proj_failed',
    name: '异常测试作品',
    genre: 'xuanhuan',
    primary_genre: 'xuanhuan',
    content_language: 'zh-CN',
    premise: '测试错误文案脱敏',
    db_path: '/tmp/proj_failed.db',
    created_at: '2026-12-28T00:00:00Z',
    chapter_count: 0,
    canon_fact_count: 0,
    archived: false,
  };

  const projects = [failedProject];

  await page.route('**/health', (route) => json(route, { status: 'ok', version: 'test' }));
  await page.route('**/v1/**', async (route) => {
    const req = route.request();
    const path = new URL(req.url()).pathname;

    if (path === '/v1/projects' && req.method() === 'GET') {
      return json(route, projects);
    }
    if (path === '/v1/projects' && req.method() === 'POST') {
      return json(route, {
        ...failedProject,
        project_id: 'proj_poll',
        name: '轮询恢复测试',
      }, 201);
    }
    if (path === '/v1/proj_failed/cold_start/jobs') {
      return json(route, [makeJob({
        job_id: 'csj_failed',
        project_id: 'proj_failed',
        status: 'error',
        error: "Traceback (most recent call last): sqlite3.OperationalError: database is locked",
      })]);
    }
    if (path === '/v1/cold_start/preview') {
      return json(route, {
        chapters_total: 2,
        chapters: [{ chapter_no: 1, title: '第一章', chars: 50 }],
      });
    }
    if (path === '/v1/proj_poll/cold_start/import') {
      return json(route, makeJob({ project_id: 'proj_poll', job_id: 'csj_poll', status: 'running', chapters_done: 0 }), 202);
    }
    if (path === '/v1/proj_poll/cold_start/jobs/csj_poll') {
      pollCount += 1;
      // Poll 1: transient failure -> should auto-retry and recover on Poll 2.
      if (pollCount === 1) {
        return route.abort('failed');
      }
      if (pollCount === 2) {
        return json(route, makeJob({ project_id: 'proj_poll', job_id: 'csj_poll', status: 'running', chapters_done: 1 }));
      }
      // Polls 3..7: 5 consecutive failures -> exhaust retries and show inline retry button.
      if (pollCount >= 3 && pollCount <= 7) {
        return route.abort('failed');
      }
      // Poll 8 (after clicking inline retry): completes!
      return json(route, makeJob({ project_id: 'proj_poll', job_id: 'csj_poll', status: 'completed', chapters_done: 2 }));
    }
    if (path.endsWith('/cold_start/jobs')) return json(route, []);
    if (path.endsWith('/agent/sessions')) return json(route, []);
    return json(route, []);
  });

  await page.goto('/studio');

  // Verify bookshelf error banner sanitizes raw backend error.
  const banner = page.locator('.shelf-import-banner.status-error');
  await expect(banner).toBeVisible();
  await expect(banner).not.toContainText('Traceback');
  await expect(banner).not.toContainText('sqlite3.OperationalError');
  await expect(banner).toContainText('导入失败：请查看详情');

  // Open failed job in modal and verify modal also sanitizes job.error.
  await banner.getByRole('button', { name: '查看进度' }).click();
  await expect(page.getByRole('alert')).toContainText('任务错误：导入任务执行失败，请稍后重试。');
  await expect(page.getByRole('alert')).not.toContainText('sqlite3');
  await page.getByRole('button', { name: '关闭导入窗口' }).click();

  // Now start a new import to test polling auto-recovery and manual retry.
  await page.getByRole('button', { name: '导入存量稿件' }).click();
  await page.getByLabel('作品名称').fill('轮询恢复测试');
  await page.getByLabel('正文内容（可直接粘贴或编辑）').fill('第一章 开头\n测试正文。');
  await page.getByRole('button', { name: '下一步：预览切章 →' }).click();
  await page.getByRole('button', { name: '确认导入全部 2 章' }).click();
  await expect(page.getByText('导入与抽取进行中…')).toBeVisible();

  // Poll 1 fails -> transient warning appears.
  await page.clock.runFor(1300);
  await expect(page.getByRole('status')).toContainText('正在自动重试 1/5');

  // Poll 2 succeeds -> warning clears and progress updates to 1/2.
  await page.clock.runFor(2500);
  await expect(page.getByText('1 / 2 章（50%）')).toBeVisible();
  await expect(page.getByRole('status')).toHaveCount(0);

  // Polls 3..7 fail (5 consecutive failures) -> retries exhaust and inline retry button appears.
  await page.clock.runFor(1300); // fail 1
  await expect(page.getByRole('status')).toContainText('正在自动重试 1/5');
  await page.clock.runFor(2500); // fail 2
  await expect(page.getByRole('status')).toContainText('正在自动重试 2/5');
  await page.clock.runFor(5000); // fail 3
  await expect(page.getByRole('status')).toContainText('正在自动重试 3/5');
  await page.clock.runFor(9700); // fail 4
  await expect(page.getByRole('status')).toContainText('正在自动重试 4/5');
  await page.clock.runFor(10100); // fail 5 -> exhausted

  const retryBtn = page.getByRole('button', { name: '重试获取进度' });
  await expect(retryBtn).toBeVisible();

  // Click inline retry -> restarts polling without closing modal, completes on Poll 8.
  await retryBtn.click();
  await page.clock.runFor(1300);
  await expect(page.getByText('导入完成')).toBeVisible();
  await expect(page.getByText('2 / 2 章（100%）')).toBeVisible();
});

test('ImportManuscriptModal chapter preview list is keyboard focusable and scrollable via ScrollableRegion', async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 800 });

  const manyChapters = Array.from({ length: 24 }, (_, idx) => ({
    chapter_no: idx + 1,
    title: `第 ${idx + 1} 章 漫长旅途的站点`,
    chars: 3000 + idx * 120,
  }));

  await page.route('**/health', (route) => json(route, { status: 'ok', version: 'test' }));
  await page.route('**/v1/**', async (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path === '/v1/projects') return json(route, []);
    if (path === '/v1/cold_start/preview') {
      return json(route, {
        chapters_total: manyChapters.length,
        chapters: manyChapters,
      });
    }
    return json(route, []);
  });

  await page.goto('/studio');
  await page.getByRole('button', { name: '导入存量稿件' }).first().click();
  await page.getByLabel('作品名称').fill('长篇键盘滚动测试');
  await page.getByLabel('正文内容（可直接粘贴或编辑）').fill('第一章 启程\n测试正文。');
  await page.getByRole('button', { name: '下一步：预览切章 →' }).click();

  await expect(page.getByRole('heading', { name: '确认切章预览' })).toBeVisible();

  const previewRegion = page.getByRole('region', { name: '切章预览列表' });
  await expect(previewRegion).toBeVisible();
  await expect(previewRegion).toHaveAttribute('tabindex', '0');

  // Verify the container actually overflows vertically.
  const dimensions = await previewRegion.evaluate((el) => ({
    scrollHeight: el.scrollHeight,
    clientHeight: el.clientHeight,
    scrollTop: el.scrollTop,
  }));
  expect(dimensions.scrollHeight).toBeGreaterThan(dimensions.clientHeight);
  expect(dimensions.scrollTop).toBe(0);

  // Focus via keyboard Tab from the close button and scroll with PageDown.
  const closeBtn = page.getByRole('button', { name: '关闭导入窗口' });
  await closeBtn.focus();
  await page.keyboard.press('Tab');
  await expect(previewRegion).toBeFocused();

  const outlineStyle = await previewRegion.evaluate((el) => getComputedStyle(el).outlineStyle);
  expect(outlineStyle).not.toBe('none');

  await previewRegion.press('PageDown');
  await expect.poll(() => previewRegion.evaluate((el) => el.scrollTop)).toBeGreaterThan(0);

  // Tab moves smoothly to the auto-promote checkbox next.
  await page.keyboard.press('Tab');
  await expect(page.locator('.nf-import-checkbox input[type="checkbox"]')).toBeFocused();
});
