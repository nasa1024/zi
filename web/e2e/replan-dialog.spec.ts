import { expect, test } from '@playwright/test';
import type { Page, Route } from '@playwright/test';

async function json(route: Route, body: unknown, status = 200): Promise<void> {
  await route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });
}

const project = {
  project_id: 'replan-book',
  name: '重排验证书',
  genre: '悬疑',
  db_path: '/tmp/replan-book.db',
  created_at: '2026-08-30T08:00:00Z',
  chapter_count: 4,
  canon_fact_count: 6,
  archived: false,
  content_language: 'zh-CN',
};

const alignmentReport = {
  chapter: 4,
  goal_score: 0.7,
  beat_score: 0.65,
  arc_score: 0.72,
  volume_score: 0.8,
  reveal_score: 1,
  divergence_score: 0.34,
  level: 'moderate',
  recommended_plan_action: 'patch',
  decision: '建议检查并修订未来 5 章。',
  hard_reveal: false,
  detail: {},
  evidence_spans: [],
};

const replanOptions = [
  {
    id: 'opt-1',
    title: '稳健局部修补',
    summary: '保留既有主线节奏，仅调整第 5 章的衔接动机。',
    score: 9.2,
    payload: {
      route_title: '稳健局部修补',
      route_summary: '保留既有主线节奏，仅调整第 5 章的衔接动机。',
      chapters: [
        { chapter: 5, title: '失名列车', goal: '承接第 4 章偏航线索' },
        { chapter: 6, title: '暗巷对质', goal: '确认内鬼身份' },
        { chapter: 7, title: '钟楼汇合', goal: '回到原卷核心目标' },
      ],
    },
  },
  {
    id: 'opt-2',
    title: '提前揭秘强转折',
    summary: '放大第 4 章新增秘密，提前引爆宗门冲突。',
    score: 8.6,
    payload: {
      route_title: '提前揭秘强转折',
      route_summary: '放大第 4 章新增秘密，提前引爆宗门冲突。',
      chapters: [
        { chapter: 5, title: '密信曝光', goal: '公开宗门暗线证据' },
        { chapter: 6, title: '长老反扑', goal: '主角被迫撤离书阁' },
        { chapter: 7, title: '孤城破局', goal: '联合外援反击' },
      ],
    },
  },
  {
    id: 'opt-3',
    title: '双线潜伏收束',
    summary: '明面按兵不动，暗线追查幕后交易人。',
    score: 8.1,
    payload: {
      route_title: '双线潜伏收束',
      route_summary: '明面按兵不动，暗线追查幕后交易人。',
      chapters: [
        { chapter: 5, title: '静水流深', goal: '假意配合调查' },
        { chapter: 6, title: '账簿残页', goal: '拿到关键交易名单' },
        { chapter: 7, title: '夜半截杀', goal: '设局引出接头人' },
      ],
    },
  },
];

