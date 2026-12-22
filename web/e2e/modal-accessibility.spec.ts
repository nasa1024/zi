import { expect, test } from '@playwright/test';
import type { Locator, Page, Route } from '@playwright/test';

async function json(route: Route, body: unknown, status = 200): Promise<void> {
  await route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });
}

async function assertFocusStaysInsideDialog(page: Page, dialog: Locator, steps = 10): Promise<void> {
  const isInside = async (): Promise<boolean> => dialog.evaluate((node) => (
    document.activeElement !== null && node.contains(document.activeElement)
  ));

  expect(await isInside()).toBe(true);
  for (let i = 0; i < steps; i += 1) {
    await page.keyboard.press('Tab');
    expect(await isInside()).toBe(true);
  }
  for (let i = 0; i < steps; i += 1) {
    await page.keyboard.press('Shift+Tab');
    expect(await isInside()).toBe(true);
  }
}

test('CreateProjectModal traps focus, manages step focus, supports roving tabs, and respects busy Escape', async ({ page }) => {
  const suggestGate: { release: () => void } = { release: () => undefined };

  await page.route('**/health', (route) => json(route, { status: 'ok', version: 'test' }));
  await page.route('**/v1/**', async (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path === '/v1/projects') return json(route, []);
    if (path === '/v1/catalogs/writing-profiles') {
      return json(route, [
        {
          id: 'cn_web_serial_default',
          version: '1.0',
          name: '中文网文默认风格',
          description: '快节奏强钩子连载写作风格。',
          preview: '每章推进清晰，结尾留悬念。',
          content_language: 'zh-CN',
          target_market: 'cn_web',
          publication_format: 'web_serial',
          default_story_tags: ['cultivation'],
          prompt_rules: { pov: 'third_person_limited', tense: 'past', pace: 'fast' },
          quality_rules: { chapter_word_range: [2200, 3200] },
        },
      ]);
    }
    if (path === '/v1/catalogs/genres') {
      return json(route, [
        { id: 'xuanhuan', label: '玄幻' },
        { id: 'xianxia', label: '仙侠' },
      ]);
    }
    if (path === '/v1/projects/setup/suggest') {
      await new Promise<void>((resolve) => { suggestGate.release = resolve; });
      return json(route, {
        candidates: [
          {
            genre: 'xuanhuan',
            premise: '废柴少年觉醒星辰剑意。',
            power_system: '斗气',
            protagonist: '林尘',
            main_conflict: '复仇雪耻',
            power_ranks: ['炼气', '筑基'],
          },
        ],
        degraded: false,
      });
    }
    return json(route, []);
  });

  await page.goto('/studio');

  const openButton = page.getByRole('button', { name: '＋ 新建一本书' });
  await openButton.focus();
  await openButton.click();

  const dialog = page.locator('dialog.project-wizard');
  await expect(dialog).toBeVisible();
  await expect(page.locator('#cp-name')).toBeFocused();

  await assertFocusStaysInsideDialog(page, dialog, 8);

  // Advance step 0 -> step 1
  await dialog.getByRole('button', { name: '下一步 →' }).click();
  await expect(page.locator('#wizard-style-title')).toBeFocused();

  // Advance step 1 -> step 2
  const nextStepButton = dialog.getByRole('button', { name: '下一步 →' });
  await expect(nextStepButton).toBeEnabled();
  await nextStepButton.click();
  await expect(page.locator('#wizard-plot-title')).toBeFocused();

  // Verify roving tablist semantics and keyboard navigation
  const manualTab = dialog.getByRole('tab', { name: '✍️ 自己填' });
  const generateTab = dialog.getByRole('tab', { name: '✨ 系统生成选项' });

  await expect(generateTab).toHaveAttribute('aria-selected', 'true');
  await expect(generateTab).toHaveAttribute('tabindex', '0');
  await expect(manualTab).toHaveAttribute('aria-selected', 'false');
  await expect(manualTab).toHaveAttribute('tabindex', '-1');

  const manualPanelId = await manualTab.getAttribute('aria-controls');
  const generatePanelId = await generateTab.getAttribute('aria-controls');
  expect(manualPanelId).toBeTruthy();
  expect(generatePanelId).toBeTruthy();
  await expect(dialog.locator(`#${manualPanelId}`)).toHaveAttribute('role', 'tabpanel');
  await expect(dialog.locator(`#${generatePanelId}`)).toHaveAttribute('role', 'tabpanel');

  await generateTab.focus();
  await page.keyboard.press('ArrowLeft');
  await expect(manualTab).toBeFocused();
  await expect(manualTab).toHaveAttribute('aria-selected', 'true');
  await expect(manualTab).toHaveAttribute('tabindex', '0');
  await expect(generateTab).toHaveAttribute('tabindex', '-1');

  await page.keyboard.press('Tab');
  const activePanelIdAfterTab = await dialog.evaluate(() => (
    document.activeElement?.closest('[role="tabpanel"]')?.id ?? null
  ));
  expect(activePanelIdAfterTab).toBe(manualPanelId);

  await manualTab.focus();
  await page.keyboard.press('End');
  await expect(generateTab).toBeFocused();
  await expect(generateTab).toHaveAttribute('aria-selected', 'true');

  await page.keyboard.press('Home');
  await expect(manualTab).toBeFocused();
  await expect(manualTab).toHaveAttribute('aria-selected', 'true');

  await page.keyboard.press('ArrowRight');
  await expect(generateTab).toBeFocused();
  await expect(generateTab).toHaveAttribute('aria-selected', 'true');

  // Return step 2 -> step 1 -> step 0 and verify deterministic focus
  await dialog.getByRole('button', { name: '← 上一步' }).click();
  await expect(page.locator('#wizard-style-title')).toBeFocused();
  await dialog.getByRole('button', { name: '← 上一步' }).click();
  await expect(page.locator('#cp-name')).toBeFocused();

  // Go back to step 2 and verify Escape is ignored while generating (busy)
  await dialog.getByRole('button', { name: '下一步 →' }).click();
  await dialog.getByRole('button', { name: '下一步 →' }).click();
  await dialog.getByRole('button', { name: '✨ 生成 3 个候选' }).click();
  await expect(dialog.getByRole('button', { name: /生成中/ })).toBeDisabled();

  await page.keyboard.press('Escape');
  await expect(dialog).toBeVisible();

  suggestGate.release();
  await expect(dialog.getByRole('button', { name: '🔄 重新换一批' })).toBeVisible();

  // Escape now closes the modal and restores focus to the opener button
  await page.keyboard.press('Escape');
  await expect(dialog).toBeHidden();
  await expect(openButton).toBeFocused();
});

