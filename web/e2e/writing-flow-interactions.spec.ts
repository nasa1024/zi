import { expect, test } from '@playwright/test';
import type { Page, Route } from '@playwright/test';

const project = {
  project_id: 'flow-book',
  name: '流程验证书',
  genre: '悬疑',
  db_path: '/tmp/flow-book.db',
  created_at: '2026-08-30T08:00:00Z',
  chapter_count: 4,
  canon_fact_count: 9,
  archived: false,
  content_language: 'zh-CN',
};

const candidateTexts = [
  '稿 A：林默在潮汐钟下拆开了第一封来自明天的信。',
  '稿 B：末班车进站时，所有乘客都忘记了自己的名字。',
  '稿 C：广播只播报明天的失踪者，而第一个名字是林默。',
];

const alignmentReport = {
  chapter: 4,
  goal_score: 0.94,
  beat_score: 0.9,
  arc_score: 0.88,
  volume_score: 0.91,
  reveal_score: 1,
  divergence_score: 0.08,
  level: 'normal',
  recommended_plan_action: 'keep',
  decision: '正文与章节契约一致，可按原路线继续。',
  hard_reveal: false,
  detail: {},
  evidence_spans: [],
};

interface ApiState {
  currentDraft: string;
  currentRevision: string;
  selectedCandidate: number;
  includeCompletedRun: boolean;
  generationStarted: boolean;
  backgroundRunStatus: 'running' | 'completed';
  runPolls: number;
}

function candidateList(winnerIndex: number) {
  return candidateTexts.map((draftText, index) => ({
    index,
    draft_text: draftText,
    length: draftText.length,
    score: 8.8 - index * 0.2,
    quality_score: 8.8 - index * 0.2,
    hard_blocks: 0,
    plan_blocks: 0,
    contract_score: 0.94 - index * 0.03,
    arc_progress_score: 0.9 - index * 0.03,
    proposal_count: 2,
    is_winner: index === winnerIndex,
  }));
}

function completedRunDetail(
  winnerIndex: number,
  selectedBy: 'auto' | 'human',
  runId = 'run-completed-4',
) {
  return {
    run_id: runId,
    chapter: 4,
    status: 'completed',
    started_at: '2026-08-30T08:10:00Z',
    finished_at: '2026-08-30T08:11:00Z',
    word_count: candidateTexts[winnerIndex].length,
    quality_score: 9,
    draft_text: candidateTexts[winnerIndex],
    candidates: candidateList(winnerIndex),
    winner_index: winnerIndex,
    selected_by: selectedBy,
    alignment_report: alignmentReport,
  };
}

async function json(route: Route, body: unknown, status = 200): Promise<void> {
  await route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });
}

async function mockWritingApi(page: Page, overrides: Partial<ApiState> = {}): Promise<ApiState> {
  const state: ApiState = {
    currentDraft: candidateTexts[0],
    currentRevision: 'revision-4-auto',
    selectedCandidate: 0,
    includeCompletedRun: true,
    generationStarted: false,
    backgroundRunStatus: 'running',
    runPolls: 0,
    ...overrides,
  };

  await page.route('**/health', (route) => json(route, { status: 'ok', version: 'test' }));
  await page.route('**/v1/**', async (route) => {
    const path = new URL(route.request().url()).pathname;
    const method = route.request().method();

    if (path === '/v1/projects/flow-book') return json(route, project);
    if (path === '/v1/flow-book/story-map') {
      return json(route, {
        plan: null,
        arcs: [],
        volumes: [],
        chapters: [
          { chapter: 4, title: '潮汐钟', goal: '读懂来自未来的信', status: 'drafted', plan_version: 2, locked: false },
          { chapter: 5, title: '失名列车', goal: '找回被抹去的名字', status: 'planned', plan_version: 2, locked: false },
        ],
      });
    }
    if (path === '/v1/flow-book/chapter-cards') {
      return json(route, [
        { chapter: 4, title: '潮汐钟', goal: '读懂来自未来的信', status: 'drafted', plan_version: 2 },
        { chapter: 5, title: '失名列车', goal: '找回被抹去的名字', status: 'planned', plan_version: 2 },
      ]);
    }
    if (path === '/v1/flow-book/chapters/4/draft' && method === 'GET') {
      return json(route, {
        chapter: 4,
        revision_id: state.currentRevision,
        revision_round: 2,
        draft_text: state.currentDraft,
        word_count: state.currentDraft.length,
      });
    }
    if (path === '/v1/flow-book/chapters/4/contract') {
      return json(route, { detail: 'not found' }, 404);
    }
    if (path === '/v1/flow-book/chapters/4/alignment') return json(route, alignmentReport);
    if (path === '/v1/flow-book/chapters/4/plan-versions') return json(route, []);
    if (path === '/v1/flow-book/pipeline/runs') {
      state.runPolls += 1;
      if (state.generationStarted) {
        return json(route, [{
          run_id: 'run-background-4',
          chapter: 4,
          status: state.backgroundRunStatus,
          started_at: '2026-08-30T09:00:00Z',
          finished_at: state.backgroundRunStatus === 'completed'
            ? '2026-08-30T09:01:00Z'
            : null,
        }]);
      }
      return json(route, state.includeCompletedRun ? [{
        run_id: 'run-completed-4',
        chapter: 4,
        status: 'completed',
        started_at: '2026-08-30T08:10:00Z',
        finished_at: '2026-08-30T08:11:00Z',
      }] : []);
    }
    if (path === '/v1/flow-book/pipeline/runs/run-completed-4' && method === 'GET') {
      return json(
        route,
        completedRunDetail(state.selectedCandidate, state.selectedCandidate === 0 ? 'auto' : 'human'),
      );
    }
    if (path === '/v1/flow-book/pipeline/runs/run-background-4' && method === 'GET') {
      return json(
        route,
        completedRunDetail(state.selectedCandidate, 'auto', 'run-background-4'),
      );
    }
    if (
      path === '/v1/flow-book/pipeline/runs/run-completed-4/select-candidate'
      && method === 'POST'
    ) {
      const body = route.request().postDataJSON() as { candidate_index: number };
      state.selectedCandidate = body.candidate_index;
      state.currentDraft = candidateTexts[state.selectedCandidate];
      state.currentRevision = `revision-4-human-${state.selectedCandidate}`;
      return json(route, completedRunDetail(state.selectedCandidate, 'human'));
    }
    if (path.endsWith('/agent/sessions') || path.endsWith('/volumes')) return json(route, []);

    return json(route, { detail: `unmocked request: ${method} ${path}` }, 404);
  });

  return state;
}

