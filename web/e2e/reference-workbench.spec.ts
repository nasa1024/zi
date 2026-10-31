import { expect, test } from '@playwright/test';
import type { Page, Route } from '@playwright/test';

async function json(route: Route, body: unknown, status = 200): Promise<void> {
  await route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });
}

const FORBIDDEN = ['STORY CHECKPOINT', 'STEP 2', 'NOW', 'CHOICE-DRIVEN', 'Agent', 'checkpoint', 'Canon', 'human_gate', 'guided', 'character', 'writing', 'met', 'OKR', 'KR'];
const EMPTY_MAP = { plan: null, arcs: [], volumes: [], chapters: [] };

const project = {
  project_id: 'ref-book',
  name: '雾港回声',
  genre: 'xuanhuan',
  primary_genre: 'xuanhuan',
  db_path: '/tmp/ref.db',
  created_at: '2026-08-30T08:00:00Z',
  chapter_count: 0,
  canon_fact_count: 0,
  archived: false,
  content_language: 'zh-CN',
  target_market: 'cn_web',
};

const adaptation = {
  title: '雾城守夜人',
  summary: '把宗门换成雾城，把复仇换成守护记忆。',
  setting: {
    premise: '守夜人发现浓雾会改写城市记忆',
    world_setting: '常年浓雾的港口城市',
    power_system: '守夜人九阶',
    protagonist: '落魄守夜人',
    main_conflict: '雾中势力抹除真相',
    opening_hook: '一盏不熄的灯',
    target_audience: '喜欢悬疑成长的读者',
    tone: '冷峻',
    power_ranks: ['见习', '守灯', '持火'],
  },
  characters: [{ slot: 'protagonist', name: '林默', identity: '守夜人', lie: '', want: '', need: '', relation: '' }],
  chapter_goals: [{ index: 1, goal: '主角在雾中发现第一处被改写的记忆' }],
};

const appliedReport = {
  setting_keys: ['premise'],
  power_ranks: 3,
  entities_created: 1,
  entities_reused: 0,
  character_cards: 1,
  style_anchors: 0,
  skipped: [],
  start_chapter: 1,
};

function blueprint(applied: Record<string, unknown> | null = null) {
  return {
    id: 'bp-1',
    status: applied ? 'applied' : 'analyzed',
    error: null,
    content_language: 'zh-CN',
    blueprint_chapters: 2,
    progress: { stage: 'done', done: 3, total: 3 },
    books: [{ index: 0, title: '参考书一', role: 'all', chars: 20000, chapters_total: 10 }],
    metrics: { avg_chapter_chars: 3200, avg_sentence_chars: 18.5, dialogue_ratio: 0.32, avg_paragraph_chars: 60.2 },
    style_profile: {
      narrative_pov: '第三人称限知',
      sentence_rhythm: '短句为主',
      dialogue_style: '口语化',
      chapter_end_habit: '章末留悬念',
      payoff_pattern: '三章一小爽',
      techniques: ['反差开场'],
      avoid: ['大段说明'],
    },
    style_anchors: [],
    character_slots: [{ slot: 'protagonist', function: '被低估的守护者', lie: '我不配', want: '查明真相', need: '接受自己', tension: '与上级的冲突' }],
    setting_archetype: { world_type: '低魔都市', power_ladder: ['一阶', '二阶'], conflict_engine: '记忆被抹除', opening_situation: '落魄开局', growth_loop: '查案升级' },
    chapters: [
      { index: 1, function: '开局受辱并获得线索', polarity: '-', turning_point: 'revelation', opening_hook_type: 'anomaly', hook_type: 'mystery', target_emotion: '压抑', beats: ['受辱', '线索'], summary: '' },
      { index: 2, function: '第一次反击', polarity: '+', turning_point: 'action', opening_hook_type: 'conflict', hook_type: 'reversal', target_emotion: '爽快', beats: ['设局', '反击'], summary: '' },
    ],
    adaptations: [adaptation],
    rewrite_hints: null,
    applied,
    degraded: { structure: false, style: false, archetype: false, adaptation: false, reasons: {} },
  };
}