test('ReplanDialog traps focus, exposes aria-pressed and live status preview, and restores focus on Escape', async ({ page }) => {
  const replanGate: { release: () => void } = { release: () => undefined };

  await page.route('**/health', (route) => json(route, { status: 'ok', version: 'test' }));
  await page.route('**/v1/**', async (route) => {
    const path = new URL(route.request().url()).pathname;
    const method = route.request().method();

    if (path === '/v1/projects/replan-book') {
      return json(route, {
        project_id: 'replan-book',
        name: '重规划测试书',
        genre: '悬疑',
        db_path: '/tmp/replan-book.db',
        created_at: '2026-08-30T08:00:00Z',
        chapter_count: 4,
        canon_fact_count: 5,
        archived: false,
        content_language: 'zh-CN',
      });
    }
    if (path === '/v1/replan-book/story-map') {
      return json(route, {
        plan: null,
        arcs: [],
        volumes: [],
        chapters: [
          { chapter: 4, title: '第四章', goal: '推进调查', status: 'drafted', plan_version: 1, locked: false },
        ],
      });
    }
    if (path === '/v1/replan-book/chapter-cards') {
      return json(route, [
        { chapter: 4, title: '第四章', goal: '推进调查', status: 'drafted', plan_version: 1 },
      ]);
    }
    if (path === '/v1/replan-book/chapters/4/draft') {
      return json(route, {
        chapter: 4,
        revision_id: 'rev-4',
        revision_round: 1,
        draft_text: '林默推开了档案室的门。',
        word_count: 11,
      });
    }
    if (path === '/v1/replan-book/chapters/4/contract') {
      return json(route, { detail: 'not found' }, 404);
    }
    if (path === '/v1/replan-book/chapters/4/alignment') {
      return json(route, {
        chapter: 4,
        goal_score: 0.72,
        beat_score: 0.65,
        arc_score: 0.7,
        volume_score: 0.8,
        reveal_score: 1,
        divergence_score: 0.34,
        level: 'major',
        recommended_plan_action: 'replan',
        decision: '建议接受当前正文并重排后续章节。',
        hard_reveal: false,
        detail: {},
        evidence_spans: [],
      });
    }
    if (path === '/v1/replan-book/chapters/4/replan' && method === 'POST') {
      await new Promise<void>((resolve) => { replanGate.release = resolve; });
      return json(route, {
        decision_id: 'dec-replan-1',
        start_chapter: 5,
        horizon: 5,
        recommended_option_id: 'opt-1',
        candidates: [
          { option_id: 'opt-1', title: '路线 A', summary: '顺着档案线索继续深挖', chapters: [] },
          { option_id: 'opt-2', title: '路线 B', summary: '转入反派视角施压', chapters: [] },
        ],
      });
    }
    return json(route, []);
  });

  await page.goto('/studio/replan-book/write/4#proofread');

  const triggerButton = page.getByRole('button', { name: '接受并更新后续' });
  await expect(triggerButton).toBeVisible();
  await triggerButton.focus();
  await triggerButton.click();

  const dialog = page.locator('dialog.replan-dialog');
  await expect(dialog).toBeVisible();

  await assertFocusStaysInsideDialog(page, dialog, 8);

  const patchButton = dialog.getByRole('button', { name: /局部补丁/ });
  const fullReplanButton = dialog.getByRole('button', { name: /完整重排/ });
  await expect(patchButton).toHaveAttribute('aria-pressed', 'true');
  await expect(fullReplanButton).toHaveAttribute('aria-pressed', 'false');

  await fullReplanButton.click();
  await expect(patchButton).toHaveAttribute('aria-pressed', 'false');
  await expect(fullReplanButton).toHaveAttribute('aria-pressed', 'true');

  // Generate preview and verify Escape is blocked while busy
  await dialog.getByRole('button', { name: '生成修订路线' }).click();
  await expect(dialog.getByRole('button', { name: '正在重排…' })).toBeDisabled();
  await page.keyboard.press('Escape');
  await expect(dialog).toBeVisible();

  replanGate.release();

  const preview = dialog.locator('.replan-preview');
  await expect(preview).toBeVisible();
  await expect(preview).toHaveAttribute('role', 'status');
  await expect(preview).toHaveAttribute('aria-live', 'polite');
  await expect(preview).toContainText('已生成 2 条未来路线');

  // Escape closes the dialog and restores focus to the triggering button
  await page.keyboard.press('Escape');
  await expect(dialog).toBeHidden();
  await expect(triggerButton).toBeFocused();
});