test('dirty navigation stays on the chapter until the author explicitly leaves', async ({ page }) => {
  await mockWritingApi(page);
  await page.goto('/studio/flow-book/write/4?session=checkpoint-42');

  const editor = page.getByRole('textbox', { name: '第 4 章正文' });
  await editor.fill(`${candidateTexts[0]}\n作者新增了一句。`);
  const planLink = page.locator('.workspace-primary-nav a[href*="/plan"]');
  await planLink.click();

  const guard = page.getByRole('dialog', { name: '当前工作还没有安全落盘' });
  await expect(guard).toBeVisible();
  await expect(guard).toContainText('正文还有未保存修改');
  await expect(page).toHaveURL('/studio/flow-book/write/4?session=checkpoint-42');

  await guard.getByRole('button', { name: '留在本章' }).click();
  await expect(guard).toBeHidden();
  await expect(page).toHaveURL('/studio/flow-book/write/4?session=checkpoint-42');

  await planLink.click();
  await guard.getByRole('button', { name: '仍然离开' }).click();
  await expect(page).toHaveURL('/studio/flow-book/plan?session=checkpoint-42');
});

test('adoption advances candidates to proofread and keep advances to continue', async ({ page }) => {
  await mockWritingApi(page);
  await page.goto('/studio/flow-book/write/4?session=checkpoint-42#candidates');

  await expect(page.locator('.story-flow-item[data-step="select"] a')).toHaveAttribute('aria-current', 'step');
  const candidateCards = page.locator('#candidates .writing-candidate-card');
  const selectRequest = page.waitForRequest((request) => (
    new URL(request.url()).pathname === '/v1/flow-book/pipeline/runs/run-completed-4/select-candidate'
    && request.method() === 'POST'
  ));
  await candidateCards.nth(1).getByRole('button', { name: '采用此稿' }).click();
  expect((await selectRequest).postDataJSON()).toEqual({ candidate_index: 1 });

  await expect(page).toHaveURL('/studio/flow-book/write/4?session=checkpoint-42#proofread');
  await expect(page.locator('.story-flow-item[data-step="proofread"] a')).toHaveAttribute('aria-current', 'step');
  await expect(page.getByRole('textbox', { name: '第 4 章正文' })).toHaveValue(candidateTexts[1]);

  await page.getByRole('button', { name: '保持原计划' }).click();
  await expect(page).toHaveURL('/studio/flow-book/write/4?session=checkpoint-42#continue');
  await expect(page.locator('.story-flow-item[data-step="continue"]')).toHaveClass(/is-current/);
  await expect(page.getByRole('status')).toContainText('校对完成：保持原计划，可以继续下一章');
});

test('workspace, flow rail, and chapter navigation retain the checkpoint session', async ({ page }) => {
  await mockWritingApi(page);
  await page.goto('/studio/flow-book/write/4?session=checkpoint-42');

  const primaryHrefs = await page.locator('.workspace-primary-nav a').evaluateAll((links) => (
    links.map((link) => link.getAttribute('href'))
  ));
  expect(primaryHrefs).toHaveLength(5);
  expect(primaryHrefs.every((href) => href?.includes('?session=checkpoint-42'))).toBe(true);

  const railHrefs = await page.locator('.story-flow-link').evaluateAll((links) => (
    links.slice(1).map((link) => link.getAttribute('href'))
  ));
  expect(railHrefs.every((href) => href?.includes('?session=checkpoint-42'))).toBe(true);

  const chapterHrefs = await page.locator('.story-spine a[href*="/write/"]').evaluateAll((links) => (
    links.map((link) => link.getAttribute('href'))
  ));
  expect(chapterHrefs.length).toBeGreaterThan(0);
  expect(chapterHrefs.every((href) => href?.includes('?session=checkpoint-42'))).toBe(true);

  await page.locator('.workspace-primary-nav a[href*="/world"]').click();
  await expect(page).toHaveURL('/studio/flow-book/world?session=checkpoint-42');
});

test('a new generation keeps the previous candidates visible and temporarily read-only', async ({ page }) => {
  await page.addInitScript(() => {
    const runtime = window as typeof window & { __failPipeline?: () => void };
    const originalFetch = window.fetch.bind(window);
    let rejectPipeline: ((reason?: unknown) => void) | null = null;
    runtime.__failPipeline = () => rejectPipeline?.(new TypeError('synthetic stream failure'));
    window.fetch = ((input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === 'string'
        ? input
        : input instanceof URL
          ? input.href
          : input.url;
      if (url.includes('/pipeline/run/stream')) {
        return new Promise<Response>((_resolve, reject) => { rejectPipeline = reject; });
      }
      return originalFetch(input, init);
    }) as typeof window.fetch;
  });
  await mockWritingApi(page);
  await page.goto('/studio/flow-book/write/4#candidates');

  const comparison = page.locator('#candidates');
  const candidateCards = comparison.locator('.writing-candidate-card');
  await expect(candidateCards).toHaveCount(3);

  await page.getByRole('button', { name: /生成候选/ }).click();
  await expect(candidateCards).toHaveCount(3);
  await expect(comparison).toContainText('新候选生成中');
  await expect(comparison.getByRole('button', { name: '只读，不可采用' })).toHaveCount(3);

  await page.evaluate(() => {
    (window as typeof window & { __failPipeline?: () => void }).__failPipeline?.();
  });
  await expect(page.getByRole('alert')).toContainText('生成失败');
  await expect(page.getByRole('alert')).not.toContainText('synthetic stream failure');
  await expect(candidateCards).toHaveCount(3);
  await expect(comparison.getByText('新候选生成中')).toBeHidden();
  await expect(comparison.getByRole('button', { name: '采用此稿' })).toHaveCount(2);
});