async function mockReplanStudioApis(
  page: Page,
  captured: {
    replanRequests: Array<Record<string, unknown>>;
    approveRequests: Array<{ decisionId: string; body: Record<string, unknown> }>;
  },
): Promise<void> {
  await page.route('**/health', (route) => json(route, { status: 'ok', version: 'test' }));
  await page.route('**/v1/**', async (route) => {
    const url = new URL(route.request().url());
    const path = url.pathname;
    const method = route.request().method();

    if (path === '/v1/projects') return json(route, [project]);
    if (path === '/v1/projects/replan-book') return json(route, project);
    if (path === '/v1/replan-book/story-map') {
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
    if (path === '/v1/replan-book/chapter-cards') {
      return json(route, [
        { chapter: 4, title: '潮汐钟', goal: '读懂来自未来的信', status: 'drafted', plan_version: 2 },
        { chapter: 5, title: '失名列车', goal: '找回被抹去的名字', status: 'planned', plan_version: 2 },
      ]);
    }
    if (path === '/v1/replan-book/chapters/4/draft' && method === 'GET') {
      return json(route, {
        chapter: 4,
        revision_id: 'rev-4',
        revision_round: 1,
        draft_text: '林默站在雨夜站台。',
        word_count: 9,
      });
    }
    if (path === '/v1/replan-book/chapters/4/contract') return json(route, { detail: 'not found' }, 404);
    if (path === '/v1/replan-book/chapters/4/alignment') return json(route, alignmentReport);
    if (path === '/v1/replan-book/chapters/4/plan-versions') return json(route, []);

    if (path === '/v1/replan-book/chapters/4/replan' && method === 'POST') {
      const payload = route.request().postDataJSON() as Record<string, unknown>;
      captured.replanRequests.push(payload);
      return json(
        route,
        {
          start_chapter: 5,
          horizon: Number(payload.horizon) || 5,
          decision: {
            decision_id: `dec-replan-${captured.replanRequests.length}`,
            recommended_option_id: 'opt-1',
            options: replanOptions,
          },
          applied: null,
        },
        201,
      );
    }

    if (path === '/v1/replan-book/planning/windows/generate' && method === 'POST') {
      const payload = route.request().postDataJSON() as Record<string, unknown>;
      return json(
        route,
        {
          start_chapter: Number(payload.start_chapter) || 5,
          horizon: Number(payload.horizon) || 5,
          decision: {
            decision_id: 'dec-window-1',
            recommended_option_id: 'opt-1',
            options: replanOptions,
          },
        },
        201,
      );
    }

    const approveMatch = path.match(/^\/v1\/replan-book\/planning\/windows\/([^/]+)\/approve$/);
    if (approveMatch && method === 'POST') {
      const body = route.request().postDataJSON() as Record<string, unknown>;
      captured.approveRequests.push({ decisionId: approveMatch[1], body });
      return json(route, {
        decision_id: approveMatch[1],
        selected_option_id: body.option_id,
        planned: [5, 6, 7],
        skipped: [],
        version_ids: {},
      });
    }

    if (path === '/v1/replan-book/pipeline/runs') return json(route, []);
    if (path.endsWith('/agent/sessions') || path.endsWith('/volumes')) return json(route, []);
    return json(route, []);
  });
}

test('ReplanDialog renders candidate cards, supports non-recommended selection, and clears stale previews on parameter edits', async ({ page }) => {
  const captured = {
    replanRequests: [] as Array<Record<string, unknown>>,
    approveRequests: [] as Array<{ decisionId: string; body: Record<string, unknown> }>,
  };
  await mockReplanStudioApis(page, captured);

  await page.goto('/studio/replan-book/write/4');
  await page.getByRole('button', { name: /已发生 · 偏航检查/ }).click();
  await page.getByRole('button', { name: '接受并更新后续' }).click();

  const dialog = page.getByRole('dialog', { name: '接受第 4 章，重排未来' });
  await expect(dialog).toBeVisible();

  await dialog.getByRole('button', { name: '生成修订路线' }).click();

  // All 3 candidates should be rendered with titles, summaries, recommended badge, and chapter lists.
  const cards = dialog.locator('.replan-candidates article');
  await expect(cards).toHaveCount(3);
  await expect(cards.nth(0)).toContainText('路线 1');
  await expect(cards.nth(0)).toContainText('智能推荐');
  await expect(cards.nth(0)).toContainText('稳健局部修补');
  await expect(cards.nth(0)).toContainText('失名列车');
  await expect(cards.nth(1)).toContainText('路线 2');
  await expect(cards.nth(1)).toContainText('提前揭秘强转折');
  await expect(cards.nth(1)).toContainText('密信曝光');
  await expect(cards.nth(2)).toContainText('路线 3');
  await expect(cards.nth(2)).toContainText('双线潜伏收束');

  // Default selection is recommended option 1.
  await expect(cards.nth(0).getByRole('button')).toHaveAttribute('aria-pressed', 'true');
  await expect(cards.nth(1).getByRole('button')).toHaveAttribute('aria-pressed', 'false');
  await expect(dialog.getByRole('button', { name: '批准路线 1 · 稳健局部修补' })).toBeVisible();

  // Editing mode clears the stale preview immediately and restores "生成修订路线".
  await dialog.getByRole('button', { name: /完整重排/ }).click();
  await expect(dialog.locator('.replan-candidates')).toHaveCount(0);
  await expect(dialog.getByRole('button', { name: '生成修订路线' })).toBeVisible();

  // Regenerate, then edit horizon -> clears preview immediately.
  await dialog.getByRole('button', { name: '生成修订路线' }).click();
  await expect(cards).toHaveCount(3);
  await dialog.getByLabel('重排范围').selectOption('8');
  await expect(dialog.locator('.replan-candidates')).toHaveCount(0);
  await expect(dialog.getByRole('button', { name: '生成修订路线' })).toBeVisible();

  // Regenerate, then edit reason -> clears preview immediately.
  await dialog.getByRole('button', { name: '生成修订路线' }).click();
  await expect(cards).toHaveCount(3);
  await dialog.getByLabel('作者理由').fill('改为提前引爆宗门线冲突。');
  await expect(dialog.locator('.replan-candidates')).toHaveCount(0);
  await expect(dialog.getByRole('button', { name: '生成修订路线' })).toBeVisible();

  // Regenerate, select non-recommended candidate 2, and approve.
  await dialog.getByRole('button', { name: '生成修订路线' }).click();
  await expect(cards).toHaveCount(3);

  await cards.nth(1).getByRole('button', { name: '选择此路线' }).click();
  await expect(cards.nth(0).getByRole('button')).toHaveAttribute('aria-pressed', 'false');
  await expect(cards.nth(1).getByRole('button')).toHaveAttribute('aria-pressed', 'true');

  const approveButton = dialog.getByRole('button', { name: '批准路线 2 · 提前揭秘强转折' });
  await expect(approveButton).toBeVisible();
  await approveButton.click();

  await expect(dialog).toBeHidden();
  expect(captured.approveRequests).toHaveLength(1);
  expect(captured.approveRequests[0]).toEqual({
    decisionId: 'dec-replan-4',
    body: { option_id: 'opt-2' },
  });
});

test('PlanWindowBoard continues to render and approve candidate routes via shared card component', async ({ page }) => {
  const captured = {
    replanRequests: [] as Array<Record<string, unknown>>,
    approveRequests: [] as Array<{ decisionId: string; body: Record<string, unknown> }>,
  };
  await mockReplanStudioApis(page, captured);

  await page.goto('/studio/replan-book/plan');
  await page.getByRole('button', { name: '生成三条路线' }).click();

  const cards = page.locator('.plan-window-candidates article');
  await expect(cards).toHaveCount(3);
  await expect(cards.nth(0)).toContainText('智能推荐');
  await expect(cards.nth(2)).toContainText('双线潜伏收束');

  await cards.nth(2).getByRole('button', { name: '采用这条路线' }).click();
  await expect(cards).toHaveCount(0);
  expect(captured.approveRequests).toEqual([
    {
      decisionId: 'dec-window-1',
      body: { option_id: 'opt-3' },
    },
  ]);
});
