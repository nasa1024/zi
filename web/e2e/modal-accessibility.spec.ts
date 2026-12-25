import { expect, test } from '@playwright/test';
import type { Locator, Page, Route } from '@playwright/test';

async function json(route: Route, body: unknown, status = 200): Promise<void> {
  await route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });
}

async function expectFocusTrappedInDialog(page: Page, dialog: Locator, steps = 12): Promise<void> {
  for (let index = 0; index < steps; index += 1) {
    await page.keyboard.press('Tab');
    const inside = await dialog.evaluate((node) => node.contains(document.activeElement));
    expect(inside, `Tab #${index + 1} escaped dialog`).toBe(true);
  }
  for (let index = 0; index < steps; index += 1) {
    await page.keyboard.press('Shift+Tab');
    const inside = await dialog.evaluate((node) => node.contains(document.activeElement));
    expect(inside, `Shift+Tab #${index + 1} escaped dialog`).toBe(true);
  }
}

const project = {
  project_id: 'a11y-book',
  name: '无障碍验证书',
  genre: '悬疑',
  db_path: '/tmp/a11y-book.db',
  created_at: '2026-08-30T08:00:00Z',
  chapter_count: 4,
  canon_fact_count: 6,
  archived: false,
  content_language: 'zh-CN',
};

const alignmentReport = {
  chapter: 4,
  goal_score: 0.72,
  beat_score: 0.68,
  arc_score: 0.75,
  volume_score: 0.8,
  reveal_score: 1,
  divergence_score: 0.32,
  level: 'moderate',
  recommended_plan_action: 'patch',
  decision: '建议对后续 5 章做局部补丁。',
  hard_reveal: false,
  detail: {},
  evidence_spans: [],
};