function decisionSession(decisionId: string, question: string) {
  return {
    session_id: 's-1',
    project_id: 'ref-book',
    interaction_mode: 'guided',
    stage: 'story_plan',
    status: 'awaiting_choice',
    decision: {
      decision_id: decisionId,
      stage: 'story_plan',
      scope_type: 'project',
      scope_id: 'ref-book',
      question,
      status: 'open',
      recommended_option_id: 'opt-1',
      selected_option_id: null,
      context: {},
      options: [{ id: 'opt-1', decision_id: decisionId, option_index: 0, title: '雾城路线', summary: '守护记忆的故事路线', payload: {}, rationale: '贴合参考书节拍', impact: {}, score: 9, selected: false }],
    },
    last_decision: null,
    state: { current_chapter: null },
    story_map: EMPTY_MAP,
    error: null,
    running_in_background: false,
  };
}

const backgroundSession = {
  session_id: 'bg-1',
  project_id: 'ref-book',
  interaction_mode: 'autonomous',
  stage: 'chapter_action',
  status: 'running',
  decision: null,
  last_decision: null,
  state: { chapters_generated: 1, auto_chapters: 20, current_chapter: 2 },
  story_map: EMPTY_MAP,
  error: null,
  running_in_background: true,
};

interface MockOptions {
  applied?: Record<string, unknown> | null;
  applyStatus?: number;
  startStatus?: number;
  sessions?: unknown[];
}

async function mockReferenceApi(page: Page, options: MockOptions = {}): Promise<{ calls: string[] }> {
  const calls: string[] = [];
  let applied = options.applied ?? null;
  let current: ReturnType<typeof decisionSession> | null = null;
  await page.route('**/health', (route) => json(route, { status: 'ok', version: 'test' }));
  await page.route('**/v1/**', async (route) => {
    const path = new URL(route.request().url()).pathname;
    const method = route.request().method();
    calls.push(`${method} ${path}`);
    if (path === '/v1/projects') return json(route, [project]);
    if (path === '/v1/projects/ref-book') return json(route, project);
    if (path === '/v1/ref-book/reference/blueprint') return json(route, blueprint(applied));
    if (path === '/v1/ref-book/reference/blueprint/bp-1/apply') {
      if (options.applyStatus) return json(route, { detail: '创作助手正在推进，请等待完成后再应用改写方案' }, options.applyStatus);
      applied = { adaptation_index: 0, start_chapter: 1, applied_at: '2026-08-30T08:10:00Z', report: appliedReport };
      return json(route, { blueprint: blueprint(applied), report: appliedReport });
    }
    if (path === '/v1/ref-book/agent/start') {
      if (options.startStatus) return json(route, { detail: 'Agent 启动失败: boom' }, options.startStatus);
      current = decisionSession('d-1', '先定下全书主线，你想走哪条路线？');
      return json(route, current, 201);
    }
    if (path === '/v1/ref-book/agent/sessions') return json(route, options.sessions ?? (current ? [current] : []));
    if (path === '/v1/ref-book/agent/s-1/choose') {
      current = decisionSession('d-2', '分卷怎么安排？');
      return json(route, current);
    }
    if (path === '/v1/ref-book/agent/s-1') return json(route, current ?? decisionSession('d-1', '先定下全书主线，你想走哪条路线？'));
    if (path === '/v1/ref-book/agent/bg-1') return json(route, backgroundSession);
    if (path === '/v1/ref-book/story-map') return json(route, EMPTY_MAP);
    return json(route, []);
  });
  return { calls };
}

const referenceDetails = (page: Page) => page.locator('details.plan-reference-details');