test('refresh recovers a persisted run, locks duplicates, and reconciles through completion', async ({ page }) => {
  let streamRequests = 0;
  page.on('request', (request) => {
    if (new URL(request.url()).pathname.endsWith('/pipeline/run/stream')) streamRequests += 1;
  });
  const state = await mockWritingApi(page, {
    includeCompletedRun: false,
    generationStarted: true,
    backgroundRunStatus: 'running',
  });
  await page.goto('/studio/flow-book/write/4');

  const lockedGenerate = page.getByRole('button', { name: '正在确认后台结果' });
  await expect(lockedGenerate).toBeDisabled();
  await expect(page.getByRole('alert')).toContainText('检测到刷新前尚未结束的后台任务');
  await expect(page.getByRole('status')).toContainText('已恢复后台生成对账');
  await lockedGenerate.evaluate((button) => { (button as HTMLButtonElement).click(); });
  expect(streamRequests).toBe(0);

  await expect.poll(() => state.runPolls, { timeout: 5_000 }).toBeGreaterThan(1);
  state.currentDraft = candidateTexts[2];
  state.currentRevision = 'revision-background-complete';
  state.selectedCandidate = 2;
  state.backgroundRunStatus = 'completed';

  await expect(page.getByRole('button', { name: /生成候选/ })).toBeEnabled({ timeout: 8_000 });
  await expect(page.getByRole('textbox', { name: '第 4 章正文' })).toHaveValue(candidateTexts[2]);
  await expect(page).toHaveURL('/studio/flow-book/write/4#candidates');
  await expect(page.getByRole('alert')).toContainText('刷新前的后台任务已完成，最新结果已同步');
  expect(streamRequests).toBe(0);
});

test('stopping the page wait keeps duplicate generation locked while the backend run is active', async ({ page }) => {
  await page.addInitScript(() => {
    const runtime = window as typeof window & { __pipelineAttempts?: number };
    const originalFetch = window.fetch.bind(window);
    runtime.__pipelineAttempts = 0;
    window.fetch = ((input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === 'string'
        ? input
        : input instanceof URL
          ? input.href
          : input.url;
      if (url.includes('/pipeline/run/stream')) {
        runtime.__pipelineAttempts = (runtime.__pipelineAttempts ?? 0) + 1;
        return new Promise<Response>((_resolve, reject) => {
          const abort = (): void => reject(new DOMException('The operation was aborted.', 'AbortError'));
          if (init?.signal?.aborted) {
            abort();
            return;
          }
          init?.signal?.addEventListener('abort', abort, { once: true });
        });
      }
      return originalFetch(input, init);
    }) as typeof window.fetch;
  });
  const state = await mockWritingApi(page, { includeCompletedRun: false });
  await page.goto('/studio/flow-book/write/4');

  await page.getByRole('button', { name: /生成候选/ }).click();
  const stopButton = page.getByRole('button', { name: '停止等待' });
  await expect(stopButton).toBeVisible();
  state.generationStarted = true;
  await stopButton.click();

  const lockedGenerate = page.getByRole('button', { name: '正在确认后台结果' });
  await expect(lockedGenerate).toBeDisabled();
  await expect(page.getByRole('status')).toContainText(
    '页面已停止等待；后台仍在生成，本章暂不可重复运行',
    { timeout: 5_000 },
  );

  await lockedGenerate.evaluate((button) => { (button as HTMLButtonElement).click(); });
  await page.waitForTimeout(100);
  const attempts = await page.evaluate(() => (
    window as typeof window & { __pipelineAttempts?: number }
  ).__pipelineAttempts);
  expect(attempts).toBe(1);
  expect(state.runPolls).toBeGreaterThan(1);
});

async function mockBlankChapterApi(page: Page, options: {
  initialRevision?: string | null;
  initialText?: string;
  initialRound?: number;
  conflictOnce?: boolean;
} = {}) {
  const state = {
    revisionId: options.initialRevision ?? null as string | null,
    revisionRound: options.initialRound ?? -1,
    draftText: options.initialText ?? '',
    conflictOnce: options.conflictOnce ?? false,
    patchCalls: [] as Array<{ draft_text: string; base_revision_id: string | null }>,
  };

  await page.route('**/health', (route) => json(route, { status: 'ok', version: 'test' }));
  await page.route('**/v1/**', async (route) => {
    const path = new URL(route.request().url()).pathname;
    const method = route.request().method();

    if (path === '/v1/projects/flow-book') return json(route, project);
    if (path === '/v1/flow-book/story-map') {
      return json(route, {
        plan: null,
        arcs: [],
        volumes: [],
        chapters: [
          { chapter: 4, title: '潮汐钟', goal: '读懂来自未来的信', status: 'drafted', plan_version: 2, locked: false },
          { chapter: 5, title: '失名列车', goal: '找回被抹去的名字', status: 'planned', plan_version: 2, locked: false },
        ],
      });
    }
    if (path === '/v1/flow-book/chapter-cards') {
      return json(route, [
        { chapter: 4, title: '潮汐钟', goal: '读懂来自未来的信', status: 'drafted', plan_version: 2 },
        { chapter: 5, title: '失名列车', goal: '找回被抹去的名字', status: 'planned', plan_version: 2 },
      ]);
    }
    if (path === '/v1/flow-book/chapters/5/draft' && method === 'GET') {
      return json(route, {
        chapter: 5,
        revision_id: state.revisionId,
        revision_round: state.revisionRound,
        draft_text: state.draftText,
        word_count: state.draftText.length,
        status: state.revisionId ? 'draft' : 'empty',
      });
    }
    if (path === '/v1/flow-book/chapters/5/draft' && method === 'PATCH') {
      const body = route.request().postDataJSON() as {
        draft_text: string;
        base_revision_id: string | null;
      };
      state.patchCalls.push(body);
      if (state.conflictOnce) {
        state.conflictOnce = false;
        state.revisionId = 'rev-server-newer';
        state.revisionRound = 1;
        state.draftText = '另一标签页保存的新版本正文。';
        return json(route, {
          error: {
            code: 'conflict',
            message: '草稿已产生新修订，请刷新后再保存',
            details: {
              expected_revision_id: body.base_revision_id,
              current_revision_id: state.revisionId,
            },
          },
        }, 409);
      }
      state.revisionRound = state.revisionId == null ? 0 : state.revisionRound + 1;
      state.revisionId = `rev-5-r${state.revisionRound}`;
      state.draftText = body.draft_text;
      return json(route, {
        chapter: 5,
        revision_id: state.revisionId,
        revision_round: state.revisionRound,
        draft_text: state.draftText,
        word_count: state.draftText.length,
        status: 'draft',
        alignment_status: 'stale',
      });
    }
    if (path === '/v1/flow-book/chapters/5/contract') return json(route, { detail: 'not found' }, 404);
    if (path === '/v1/flow-book/chapters/5/alignment') return json(route, { detail: 'not found' }, 404);
    if (path === '/v1/flow-book/chapters/5/plan-versions') return json(route, []);
    if (path === '/v1/flow-book/pipeline/runs') return json(route, []);
    if (path.endsWith('/agent/sessions') || path.endsWith('/volumes')) return json(route, []);

    return json(route, { detail: `unmocked request: ${method} ${path}` }, 404);
  });

  return state;
}

