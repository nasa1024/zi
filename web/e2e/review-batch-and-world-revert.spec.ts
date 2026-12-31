import { expect, test } from '@playwright/test';
import type { Page, Route } from '@playwright/test';

const project = {
  project_id: 'demo',
  name: '墨韵长歌',
  genre: 'xianxia',
  primary_genre: 'xianxia',
  premise: '少年修仙者在旧港档案中追查灵脉真相。',
  db_path: '/tmp/demo.db',
  created_at: '2026-08-30T08:00:00Z',
  chapter_count: 12,
  canon_fact_count: 8,
  archived: false,
  content_language: 'zh-CN',
  target_market: 'cn_web',
  publication_format: 'web_serial',
};

function json(route: Route, body: unknown, status = 200): Promise<void> {
  return route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });
}

test('ReviewWorkspacePage supports bulk selection, partial-skip banner, and card-scoped busy state', async ({ page }) => {
  let queueItems = [
    {
      candidate_id: 'cand-1',
      fact_type: 'power_rank',
      risk_tier: 'low',
      status: 'pending_review',
      source_chapter: 12,
      proposal_json: JSON.stringify({
        op: 'update',
        entity: '林渊 · 突破至筑基中期',
        new: { subject: '林渊', object: '筑基初期 → 筑基中期' },
        reason: '在黑石洞府闭关三日后，林渊借助寒玉髓成功冲破瓶颈。',
      }),
      reason: '在黑石洞府闭关三日后，林渊借助寒玉髓成功冲破瓶颈。',
    },
    {
      candidate_id: 'cand-2',
      fact_type: 'item',
      risk_tier: 'medium',
      status: 'pending_review',
      source_chapter: 12,
      proposal_json: JSON.stringify({
        op: 'add',
        entity: '玄铁断剑 · 归属林渊',
        new: { name: '玄铁断剑（残）', owner: '林渊（储物袋）' },
        reason: '林渊于古战场遗迹石碑下拾获残破玄铁剑。',
      }),
      reason: '林渊于古战场遗迹石碑下拾获残破玄铁剑。',
    },
    {
      candidate_id: 'cand-3',
      fact_type: 'world_rule',
      risk_tier: 'low',
      status: 'pending_review',
      source_chapter: 12,
      proposal_json: JSON.stringify({
        op: 'add',
        entity: '灵脉潮汐 · 每甲子一次',
        new: { description: '青岚山脉地底灵脉每六十年迎来一次大潮汐' },
        reason: '青岚山脉地底灵脉每六十年迎来一次大潮汐。',
      }),
      reason: '青岚山脉地底灵脉每六十年迎来一次大潮汐。',
    },
  ];

  const batchPayloads: Array<Record<string, unknown>> = [];

  await page.route('**/health', (route) => json(route, { status: 'ok', version: 'test' }));
  await page.route('**/v1/**', async (route) => {
    const url = new URL(route.request().url());
    const path = url.pathname;
    if (path === '/v1/projects') return json(route, [project]);
    if (path === '/v1/projects/demo') return json(route, project);
    if (path === '/v1/demo/reviews') return json(route, queueItems);
    if (path === '/v1/demo/staging') return json(route, []);
    if (path === '/v1/demo/reviews/batch_approve' && route.request().method() === 'POST') {
      const body = route.request().postDataJSON() as Record<string, unknown>;
      batchPayloads.push(body);
      // Approve cand-1 and cand-3, skip cand-2 due to conflict
      queueItems = queueItems.filter((item) => item.candidate_id === 'cand-2');
      return json(route, {
        approved: [
          { candidate_id: 'cand-1', fact_id: 'fact-1', new_status: 'canon' },
          { candidate_id: 'cand-3', fact_id: 'fact-3', new_status: 'canon' },
        ],
        skipped: [
          { candidate_id: 'cand-2', reason: 'has_conflict_flags' },
        ],
      });
    }
    return json(route, []);
  });

  await page.goto('/studio/demo/review');

  await expect(page.getByRole('heading', { name: '审核印刷台' })).toBeVisible();
  await expect(page.getByText('全选 (3)')).toBeVisible();
  await expect(page.getByText('已选 0 项')).toBeVisible();

  const conflictGuard = page.getByLabel('跳过存在冲突的条目');
  await expect(conflictGuard).toBeChecked();

  const batchBtn = page.getByRole('button', { name: /批量确认已选/ });
  await expect(batchBtn).toBeDisabled();

  // Select all 3 items
  await page.getByLabel('全选 (3)').check();
  await expect(page.getByText('已选 3 项')).toBeVisible();
  await expect(page.getByRole('button', { name: '批量确认已选 (3)' })).toBeEnabled();

  await batchBtn.click();

  expect(batchPayloads).toEqual([{
    candidate_ids: ['cand-1', 'cand-2', 'cand-3'],
    actor: 'web-author',
    require_no_conflict: true,
  }]);

  const banner = page.getByRole('status');
  await expect(banner).toContainText('已确认 2 条设定');
  await expect(banner).toContainText('跳过 1 条条目');
  await expect(banner).toContainText('玄铁断剑 · 归属林渊');
  await expect(banner).toContainText('存在设定冲突，已按保护策略跳过');

  // Skipped item remains in the queue
  await expect(page.getByRole('heading', { name: '玄铁断剑 · 归属林渊' })).toBeVisible();
  await expect(page.getByRole('heading', { name: '林渊 · 突破至筑基中期' })).toHaveCount(0);
});