async function mockStudioApis(
  page: Page,
  options: { holdSuggest?: () => Promise<void> } = {},
): Promise<void> {
  await page.route('**/health', (route) => json(route, { status: 'ok', version: 'test' }));
  await page.route('**/v1/**', async (route) => {
    const url = new URL(route.request().url());
    const path = url.pathname;
    const method = route.request().method();

    if (path === '/v1/projects') return json(route, [project]);
    if (path === '/v1/projects/a11y-book') return json(route, project);
    if (path === '/v1/catalogs/writing-profiles') {
      return json(route, [
        {
          id: 'cn_web_serial_default',
          version: '1.0',
          name: '中文网文标准',
          description: '强钩子、快节奏中文连载风格',
          preview: '以强节奏推进剧情并保持章末钩子。',
          language: 'zh-CN',
          market: 'cn_web',
          format: 'web_serial',
          prompt_rules: { pov: 'third_person_limited', tense: 'past', pace: 'fast' },
          quality_rules: { chapter_word_range: [2500, 3500] },
        },
      ]);
    }
    if (path === '/v1/catalogs/genres') {
      return json(route, [
        { id: 'xuanhuan', label: '玄幻' },
        { id: 'xuanyi', label: '悬疑' },
      ]);
    }
    if (path === '/v1/projects/setup/suggest' && method === 'POST') {
      if (options.holdSuggest) {
        await options.holdSuggest();
      }
      return json(route, {
        candidates: [
          {
            genre: 'xuanhuan',
            premise: '废柴少年觉醒吞噬古镜',
            power_system: '斗气',
            protagonist: '林渊',
            main_conflict: '家族复兴',
            power_ranks: ['炼气', '筑基'],
          },
        ],
        degraded: false,
      });
    }
    if (path === '/v1/a11y-book/story-map') {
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
    if (path === '/v1/a11y-book/chapter-cards') {
      return json(route, [
        { chapter: 4, title: '潮汐钟', goal: '读懂来自未来的信', status: 'drafted', plan_version: 2 },
        { chapter: 5, title: '失名列车', goal: '找回被抹去的名字', status: 'planned', plan_version: 2 },
      ]);
    }
    if (path === '/v1/a11y-book/chapters/4/draft' && method === 'GET') {
      return json(route, {
        chapter: 4,
        revision_id: 'rev-4',
        revision_round: 1,
        draft_text: '林默站在雨夜站台。',
        word_count: 9,
      });
    }
    if (path === '/v1/a11y-book/chapters/4/contract') {
      return json(route, { detail: 'not found' }, 404);
    }
    if (path === '/v1/a11y-book/chapters/4/alignment') return json(route, alignmentReport);
    if (path === '/v1/a11y-book/chapters/4/plan-versions') return json(route, []);
    if (path === '/v1/a11y-book/chapters/4/replan' && method === 'POST') {
      return json(route, {
        decision_id: 'dec-replan-4',
        applied: false,
        window: {
          decision_id: 'dec-replan-4',
          start_chapter: 5,
          horizon: 5,
          recommended_option_id: 'opt-1',
          candidates: [
            { option_id: 'opt-1', title: '局部修正线', summary: '维持主线收束。', chapters: [] },
            { option_id: 'opt-2', title: '提前揭秘线', summary: '提前揭示真相。', chapters: [] },
          ],
        },
      });
    }
    if (path === '/v1/a11y-book/pipeline/runs') return json(route, []);
    if (path.endsWith('/agent/sessions') || path.endsWith('/volumes')) return json(route, []);
    return json(route, []);
  });
}

test('CreateProjectModal traps focus, toggles advanced drawer, supports Radix Tabs keyboard navigation, blocks busy Escape, and restores focus', async ({ page }) => {
  let releaseSuggest!: () => void;
  const suggestGate = new Promise<void>((resolve) => {
    releaseSuggest = resolve;
  });

  await mockStudioApis(page, { holdSuggest: () => suggestGate });
  await page.goto('/studio');

  const opener = page.getByRole('button', { name: '＋ 新建一本书' });
  await opener.click();

  const dialog = page.getByRole('dialog');
  await expect(dialog).toBeVisible();
  await expect(page.locator('#root')).toHaveAttribute('aria-hidden', 'true');
  await expect(page.locator('#cp-name')).toBeFocused();
  await expect(dialog.getByRole('button', { name: '✨ 零输入开始创作' })).toBeVisible();

  await expectFocusTrappedInDialog(page, dialog, 8);

  // Expand the optional advanced drawer to access style and plot controls.
  const drawerToggle = dialog.getByRole('button', { name: /自定义风格与设定/ });
  await expect(drawerToggle).toHaveAttribute('aria-expanded', 'false');
  await drawerToggle.click();
  await expect(drawerToggle).toHaveAttribute('aria-expanded', 'true');
  await expect(dialog.locator('#drawer-style-title')).toBeVisible();
  await expect(dialog.locator('#drawer-plot-title')).toBeVisible();

  // Verify Radix Tabs semantics and keyboard navigation (ArrowLeft, ArrowRight, Home, End).
  const tablist = dialog.getByRole('tablist', { name: '设定模式' });
  const manualTab = tablist.getByRole('tab', { name: /自己填/ });
  const generateTab = tablist.getByRole('tab', { name: /系统生成选项/ });
  const referenceTab = tablist.getByRole('tab', { name: /参考书开局/ });

  await expect(generateTab).toHaveAttribute('aria-selected', 'true');
  const generatePanelId = await generateTab.getAttribute('aria-controls');
  expect(generatePanelId).toBeTruthy();
  await expect(dialog.locator(`[id="${generatePanelId}"][role="tabpanel"]`)).toBeVisible();

  await generateTab.focus();
  await page.keyboard.press('ArrowLeft');
  await expect(manualTab).toBeFocused();
  await expect(manualTab).toHaveAttribute('aria-selected', 'true');
  const manualPanelId = await manualTab.getAttribute('aria-controls');
  expect(manualPanelId).toBeTruthy();
  await expect(dialog.locator(`[id="${manualPanelId}"][role="tabpanel"]`)).toBeVisible();

  await page.keyboard.press('End');
  await expect(referenceTab).toBeFocused();
  await expect(referenceTab).toHaveAttribute('aria-selected', 'true');

  await page.keyboard.press('Home');
  await expect(manualTab).toBeFocused();
  await expect(manualTab).toHaveAttribute('aria-selected', 'true');

  await page.keyboard.press('ArrowRight');
  await expect(generateTab).toBeFocused();
  await expect(generateTab).toHaveAttribute('aria-selected', 'true');

  // Start generation (busy state): Escape and backdrop click must not close the modal.
  await dialog.getByRole('button', { name: /生成 3 个候选/ }).click();
  await expect(dialog.getByRole('button', { name: /生成中/ })).toBeDisabled();
  await page.keyboard.press('Escape');
  await expect(dialog).toBeVisible();
  await page.mouse.click(5, 5);
  await expect(dialog).toBeVisible();

  releaseSuggest();
  await expect(dialog.getByRole('button', { name: /重新换一批/ })).toBeVisible();

  // Once idle, Escape closes the modal and restores focus to the opener button.
  await page.keyboard.press('Escape');
  await expect(dialog).toBeHidden();
  await expect(page.locator('#root')).not.toHaveAttribute('aria-hidden', 'true');
  await expect(opener).toBeFocused();
});

test('ReplanDialog traps focus, exposes aria-pressed and live status preview, and closes on Escape with focus restoration', async ({ page }) => {
  await mockStudioApis(page);
  await page.goto('/studio/a11y-book/write/4');

  await page.getByRole('button', { name: /已发生 · 偏航检查/ }).click();
  const opener = page.getByRole('button', { name: '接受并更新后续' });
  await opener.click();

  const dialog = page.getByRole('dialog', { name: '接受第 4 章，重排未来' });
  await expect(dialog).toBeVisible();
  await expect(page.locator('.chapter-inspector')).toHaveAttribute('aria-hidden', 'true');
  await expect(page.locator('.story-spine')).toHaveAttribute('aria-hidden', 'true');

  const patchBtn = dialog.getByRole('button', { name: /局部补丁/ });
  const replanBtn = dialog.getByRole('button', { name: /完整重排/ });
  await expect(patchBtn).toBeFocused();
  await expect(patchBtn).toHaveAttribute('aria-pressed', 'true');
  await expect(replanBtn).toHaveAttribute('aria-pressed', 'false');

  await replanBtn.click();
  await expect(patchBtn).toHaveAttribute('aria-pressed', 'false');
  await expect(replanBtn).toHaveAttribute('aria-pressed', 'true');

  await expectFocusTrappedInDialog(page, dialog, 10);

  await dialog.getByRole('button', { name: '生成修订路线' }).click();
  const preview = dialog.locator('.replan-preview');
  await expect(preview).toBeVisible();
  await expect(preview).toHaveAttribute('role', 'status');
  await expect(preview).toHaveAttribute('aria-live', 'polite');

  await page.keyboard.press('Escape');
  await expect(dialog).toBeHidden();
  await expect(page.locator('.chapter-inspector')).not.toHaveAttribute('aria-hidden', 'true');
  await expect(opener).toBeFocused();
});

test('WritingWorkspacePage navigation guard focuses stay button, traps focus, ignores backdrop clicks, and restores focus on Escape', async ({ page }) => {
  await mockStudioApis(page);
  await page.goto('/studio/a11y-book/write/4');

  const editor = page.getByRole('textbox', { name: '第 4 章正文' });
  await editor.fill('林默站在雨夜站台，手里捏着未寄出的信。');

  const planLink = page.locator('.workspace-primary-nav a[href*="/plan"]');
  await planLink.click();

  const guard = page.getByRole('dialog', { name: '当前工作还没有安全落盘' });
  await expect(guard).toBeVisible();
  await expect(page.locator('.workspace-topbar')).toHaveAttribute('aria-hidden', 'true');
  await expect(page.locator('.story-spine')).toHaveAttribute('aria-hidden', 'true');

  const stayButton = guard.getByRole('button', { name: '留在本章' });
  await expect(stayButton).toBeFocused();

  await expectFocusTrappedInDialog(page, guard, 6);

  // Outside pointer click must NOT dismiss the navigation guard.
  await page.mouse.click(5, 5);
  await expect(guard).toBeVisible();

  // Escape dismisses the guard and restores focus to the triggering navigation link.
  await page.keyboard.press('Escape');
  await expect(guard).toBeHidden();
  await expect(page.locator('.workspace-topbar')).not.toHaveAttribute('aria-hidden', 'true');
  await expect(planLink).toBeFocused();
});