test('blank chapter opens unlocked and autosaves after 2s idle with null base_revision_id', async ({ page }) => {
  const state = await mockBlankChapterApi(page);
  await page.goto('/studio/flow-book/write/5');

  const editor = page.getByRole('textbox', { name: '第 5 章正文' });
  await expect(editor).toBeEditable();
  await expect(editor).not.toHaveAttribute('readonly', '');

  await editor.fill('第五章手写开篇：列车在浓雾中停靠。');
  const backupBeforeSave = await page.evaluate(() => window.localStorage.getItem('zi:draft-backup:flow-book:5'));
  expect(backupBeforeSave).toContain('第五章手写开篇');

  await expect.poll(() => state.patchCalls.length, { timeout: 5_000 }).toBe(1);
  expect(state.patchCalls[0]).toEqual({
    draft_text: '第五章手写开篇：列车在浓雾中停靠。',
    base_revision_id: null,
  });

  await expect(page.getByRole('status')).toContainText('第 0 次修订已自动同步');
  const backupAfterSave = await page.evaluate(() => window.localStorage.getItem('zi:draft-backup:flow-book:5'));
  expect(backupAfterSave).toBeNull();
});

test('Cmd/Ctrl+S cancels pending debounce and saves immediately', async ({ page }) => {
  const state = await mockBlankChapterApi(page);
  await page.goto('/studio/flow-book/write/5');

  const editor = page.getByRole('textbox', { name: '第 5 章正文' });
  await editor.fill('快捷键立即保存的正文。');
  await editor.press('Control+s');

  await expect.poll(() => state.patchCalls.length, { timeout: 1_500 }).toBe(1);
  expect(state.patchCalls[0]).toEqual({
    draft_text: '快捷键立即保存的正文。',
    base_revision_id: null,
  });
  await page.waitForTimeout(2_300);
  expect(state.patchCalls).toHaveLength(1);
});

test('reloading with unsaved localStorage backup shows recovery prompt and restores text', async ({ page }) => {
  await mockBlankChapterApi(page);
  await page.addInitScript(() => {
    if (!window.sessionStorage.getItem('seeded-backup')) {
      window.localStorage.setItem(
        'zi:draft-backup:flow-book:5',
        JSON.stringify({
          text: '崩溃前抢救回来的未同步正文。',
          updatedAt: '2026-12-21T10:00:00Z',
          baseRevisionId: null,
        }),
      );
      window.sessionStorage.setItem('seeded-backup', '1');
    }
  });

  await page.goto('/studio/flow-book/write/5');

  const banner = page.getByRole('region', { name: '本地草稿恢复' });
  await expect(banner).toBeVisible();
  await expect(banner).toContainText('检测到未同步的本地草稿备份');

  await banner.getByRole('button', { name: '恢复本地草稿' }).click();
  await expect(banner).toBeHidden();
  await expect(page.getByRole('textbox', { name: '第 5 章正文' })).toHaveValue('崩溃前抢救回来的未同步正文。');
});

test('409 conflict pauses autosave, preserves local text, and allows manual retry', async ({ page }) => {
  const state = await mockBlankChapterApi(page, { conflictOnce: true });
  await page.goto('/studio/flow-book/write/5');

  const editor = page.getByRole('textbox', { name: '第 5 章正文' });
  await editor.fill('本地作者写下的段落。');

  await expect.poll(() => state.patchCalls.length, { timeout: 5_000 }).toBe(1);
  await expect(page.getByRole('alert')).toContainText('自动保存已暂停');
  await expect(editor).toHaveValue('本地作者写下的段落。');

  // Further typing while conflict is unresolved must not trigger automatic saves.
  await editor.fill('本地作者写下的段落，合并核对后准备重试。');
  await page.waitForTimeout(2_300);
  expect(state.patchCalls).toHaveLength(1);

  // Manual save uses the refreshed server revision_id and succeeds.
  await page.getByRole('button', { name: '重新保存' }).click();
  await expect.poll(() => state.patchCalls.length, { timeout: 3_000 }).toBe(2);
  expect(state.patchCalls[1]).toEqual({
    draft_text: '本地作者写下的段落，合并核对后准备重试。',
    base_revision_id: 'rev-server-newer',
  });
  await expect(page.getByRole('status')).toContainText('第 2 次修订已保存');
});