test('guided choices keep the reference workbench folded and the direction anchor in the URL', async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 900 });
  await mockReferenceApi(page);
  await page.goto('/studio/ref-book/plan');
  await expect(referenceDetails(page)).toHaveAttribute('open', '');

  await page.locator('.rw-plan').first().click();
  await page.getByRole('button', { name: '应用并分步引导创作' }).click();
  await expect(page.getByRole('heading', { name: '先定下全书主线，你想走哪条路线？' })).toBeVisible();
  await expect(page).toHaveURL(/\?session=s-1#direction$/);
  await expect(referenceDetails(page)).not.toHaveAttribute('open', '');

  await page.getByRole('button', { name: '选择这个方案' }).first().click();
  await expect(page.getByRole('heading', { name: '分卷怎么安排？' })).toBeVisible();
  await expect(page).toHaveURL(/\?session=s-1#direction$/);
  await expect(referenceDetails(page)).not.toHaveAttribute('open', '');
});

test('a shelf resume link opens a new book on the direction area, not the reference workbench', async ({ page }) => {
  await mockReferenceApi(page, { sessions: [decisionSession('d-1', '先定下全书主线，你想走哪条路线？')] });
  await page.goto('/studio/ref-book/plan?session=s-1');
  await expect(page.getByRole('heading', { name: '先定下全书主线，你想走哪条路线？' })).toBeVisible();
  await expect(referenceDetails(page)).not.toHaveAttribute('open', '');
});

test('a failed start after a successful apply says the plan was applied, without remounting', async ({ page }) => {
  const { calls } = await mockReferenceApi(page, { startStatus: 500 });
  await page.goto('/studio/ref-book/plan#reference');
  await page.locator('.rw-plan').first().click();
  const projectReads = calls.filter((call) => call === 'GET /v1/projects/ref-book').length;
  await page.getByRole('button', { name: /应用并一键自动连写/ }).click();
  const alert = page.locator('.reference-workbench .nf-msg.err');
  await expect(alert).toHaveText('⚠改写方案已应用，但创作助手没有启动（服务暂时开小差，请稍后再试）；可以重试，或在下方定方向区直接开始。');
  await expect(page.locator('.rw-applied')).toContainText('已应用改写方案 · 方案 1（从第 1 章起对齐参考书节拍）');
  expect(calls.filter((call) => call === 'GET /v1/projects/ref-book').length).toBe(projectReads);
});

test('a start conflict explains that another run is already going', async ({ page }) => {
  await mockReferenceApi(page, { startStatus: 409 });
  await page.goto('/studio/ref-book/plan#reference');
  await page.locator('.rw-plan').first().click();
  await page.getByRole('button', { name: '应用并分步引导创作' }).click();
  await expect(page.locator('.reference-workbench .nf-msg.err')).toContainText('已有创作助手在推进，请等待完成后再开始');
});

test('an apply conflict shows the background-run hint instead of a generic failure', async ({ page }) => {
  await mockReferenceApi(page, { applyStatus: 409 });
  await page.goto('/studio/ref-book/plan#reference');
  await page.locator('.rw-plan').first().click();
  await page.getByRole('button', { name: '应用并分步引导创作' }).click();
  await expect(page.locator('.reference-workbench .nf-msg.err')).toContainText('后台连写进行中，完成后可再次应用');
});

test('a running background session locks every way to start or apply again', async ({ page }) => {
  await mockReferenceApi(page, {
    applied: { adaptation_index: 0, start_chapter: 1, applied_at: '2026-08-30T08:10:00Z', report: appliedReport },
    sessions: [backgroundSession],
  });
  await page.goto('/studio/ref-book/plan?session=bg-1#reference');
  for (const width of [390, 1280]) {
    await page.setViewportSize({ width, height: 900 });
    await expect(page.getByText(/后台连写中：已完成 1 \/ 20 章/)).toBeVisible();
    await expect(page.locator('.reference-workbench')).toContainText('后台连写进行中，完成后可再次应用');
    await expect(page.getByRole('button', { name: '应用并分步引导创作' })).toBeDisabled();
    await expect(page.getByRole('button', { name: /应用并一键自动连写/ })).toBeDisabled();
    await expect(page.getByRole('button', { name: '新会话' })).toBeDisabled();
    await expect(page.locator('.agent-session-picker select')).toBeDisabled();

    const text = await page.locator('body').innerText();
    FORBIDDEN.forEach((value) => expect(text, `页面不应显示内部文案“${value}”`).not.toContain(value));
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    expect(overflow).toBeLessThanOrEqual(0);
  }
});