test('WorldWorkspacePage supports inline fact revert confirmation, 404 error handling, and refresh', async ({ page }: { page: Page }) => {
  let bibleText = '# 已确认设定总览（截至第 12 章）\n\n### power_rank\n- 林渊：筑基中期 *(ch.12)*';
  let searchHits = [
    { id: 'fact-multi', chapter: 12, snippet: '境界: 林渊突破至筑基中期' },
    { id: 'fact-single', chapter: 12, snippet: '物品: 寒玉髓归属林渊' },
  ];
  const revertCalls: Array<{ path: string; body: Record<string, unknown> }> = [];

  await page.route('**/health', (route) => json(route, { status: 'ok', version: 'test' }));
  await page.route('**/v1/**', async (route) => {
    const url = new URL(route.request().url());
    const path = url.pathname;
    if (path === '/v1/projects') return json(route, [project]);
    if (path === '/v1/projects/demo') return json(route, project);
    if (path === '/v1/demo/bible') {
      return json(route, { content: bibleText, rendered_from: {}, is_readonly: true });
    }
    if (path === '/v1/demo/state') {
      return json(route, {
        as_of_chapter: 12,
        power_ranks: { 林渊: '筑基中期' },
        knowledge_edges: [],
        timeline_events: [],
        item_ownership: { 寒玉髓: '林渊' },
        gimmick_rules: [],
        numeric_facts: {},
      });
    }
    if (path === '/v1/demo/search/facts') {
      return json(route, { mode: 'bm25', hits: searchHits });
    }
    if (path === '/v1/demo/facts/fact-single/revert' && route.request().method() === 'POST') {
      revertCalls.push({ path, body: route.request().postDataJSON() as Record<string, unknown> });
      return json(route, { detail: 'fact fact-single 没有可回退的前一版本（只有 1 条修订）' }, 404);
    }
    if (path === '/v1/demo/facts/fact-multi/revert' && route.request().method() === 'POST') {
      revertCalls.push({ path, body: route.request().postDataJSON() as Record<string, unknown> });
      bibleText = '# 已确认设定总览（截至第 12 章）\n\n### power_rank\n- 林渊：筑基初期 *(ch.10)*';
      searchHits = [
        { id: 'fact-multi', chapter: 10, snippet: '境界: 林渊处于筑基初期' },
        { id: 'fact-single', chapter: 12, snippet: '物品: 寒玉髓归属林渊' },
      ];
      return json(route, {
        fact_id: 'fact-multi',
        reverted_to: 'rev-1',
        promotion_log_id: 'plog-9',
      });
    }
    return json(route, []);
  });

  await page.goto('/studio/demo/world');
  await expect(page.getByRole('heading', { name: '世界档案室' })).toBeVisible();

  await page.getByLabel('检索已确认设定').fill('林渊');
  await page.getByRole('button', { name: '检索', exact: true }).click();

  await expect(page.getByText('境界: 林渊突破至筑基中期')).toBeVisible();
  await expect(page.getByText('物品: 寒玉髓归属林渊')).toBeVisible();

  // 1. Attempt to revert single-revision fact -> 404 explanation, search results preserved
  const revertButtons = page.getByRole('button', { name: '回退上一版' });
  await expect(revertButtons).toHaveCount(2);
  await revertButtons.nth(1).click();

  const dialog = page.getByRole('dialog');
  await expect(dialog).toBeVisible();
  const confirmBtn = dialog.getByRole('button', { name: '确认回退' });
  await expect(confirmBtn).toBeDisabled();

  await dialog.getByLabel('回退原因（必填）').fill('测试单版本回退');
  await expect(confirmBtn).toBeEnabled();
  await confirmBtn.click();

  await expect(dialog.getByRole('alert')).toContainText('这条设定目前只有一个版本，没有更早的修订可供回退。');
  await dialog.getByRole('button', { name: '取消' }).click();
  await expect(dialog).toHaveCount(0);
  // Search results remain intact after 404
  await expect(page.getByText('物品: 寒玉髓归属林渊')).toBeVisible();

  // 2. Revert multi-revision fact -> succeeds and refreshes Bible + search results
  await revertButtons.nth(0).click();
  await expect(dialog).toBeVisible();
  await dialog.getByLabel('回退原因（必填）').fill('第 12 章误判境界，恢复筑基初期');
  await dialog.getByRole('button', { name: '确认回退' }).click();

  await expect(dialog).toHaveCount(0);
  await expect(page.getByRole('status')).toContainText('已将该设定回退到上一版本');
  await expect(page.locator('.world-bible-card')).toContainText('林渊：筑基初期');
  await expect(page.getByText('境界: 林渊处于筑基初期')).toBeVisible();

  expect(revertCalls).toEqual([
    {
      path: '/v1/demo/facts/fact-single/revert',
      body: { actor: 'web-author', reason: '测试单版本回退' },
    },
    {
      path: '/v1/demo/facts/fact-multi/revert',
      body: { actor: 'web-author', reason: '第 12 章误判境界，恢复筑基初期' },
    },
  ]);
});