test('inline passage selection toolbar streams rewrite diff, accepts into draft, and guards stale edits', async ({ page }) => {
  await mockWritingApi(page, {
    currentDraft: '夜雨敲打着铁皮棚。林默推开铁门，看见走廊尽头站着一个人。灯光忽明忽暗。',
    currentRevision: 'rev-inline-1',
  });

  const passagePayloads: Array<Record<string, unknown>> = [];
  const patchCalls: Array<{ draft_text: string; base_revision_id: string | null }> = [];
  let pipelineStreamCalled = false;

  await page.route('**/v1/flow-book/pipeline/run/stream', async (route) => {
    pipelineStreamCalled = true;
    await route.abort();
  });

  await page.route('**/v1/flow-book/chapters/4/passage/stream', async (route) => {
    const body = JSON.parse(route.request().postData() || '{}') as Record<string, unknown>;
    passagePayloads.push(body);
    const proposed = body.action === 'continue'
      ? '门缝里透出一股潮湿的铁锈味，远处传来钟摆的轻响。'
      : '林默猛地推开生锈的铁门，冷雨裹着寒风涌进昏暗的走廊，尽头赫然立着一道黑影。';
    const sseBody = [
      `data: ${JSON.stringify({ event: 'stage', stage: 'prepare', status: 'ok', detail: { action: body.action, chapter: 4 } })}`,
      `data: ${JSON.stringify({ event: 'stage', stage: 'generate', status: 'running', detail: { action: body.action } })}`,
      `data: ${JSON.stringify({ event: 'result', action: body.action, chapter: 4, proposed_text: proposed, base_revision_id: body.base_revision_id, tokens: 148, usd: 0.0012, model: 'mid-test' })}`,
      `data: ${JSON.stringify({ event: 'done', action: body.action, chapter: 4, proposed_text: proposed, base_revision_id: body.base_revision_id, tokens: 148, usd: 0.0012, model: 'mid-test' })}`,
      '',
    ].join('\n\n');
    await route.fulfill({
      status: 200,
      contentType: 'text/event-stream',
      body: sseBody,
    });
  });

  await page.route('**/v1/flow-book/chapters/4/draft', async (route) => {
    if (route.request().method() === 'PATCH') {
      const payload = JSON.parse(route.request().postData() || '{}') as {
        draft_text: string;
        base_revision_id: string | null;
      };
      patchCalls.push(payload);
      await json(route, {
        chapter: 4,
        draft_id: 'draft-4-v2',
        revision_id: 'rev-inline-2',
        revision_round: 2,
        draft_text: payload.draft_text,
        word_count: payload.draft_text.length,
        status: 'draft',
        created_at: '2026-12-28T09:00:00Z',
        sha256: 'inline-sha-2',
      });
      return;
    }
    await route.fallback();
  });

  await page.goto('/studio/flow-book/write/4');
  const editor = page.getByRole('textbox', { name: '第 4 章正文' });
  await expect(editor).toHaveValue('夜雨敲打着铁皮棚。林默推开铁门，看见走廊尽头站着一个人。灯光忽明忽暗。');

  // Highlight middle sentence inside textarea
  const target = '林默推开铁门，看见走廊尽头站着一个人。';
  await editor.evaluate((el: HTMLTextAreaElement, phrase: string) => {
    const start = el.value.indexOf(phrase);
    el.focus();
    el.setSelectionRange(start, start + phrase.length);
    el.dispatchEvent(new MouseEvent('mouseup', { bubbles: true }));
  }, target);

  const toolbar = page.getByRole('toolbar', { name: '段落改写工具栏' });
  await expect(toolbar).toBeVisible();
  await expect(toolbar.getByRole('button', { name: '改写' })).toBeEnabled();
  await expect(toolbar.getByRole('button', { name: '扩写' })).toBeEnabled();
  await expect(toolbar.getByRole('button', { name: '精简' })).toBeEnabled();
  await expect(toolbar.getByRole('button', { name: '续写' })).toBeEnabled();

  // Fill custom instruction and trigger Rewrite
  await toolbar.getByRole('textbox', { name: '自定义改写指令' }).fill('加强雨夜压迫感');
  await toolbar.getByRole('button', { name: '改写' }).click();

  const popover = page.getByRole('region', { name: '段落改写预览' });
  await expect(popover).toBeVisible();
  await expect(popover).toContainText('林默猛地推开生锈的铁门');
  await expect(popover).toContainText('指令：加强雨夜压迫感');

  // Textarea must remain editable (not readOnly) while whole-chapter generate is disabled
  await expect(editor).toBeEditable();
  await expect(page.getByRole('button', { name: '✦ 生成候选' })).toBeDisabled();

  expect(pipelineStreamCalled).toBe(false);
  expect(passagePayloads).toHaveLength(1);
  expect(passagePayloads[0]).toMatchObject({
    action: 'rewrite',
    selected_text: target,
    instruction: '加强雨夜压迫感',
    base_revision_id: 'rev-inline-1',
  });

  // Accept replaces only the selected span and triggers debounced autosave
  await popover.getByRole('button', { name: '采用' }).click();
  await expect(popover).toBeHidden();
  const expectedAfterAccept = '夜雨敲打着铁皮棚。林默猛地推开生锈的铁门，冷雨裹着寒风涌进昏暗的走廊，尽头赫然立着一道黑影。灯光忽明忽暗。';
  await expect(editor).toHaveValue(expectedAfterAccept);

  await expect.poll(() => patchCalls.length, { timeout: 5_000 }).toBe(1);
  expect(patchCalls[0]).toEqual({
    draft_text: expectedAfterAccept,
    base_revision_id: 'rev-inline-1',
  });

  // Stale-selection guard: invoke cursor Continue, then edit the textarea manually
  await page.getByRole('button', { name: '✦ 光标续写' }).click();
  await expect(popover).toBeVisible();
  await expect(popover).toContainText('门缝里透出一股潮湿的铁锈味');

  await editor.fill(expectedAfterAccept + '手动补了一句。');
  await expect(popover).toContainText('原选区偏移已失效');
  await expect(popover.getByRole('button', { name: '采用' })).toBeDisabled();

  await popover.getByRole('button', { name: '放弃' }).click();
  await expect(popover).toBeHidden();
  await expect(editor).toHaveValue(expectedAfterAccept + '手动补了一句。');
});