test('a plan applied before the options were regenerated is not shown as one of the new options', async ({ page }) => {
  await mockReferenceApi(page, {
    applied: { adaptation_index: null, start_chapter: 3, applied_at: '2026-08-30T08:10:00Z', report: { ...appliedReport, start_chapter: 3 } },
  });
  await page.goto('/studio/ref-book/plan#reference');
  await expect(page.locator('.rw-applied')).toContainText('已应用改写方案（从第 3 章起对齐参考书节拍）');
  await expect(page.locator('.rw-applied')).not.toContainText('方案 1');
  await expect(page.locator('.rw-plan.selected')).toHaveCount(0);
  await expect(page.locator('.rw-plan-badge')).toHaveText(['方案 1']);
  await expect(page.getByRole('button', { name: '应用并分步引导创作' })).toBeDisabled();
});

test('reference-book mode creates the project with only the genre, dropping fields typed in other modes', async ({ page }) => {
  const created = { ...project, project_id: 'created', name: '新书' };
  let createBody: Record<string, unknown> | null = null;
  await page.setViewportSize({ width: 390, height: 844 });
  await page.route('**/health', (route) => json(route, { status: 'ok', version: 'test' }));
  await page.route('**/v1/**', async (route) => {
    const path = new URL(route.request().url()).pathname;
    const method = route.request().method();
    if (path === '/v1/catalogs/writing-profiles') {
      return json(route, {
        catalog_version: 'test',
        items: [{
          id: 'cn_web_novel_v1',
          version: '1.0.0',
          display_name: '中文网文',
          description: '兼容现有中文项目。',
          language: 'zh-CN',
          market: 'cn_web',
          publication_format: 'web_serial',
          defaults: { pov: 'third_person_limited', tense: 'past', pace: 'fast' },
        }],
      });
    }
    if (path === '/v1/catalogs/genres') return json(route, { items: [{ id: 'xuanhuan', label: '玄幻' }] });
    if (path === '/v1/projects' && method === 'POST') {
      createBody = route.request().postDataJSON() as Record<string, unknown>;
      return json(route, created, 201);
    }
    if (path === '/v1/projects') return json(route, []);
    if (path === '/v1/projects/created') return json(route, created);
    if (path.endsWith('/reference/blueprint')) return json(route, null);
    if (path.endsWith('/story-map')) return json(route, EMPTY_MAP);
    return json(route, []);
  });

  await page.goto('/studio');
  await page.getByRole('button', { name: '＋ 新建一本书' }).click();
  await page.getByRole('button', { name: '下一步 →' }).click();
  await expect(page.getByRole('button', { name: '下一步 →' })).toBeEnabled();
  await page.getByRole('button', { name: '下一步 →' }).click();
  await page.getByRole('tab', { name: '✍️ 自己填' }).click();
  await page.locator('#cp-premise').fill('隐藏起来的旧设定');
  await page.locator('#cp-protagonist').fill('不该提交的主角');
  await page.getByRole('tab', { name: '📚 参考书开局' }).click();
  await expect(page.getByText('先建书，再用参考书定开局')).toBeVisible();
  await page.getByRole('button', { name: '📚 创建并上传参考书' }).click();
  await expect(page).toHaveURL(/\/studio\/created\/plan#reference$/);

  expect(createBody).not.toBeNull();
  const body = createBody as unknown as Record<string, unknown>;
  expect(body.setting).toEqual({ genre: body.genre, power_ranks: [] });
  expect(body.power_system).toBeNull();
});