test('WritingWorkspacePage navigation guard traps focus, ignores backdrop click, and restores focus on Escape', async ({ page }) => {
  await page.route('**/health', (route) => json(route, { status: 'ok', version: 'test' }));
  await page.route('**/v1/**', async (route) => {
    const path = new URL(route.request().url()).pathname;

    if (path === '/v1/projects/guard-book') {
      return json(route, {
        project_id: 'guard-book',
        name: '护栏测试书',
        genre: '悬疑',
        db_path: '/tmp/guard-book.db',
        created_at: '2026-08-30T08:00:00Z',
        chapter_count: 2,
        canon_fact_count: 3,
        archived: false,
        content_language: 'zh-CN',
      });
    }
    if (path === '/v1/guard-book/story-map') {
      return json(route, {
        plan: null,
        arcs: [],
        volumes: [],
        chapters: [
          { chapter: 1, title: '第一章', goal: '开篇', status: 'drafted', plan_version: 1, locked: false },
        ],
      });
    }
    if (path === '/v1/guard-book/chapter-cards') {
      return json(route, [
        { chapter: 1, title: '第一章', goal: '开篇', status: 'drafted', plan_version: 1 },
      ]);
    }
    if (path === '/v1/guard-book/chapters/1/draft') {
      return json(route, {
        chapter: 1,
        revision_id: 'rev-1',
        revision_round: 1,
        draft_text: '原始内容。',
        word_count: 5,
      });
    }
    if (path === '/v1/guard-book/chapters/1/contract' || path === '/v1/guard-book/chapters/1/alignment') {
      return json(route, { detail: 'not found' }, 404);
    }
    return json(route, []);
  });

  await page.goto('/studio/guard-book/write/1');

  const editor = page.getByRole('textbox', { name: '第 1 章正文' });
  await editor.fill('原始内容。\n未保存的新增段落。');

  const planLink = page.locator('.workspace-primary-nav a[href*="/plan"]');
  await planLink.focus();
  await planLink.click();

  const guard = page.locator('dialog.writing-navigation-guard');
  await expect(guard).toBeVisible();
  await expect(guard.getByRole('button', { name: '留在本章' })).toBeFocused();

  await assertFocusStaysInsideDialog(page, guard, 6);

  // Clicking outside on the backdrop must NOT dismiss the unsaved-changes guard
  await page.mouse.click(8, 8);
  await expect(guard).toBeVisible();

  // Pressing Escape dismisses the guard and returns focus to the triggering link
  await page.keyboard.press('Escape');
  await expect(guard).toBeHidden();
  await expect(planLink).toBeFocused();
});