test('sticky overlay panels cause zero textarea shift and support one-step snapshot undo before and after autosave', async ({ page }) => {
  const longParagraphs = Array.from(
    { length: 24 },
    (_, i) => `第 ${i + 1} 段：雨夜的铁轨泛着冷光，林默沿着站台慢慢往前走，手里攥着那封尚未拆开的信。`,
  );
  const targetPhrase = '林默沿着站台慢慢往前走，手里攥着那封尚未拆开的信。';
  const originalDraft = longParagraphs.join('\n\n');
  const rewrittenPhrase = '林默放轻脚步穿过潮湿的月台，指节紧紧扣住那封尚未启封的信笺。';

  await mockWritingApi(page, {
    currentDraft: originalDraft,
    currentRevision: 'rev-sticky-1',
  });

  const patchCalls: Array<{ draft_text: string; base_revision_id: string | null }> = [];
  let revCounter = 1;

  await page.route('**/v1/flow-book/chapters/4/passage/stream', async (route) => {
    const body = JSON.parse(route.request().postData() || '{}') as Record<string, unknown>;
    const sseBody = [
      `data: ${JSON.stringify({ event: 'stage', stage: 'prepare', status: 'ok', detail: { action: body.action, chapter: 4 } })}`,
      `data: ${JSON.stringify({ event: 'result', action: body.action, chapter: 4, proposed_text: rewrittenPhrase, base_revision_id: body.base_revision_id, tokens: 112, usd: 0.001, model: 'mid-test' })}`,
      `data: ${JSON.stringify({ event: 'done', action: body.action, chapter: 4, proposed_text: rewrittenPhrase, base_revision_id: body.base_revision_id, tokens: 112, usd: 0.001, model: 'mid-test' })}`,
      '',
    ].join('\n\n');
    await route.fulfill({
      status: 200,
      contentType: 'text/event-stream',
      body: sseBody,
    });
  });

  await page.route('**/v1/flow-book/chapters/4/draft', async (route) => {
    if (route.request().method() === 'PATCH') {
      const payload = JSON.parse(route.request().postData() || '{}') as {
        draft_text: string;
        base_revision_id: string | null;
      };
      patchCalls.push(payload);
      revCounter += 1;
      await json(route, {
        chapter: 4,
        draft_id: `draft-4-v${revCounter}`,
        revision_id: `rev-sticky-${revCounter}`,
        revision_round: revCounter,
        draft_text: payload.draft_text,
        word_count: payload.draft_text.length,
        status: 'draft',
        created_at: '2026-12-31T09:00:00Z',
        sha256: `sticky-sha-${revCounter}`,
      });
      return;
    }
    await route.fallback();
  });

  await page.setViewportSize({ width: 1280, height: 800 });
  await page.goto('/studio/flow-book/write/4');

  const editor = page.getByRole('textbox', { name: '第 4 章正文' });
  await expect(editor).toHaveValue(originalDraft);

  // Wait for the .writing-workspace desk-open entrance animation (translateY) to settle before measuring baseline
  await page.evaluate(async () => {
    await Promise.all(document.getAnimations().map((anim) => anim.finished));
  });

  // Measure baseline textarea top coordinate
  const baselineTop = await editor.evaluate((el) => el.getBoundingClientRect().top);

  // Select target phrase in first paragraph
  const firstStart = originalDraft.indexOf(targetPhrase);
  const firstEnd = firstStart + targetPhrase.length;
  await editor.evaluate((el: HTMLTextAreaElement, [start, end]: [number, number]) => {
    el.focus();
    el.setSelectionRange(start, end);
    el.dispatchEvent(new MouseEvent('mouseup', { bubbles: true }));
  }, [firstStart, firstEnd] as [number, number]);

  const toolbar = page.getByRole('toolbar', { name: '段落改写工具栏' });
  await expect(toolbar).toBeVisible();
  const topWithToolbar = await editor.evaluate((el) => el.getBoundingClientRect().top);
  expect(topWithToolbar).toBeCloseTo(baselineTop, 1);

  // Trigger rewrite and verify zero vertical shift and disabled continue button
  await toolbar.getByRole('button', { name: '改写' }).click();
  const popover = page.getByRole('region', { name: '段落改写预览' });
  await expect(popover).toBeVisible();
  const topWithPopover = await editor.evaluate((el) => el.getBoundingClientRect().top);
  expect(topWithPopover).toBeCloseTo(baselineTop, 1);
  await expect(page.getByRole('button', { name: '✦ 光标续写' })).toBeDisabled();

  // Accept rewrite -> inline undo banner appears with zero shift
  await popover.getByRole('button', { name: '采用' }).click();
  await expect(popover).toBeHidden();
  const undoBanner = page.getByRole('region', { name: '撤销段落改写' });
  await expect(undoBanner).toBeVisible();
  const topWithUndoBanner = await editor.evaluate((el) => el.getBoundingClientRect().top);
  expect(topWithUndoBanner).toBeCloseTo(baselineTop, 1);

  // Undo immediately via Ctrl+Z before 2s autosave -> restores original text and selection range, cancels dirty state
  await editor.press('Control+z');
  await expect(undoBanner).toBeHidden();
  await expect(editor).toHaveValue(originalDraft);
  await expect.poll(() => editor.evaluate((el: HTMLTextAreaElement) => ({
    start: el.selectionStart,
    end: el.selectionEnd,
  }))).toEqual({ start: firstStart, end: firstEnd });
  expect(patchCalls).toHaveLength(0);

  // Re-run rewrite, accept, wait for 2s autosave to persist, then undo via button -> triggers fresh autosave with original text
  await editor.evaluate((el: HTMLTextAreaElement, [start, end]: [number, number]) => {
    el.focus();
    el.setSelectionRange(start, end);
    el.dispatchEvent(new MouseEvent('mouseup', { bubbles: true }));
  }, [firstStart, firstEnd] as [number, number]);
  await expect(toolbar).toBeVisible();
  await toolbar.getByRole('button', { name: '改写' }).click();
  await expect(popover).toBeVisible();
  await popover.getByRole('button', { name: '采用' }).click();
  await expect(undoBanner).toBeVisible();

  await expect.poll(() => patchCalls.length, { timeout: 5_000 }).toBe(1);
  await undoBanner.getByRole('button', { name: '撤销改写' }).click();
  await expect(undoBanner).toBeHidden();
  await expect(editor).toHaveValue(originalDraft);
  await expect.poll(() => patchCalls.length, { timeout: 5_000 }).toBe(2);
  expect(patchCalls[1].draft_text).toBe(originalDraft);

  // Typing after accept clears undo banner and returns Ctrl+Z to native behavior
  await editor.evaluate((el: HTMLTextAreaElement, [start, end]: [number, number]) => {
    el.focus();
    el.setSelectionRange(start, end);
    el.dispatchEvent(new MouseEvent('mouseup', { bubbles: true }));
  }, [firstStart, firstEnd] as [number, number]);
  await expect(toolbar).toBeVisible();
  await toolbar.getByRole('button', { name: '改写' }).click();
  await expect(popover).toBeVisible();
  await popover.getByRole('button', { name: '采用' }).click();
  await expect(undoBanner).toBeVisible();

  const acceptedText = await editor.inputValue();
  await editor.fill(`${acceptedText}追加手写内容。`);
  await expect(undoBanner).toBeHidden();

  // Verify sticky overlay stays visible inside the scrollport when scrolled mid-chapter
  await editor.evaluate((el: HTMLTextAreaElement) => {
    el.style.height = '1800px';
  });
  await page.locator('.writing-center').evaluate((scroller) => {
    scroller.scrollTop = 500;
  });
  await editor.evaluate((el: HTMLTextAreaElement, [start, end]: [number, number]) => {
    el.focus({ preventScroll: true });
    el.setSelectionRange(start, end);
    el.dispatchEvent(new MouseEvent('mouseup', { bubbles: true }));
  }, [firstStart, firstEnd] as [number, number]);
  await expect(toolbar).toBeVisible();
  const scrollerRect = await page.locator('.writing-center').evaluate((el) => el.getBoundingClientRect());
  const toolbarRect = await toolbar.evaluate((el) => el.getBoundingClientRect());
  expect(toolbarRect.top).toBeGreaterThanOrEqual(scrollerRect.top);
  expect(toolbarRect.bottom).toBeLessThanOrEqual(scrollerRect.bottom);
});

test('mobile diff popover caps height with internal scrolling', async ({ page }) => {
  const originalDraft = '夜雨敲打着铁皮棚。林默推开铁门，看见走廊尽头站着一个人。灯光忽明忽暗。';
  const longProposed = '林默猛地推开生锈的铁门，冷雨裹着寒风涌进昏暗的走廊，尽头赫然立着一道黑影。'.repeat(12);

  await mockWritingApi(page, {
    currentDraft: originalDraft,
    currentRevision: 'rev-mobile-1',
  });

  await page.route('**/v1/flow-book/chapters/4/passage/stream', async (route) => {
    const body = JSON.parse(route.request().postData() || '{}') as Record<string, unknown>;
    const sseBody = [
      `data: ${JSON.stringify({ event: 'result', action: body.action, chapter: 4, proposed_text: longProposed, base_revision_id: body.base_revision_id, tokens: 240, usd: 0.002, model: 'mid-test' })}`,
      `data: ${JSON.stringify({ event: 'done', action: body.action, chapter: 4, proposed_text: longProposed, base_revision_id: body.base_revision_id, tokens: 240, usd: 0.002, model: 'mid-test' })}`,
      '',
    ].join('\n\n');
    await route.fulfill({
      status: 200,
      contentType: 'text/event-stream',
      body: sseBody,
    });
  });

  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto('/studio/flow-book/write/4');

  const editor = page.getByRole('textbox', { name: '第 4 章正文' });
  await expect(editor).toHaveValue(originalDraft);
  await editor.evaluate((el: HTMLTextAreaElement) => {
    el.focus();
    el.setSelectionRange(10, 31);
    el.dispatchEvent(new MouseEvent('mouseup', { bubbles: true }));
  });

  const toolbar = page.getByRole('toolbar', { name: '段落改写工具栏' });
  await expect(toolbar).toBeVisible();
  await toolbar.getByRole('button', { name: '改写' }).click();

  const popover = page.getByRole('region', { name: '段落改写预览' });
  await expect(popover).toBeVisible();
  const box = await popover.evaluate((el) => ({
    height: el.getBoundingClientRect().height,
    overflowY: window.getComputedStyle(el).overflowY,
  }));
  expect(box.height).toBeLessThanOrEqual(425);
  expect(box.overflowY).toBe('auto');
});

test('inline rewrite workflow supports keyboard Tab order, Escape dismissal, scrollable diff panes, and high-contrast focus styles', async ({ page }) => {
  const target = '林默推开铁门，看见走廊尽头站着一个人。';
  const originalDraft = `夜雨敲打着铁皮棚。${target}灯光忽明忽暗。`;
  const longProposed = Array.from(
    { length: 14 },
    (_, i) => `第 ${i + 1} 句：林默猛地推开生锈的铁门，冷雨裹着寒风涌进昏暗的走廊，尽头赫然立着一道黑影。`,
  ).join('\n');

  await mockWritingApi(page, {
    currentDraft: originalDraft,
    currentRevision: 'rev-kbd-1',
  });

  await page.route('**/v1/flow-book/chapters/4/passage/stream', async (route) => {
    const body = JSON.parse(route.request().postData() || '{}') as Record<string, unknown>;
    const sseBody = [
      `data: ${JSON.stringify({ event: 'result', action: body.action, chapter: 4, proposed_text: longProposed, base_revision_id: body.base_revision_id, tokens: 210, usd: 0.002, model: 'mid-test' })}`,
      `data: ${JSON.stringify({ event: 'done', action: body.action, chapter: 4, proposed_text: longProposed, base_revision_id: body.base_revision_id, tokens: 210, usd: 0.002, model: 'mid-test' })}`,
      '',
    ].join('\n\n');
    await route.fulfill({
      status: 200,
      contentType: 'text/event-stream',
      body: sseBody,
    });
  });

  await page.setViewportSize({ width: 1280, height: 800 });
  await page.goto('/studio/flow-book/write/4');

  const editor = page.getByRole('textbox', { name: '第 4 章正文' });
  await expect(editor).toHaveValue(originalDraft);

  const start = originalDraft.indexOf(target);
  const end = start + target.length;

  const selectTarget = async () => {
    await editor.evaluate((el: HTMLTextAreaElement, [selStart, selEnd]: [number, number]) => {
      el.focus();
      el.setSelectionRange(selStart, selEnd);
      el.dispatchEvent(new KeyboardEvent('keyup', { key: 'ArrowRight', shiftKey: true, bubbles: true }));
    }, [start, end] as [number, number]);
  };

  // 1. Selecting text and pressing Tab moves focus directly to the first enabled button in .passage-floating-toolbar
  await selectTarget();
  const toolbar = page.getByRole('toolbar', { name: '段落改写工具栏' });
  await expect(toolbar).toBeVisible();

  await page.keyboard.press('Tab');
  await expect(toolbar.getByRole('button', { name: '改写' })).toBeFocused();

  // 2. Escape from inside the toolbar dismisses it and restores focus + selection to textarea
  await page.keyboard.press('Escape');
  await expect(toolbar).toBeHidden();
  await expect(editor).toBeFocused();
  await expect.poll(() => editor.evaluate((el: HTMLTextAreaElement) => ({
    start: el.selectionStart,
    end: el.selectionEnd,
  }))).toEqual({ start, end });

  // 3. Re-select, focus .passage-instruction-input via keyboard, check focus-visible outline and border contrast, then Escape
  await selectTarget();
  await expect(toolbar).toBeVisible();
  const instructionInput = toolbar.getByRole('textbox', { name: '自定义改写指令' });
  const dismissBtn = toolbar.getByRole('button', { name: '收起选区工具栏' });

  // Tab through: 改写 -> 扩写 -> 精简 -> 续写 -> × -> input
  for (let i = 0; i < 6; i += 1) {
    await page.keyboard.press('Tab');
  }
  await expect(instructionInput).toBeFocused();

  const focusStyles = await instructionInput.evaluate((el) => {
    const cs = window.getComputedStyle(el);
    return {
      outlineStyle: cs.outlineStyle,
      outlineWidth: cs.outlineWidth,
      outlineColor: cs.outlineColor,
      borderColor: cs.borderColor,
    };
  });
  expect(focusStyles.outlineStyle).toBe('solid');
  expect(focusStyles.outlineWidth).toBe('3px');
  expect(focusStyles.outlineColor).toBe('rgb(24, 22, 36)');

  const dismissBorder = await dismissBtn.evaluate((el) => window.getComputedStyle(el).borderColor);
  expect(dismissBorder).toBe('rgb(58, 53, 80)');

  await page.keyboard.press('Escape');
  await expect(toolbar).toBeHidden();
  await expect(editor).toBeFocused();

  // 4. Clicking .passage-toolbar-dismiss restores focus + selection to textarea
  await selectTarget();
  await expect(toolbar).toBeVisible();
  await dismissBtn.click();
  await expect(toolbar).toBeHidden();
  await expect(editor).toBeFocused();
  await expect.poll(() => editor.evaluate((el: HTMLTextAreaElement) => ({
    start: el.selectionStart,
    end: el.selectionEnd,
  }))).toEqual({ start, end });

  // 5. Triggering rewrite via keyboard moves focus into .passage-diff-popover (not document.body)
  await selectTarget();
  await expect(toolbar).toBeVisible();
  await page.keyboard.press('Tab');
  await expect(toolbar.getByRole('button', { name: '改写' })).toBeFocused();
  await page.keyboard.press('Enter');

  const popover = page.getByRole('region', { name: '段落改写预览' });
  await expect(popover).toBeVisible();
  await expect(popover).toBeFocused();

  // 6. Tab reaches both .passage-diff-text regions, shows focus-visible outline, and scrolls overflowed proposed diff
  const originalPane = popover.getByRole('region', { name: '原文内容' });
  const proposedPane = popover.getByRole('region', { name: '建议改写内容' });
  await expect(originalPane).toBeVisible();
  await expect(proposedPane).toBeVisible();

  await page.keyboard.press('Tab'); // close button ×
  await page.keyboard.press('Tab'); // original diff pane
  await expect(originalPane).toBeFocused();
  await page.keyboard.press('Tab'); // proposed diff pane
  await expect(proposedPane).toBeFocused();

  const paneOutline = await proposedPane.evaluate((el) => {
    const cs = window.getComputedStyle(el);
    return { style: cs.outlineStyle, width: cs.outlineWidth, scrollHeight: el.scrollHeight, clientHeight: el.clientHeight };
  });
  expect(paneOutline.style).toBe('solid');
  expect(paneOutline.width).toBe('3px');
  expect(paneOutline.scrollHeight).toBeGreaterThan(paneOutline.clientHeight);

  await page.keyboard.press('PageDown');
  await expect.poll(() => proposedPane.evaluate((el) => el.scrollTop)).toBeGreaterThan(0);

  // 7. Escape inside diff popover closes it and restores focus + selection to textarea
  await page.keyboard.press('Escape');
  await expect(popover).toBeHidden();
  await expect(editor).toBeFocused();
  await expect.poll(() => editor.evaluate((el: HTMLTextAreaElement) => ({
    start: el.selectionStart,
    end: el.selectionEnd,
  }))).toEqual({ start, end });
});
