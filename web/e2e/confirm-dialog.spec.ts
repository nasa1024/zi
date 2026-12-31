import { expect, test } from '@playwright/test';
import type { Locator, Page, Route } from '@playwright/test';

async function json(route: Route, body: unknown, status = 200): Promise<void> {
  await route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });
}

async function expectFocusTrappedInDialog(page: Page, dialog: Locator, steps = 8): Promise<void> {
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

const settingsProject = {
  project_id: 'confirm-book',
  name: '雾城长卷',
  genre: 'xuanhuan',
  primary_genre: 'xuanhuan',
  db_path: '/tmp/confirm-book.db',
  created_at: '2026-08-30T08:00:00Z',
  chapter_count: 4,
  canon_fact_count: 6,
  archived: false,
  content_language: 'zh-CN',
  target_market: 'cn_web',
};

const profileCatalog = [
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
];

const initialWritingProfile = {
  project_id: 'confirm-book',
  content_language: 'zh-CN',
  target_market: 'cn_web',
  publication_format: 'web_serial',
  primary_genre: 'xuanhuan',
  story_tags: ['cultivation'],
  audience_rating: 'general',
  content_warnings: [],
  writing_profile_id: 'cn_web_serial_default',
  writing_profile_version: 1,
  writing_profile_effective_from_chapter: 1,
  writing_profile_overrides: {},
  profile: profileCatalog[0],
  history: [],
};

const memorySettings = {
  enable_l2: true,
  enable_vector: true,
  enable_l3: true,
  enable_summaries: true,
  l2_every_n_chapters: 3,
  l2_max_scenes_per_chapter: 6,
  vector_top_k: 5,
  summary_window_chapters: 5,
  embedding_provider: 'openai',
  embedding_model: 'text-embedding-3-small',
  env_overrides: [],
};

const memoryHealth = {
  project_id: 'confirm-book',
  latest_chapter: 4,
  layers: {
    l0: { completed_chapters: 4, chapters: 4, rows: 4, coverage_pct: 100, details: { files_present: 4 } },
    l1: { completed_chapters: 4, chapters: 4, rows: 12, coverage_pct: 100, details: { anchored: 12 } },
    l2: { completed_chapters: 4, chapters: 4, rows: 8, coverage_pct: 100, details: { vectors: 8 } },
    summaries: { completed_chapters: 4, chapters: 4, rows: 4, coverage_pct: 100, details: {} },
  },
  warnings: [],
};

test('SettingsWorkspacePage high-risk profile confirm cancels cleanly without error banner and confirms with confirm_high_risk', async ({ page }) => {
  let nativeDialogs = 0;
  page.on('dialog', (dialog) => {
    nativeDialogs += 1;
    void dialog.dismiss();
  });

  const patchPayloads: Array<Record<string, unknown>> = [];
  let releaseConfirmedSave!: () => void;
  const confirmedSaveGate = new Promise<void>((resolve) => {
    releaseConfirmedSave = resolve;
  });

  await page.route('**/health', (route) => json(route, { status: 'ok', version: 'test' }));
  await page.route('**/v1/**', async (route) => {
    const path = new URL(route.request().url()).pathname;
    const method = route.request().method();

    if (path === '/v1/projects') return json(route, [settingsProject]);
    if (path === '/v1/projects/confirm-book') return json(route, settingsProject);
    if (path === '/v1/confirm-book/writing-profile' && method === 'GET') {
      return json(route, initialWritingProfile);
    }
    if (path === '/v1/confirm-book/writing-profile' && method === 'PATCH') {
      const body = route.request().postDataJSON() as Record<string, unknown>;
      patchPayloads.push(body);
      if (!body.confirm_high_risk) {
        return json(
          route,
          {
            detail: {
              code: 'high_risk_confirmation_required',
              message: 'Changing narrative POV or tense requires confirmation.',
            },
          },
          409,
        );
      }
      await confirmedSaveGate;
      return json(route, {
        ...initialWritingProfile,
        writing_profile_version: 2,
        writing_profile_effective_from_chapter: 5,
        writing_profile_overrides: body.writing_profile_overrides ?? {},
      });
    }
    if (path === '/v1/catalogs/writing-profiles') return json(route, profileCatalog);
    if (path === '/v1/catalogs/genres') return json(route, [{ id: 'xuanhuan', label: '玄幻' }]);
    if (path === '/v1/confirm-book/memory/settings') return json(route, memorySettings);
    if (path === '/v1/confirm-book/memory/health') return json(route, memoryHealth);
    if (path === '/v1/confirm-book/agent/sessions') return json(route, []);
    return json(route, []);
  });

  await page.goto('/studio/confirm-book/settings');
  await page.getByRole('button', { name: '修改未来章节配置' }).click();

  await page.locator('#settings-profile-pov').selectOption('first_person');
  await page.locator('#settings-reason').fill('第五章起改为第一人称');

  const saveButton = page.getByRole('button', { name: '保存新版本' });
  await saveButton.click();

  const dialog = page.getByRole('dialog', { name: '确认保存高风险写作配置？' });
  await expect(dialog).toBeVisible();
  await expect(dialog.getByText('这次修改会改变叙事视角或时态，只能从下一章起生效。仍要保存新版本吗？')).toBeVisible();

  const cancelButton = dialog.getByRole('button', { name: '取消' });
  await expect(cancelButton).toBeFocused();
  await expectFocusTrappedInDialog(page, dialog, 6);

  // Escape closes the dialog, restores focus to Save button, preserves edits, and shows no error banner.
  await page.keyboard.press('Escape');
  await expect(dialog).toBeHidden();
  await expect(saveButton).toBeFocused();
  await expect(page.locator('#settings-reason')).toHaveValue('第五章起改为第一人称');
  await expect(page.locator('#settings-profile-pov')).toHaveValue('first_person');
  await expect(page.locator('.writing-profile-panel [role="alert"]')).toHaveCount(0);

  // Reopen and cancel via Cancel button — still no error banner and focus returns to Save button.
  await saveButton.click();
  await expect(dialog).toBeVisible();
  await expect(cancelButton).toBeFocused();
  await cancelButton.click();
  await expect(dialog).toBeHidden();
  await expect(saveButton).toBeFocused();
  await expect(page.locator('.writing-profile-panel [role="alert"]')).toHaveCount(0);

  // Reopen and confirm — busy state locks Escape/backdrop dismissal until request settles.
  await saveButton.click();
  await expect(dialog).toBeVisible();
  await dialog.getByRole('button', { name: '确认保存' }).click();
  await expect(dialog.getByRole('button', { name: '保存中…' })).toBeDisabled();
  await expect(cancelButton).toBeDisabled();

  await page.keyboard.press('Escape');
  await expect(dialog).toBeVisible();
  await page.locator('.confirm-modal-backdrop').click({ position: { x: 8, y: 8 } });
  await expect(dialog).toBeVisible();

  releaseConfirmedSave();
  await expect(dialog).toBeHidden();
  await expect(page.getByText('写作配置第 2 版已保存，从第 5 章生效。')).toBeVisible();
  expect(patchPayloads.at(-1)?.confirm_high_risk).toBe(true);
  expect(nativeDialogs).toBe(0);
});

test('MemoryPanel rebuild uses ConfirmDialog, aborts on cancel, locks dismissal while rebuilding, and restores focus', async ({ page }) => {
  let nativeDialogs = 0;
  page.on('dialog', (dialog) => {
    nativeDialogs += 1;
    void dialog.dismiss();
  });

  let rebuildCalls = 0;
  let releaseRebuild!: () => void;
  const rebuildGate = new Promise<void>((resolve) => {
    releaseRebuild = resolve;
  });

  await page.route('**/health', (route) => json(route, { status: 'ok', version: 'test' }));
  await page.route('**/v1/**', async (route) => {
    const path = new URL(route.request().url()).pathname;
    const method = route.request().method();

    if (path === '/v1/projects') return json(route, [settingsProject]);
    if (path === '/v1/projects/confirm-book') return json(route, settingsProject);
    if (path === '/v1/confirm-book/writing-profile') return json(route, initialWritingProfile);
    if (path === '/v1/catalogs/writing-profiles') return json(route, profileCatalog);
    if (path === '/v1/catalogs/genres') return json(route, [{ id: 'xuanhuan', label: '玄幻' }]);
    if (path === '/v1/confirm-book/memory/settings') return json(route, memorySettings);
    if (path === '/v1/confirm-book/memory/health') return json(route, memoryHealth);
    if (path === '/v1/confirm-book/memory/rebuild' && method === 'POST') {
      rebuildCalls += 1;
      await rebuildGate;
      return json(route, {
        project_id: 'confirm-book',
        result: {
          l0: { drafts: 4 },
          l1: { atoms: 12 },
          l2: { processed: 4 },
          vectors: { indexed: 8 },
          health: memoryHealth,
        },
      });
    }
    if (path === '/v1/confirm-book/agent/sessions') return json(route, []);
    return json(route, []);
  });

  await page.goto('/studio/confirm-book/settings');
  const rebuildButton = page.getByRole('button', { name: '♻ 一键重建全部记忆' });
  await expect(rebuildButton).toBeVisible();
  await rebuildButton.click();

  const dialog = page.getByRole('dialog', { name: '重建全部项目记忆？' });
  await expect(dialog).toBeVisible();
  const cancelButton = dialog.getByRole('button', { name: '取消' });
  await expect(cancelButton).toBeFocused();
  await expectFocusTrappedInDialog(page, dialog, 6);

  // Cancel aborts rebuild and returns focus to rebuild button.
  await cancelButton.click();
  await expect(dialog).toBeHidden();
  await expect(rebuildButton).toBeFocused();
  expect(rebuildCalls).toBe(0);

  // Confirm starts rebuild and locks dismissal while running.
  await rebuildButton.click();
  await expect(dialog).toBeVisible();
  await dialog.getByRole('button', { name: '确认重建' }).click();
  await expect(dialog.getByRole('button', { name: '重建中…' })).toBeDisabled();

  await page.keyboard.press('Escape');
  await expect(dialog).toBeVisible();
  await page.locator('.confirm-modal-backdrop').click({ position: { x: 8, y: 8 } });
  await expect(dialog).toBeVisible();

  releaseRebuild();
  await expect(dialog).toBeHidden();
  await expect(page.getByText('原始正文层 4 章已索引 · 证据层 12 条记录 · 场景记忆层 4 章已聚合 · 8 条向量')).toBeVisible();
  expect(rebuildCalls).toBe(1);
  expect(nativeDialogs).toBe(0);
});

test('ReferenceWorkbench confirms before discarding edits on card switch and regenerate', async ({ page }) => {
  let nativeDialogs = 0;
  page.on('dialog', (dialog) => {
    nativeDialogs += 1;
    void dialog.dismiss();
  });

  let adaptCalls = 0;
  let releaseAdapt!: () => void;
  const adaptGate = new Promise<void>((resolve) => {
    releaseAdapt = resolve;
  });

  const refProject = {
    ...settingsProject,
    project_id: 'ref-confirm-book',
    name: '雾港回声',
    chapter_count: 0,
  };

  const adaptationOne = {
    title: '雾城守夜人',
    summary: '守夜人揭开浓雾背后的记忆交易。',
    setting: {
      premise: '守夜人发现浓雾会改写城市记忆',
      world_setting: '常年浓雾的港口城市',
      power_system: '守夜人九阶',
      protagonist: '落魄守夜人',
      main_conflict: '雾中势力抹除真相',
      opening_hook: '一盏不熄的灯',
      target_audience: '悬疑成长读者',
      tone: '冷峻',
      power_ranks: ['见习', '守灯'],
    },
    characters: [{ slot: 'protagonist', name: '林默', identity: '守夜人', lie: '', want: '', need: '', relation: '' }],
    chapter_goals: [{ index: 1, goal: '发现第一处被改写的记忆' }],
  };

  const adaptationTwo = {
    title: '沉钟寻迹人',
    summary: '沉钟敲响后，失踪的岛民重新出现。',
    setting: {
      premise: '海底古钟每次鸣响都会换走一座岛的时间',
      world_setting: '群岛潮汐世界',
      power_system: '潮汐律令',
      protagonist: '打捞船学徒',
      main_conflict: '海渊议会封锁真相',
      opening_hook: '捞起写着自己名字的怀表',
      target_audience: '奇幻冒险读者',
      tone: '神秘',
      power_ranks: ['听潮', '驭浪'],
    },
    characters: [{ slot: 'protagonist', name: '顾潮', identity: '打捞学徒', lie: '', want: '', need: '', relation: '' }],
    chapter_goals: [{ index: 1, goal: '打捞到刻着自己名字的怀表' }],
  };

  const baseBlueprint = {
    id: 'bp-confirm',
    status: 'analyzed',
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
    character_slots: [],
    setting_archetype: { world_type: '低魔都市', power_ladder: ['一阶'], conflict_engine: '记忆被抹除', opening_situation: '落魄开局', growth_loop: '查案升级' },
    chapters: [],
    adaptations: [adaptationOne, adaptationTwo],
    rewrite_hints: null,
    applied: null,
    degraded: { structure: false, style: false, archetype: false, adaptation: false, reasons: {} },
  };

  await page.route('**/health', (route) => json(route, { status: 'ok', version: 'test' }));
  await page.route('**/v1/**', async (route) => {
    const path = new URL(route.request().url()).pathname;
    const method = route.request().method();

    if (path === '/v1/projects') return json(route, [refProject]);
    if (path === '/v1/projects/ref-confirm-book') return json(route, refProject);
    if (path === '/v1/ref-confirm-book/reference/blueprint' && method === 'GET') return json(route, baseBlueprint);
    if (path === '/v1/ref-confirm-book/reference/blueprint/bp-confirm/adapt' && method === 'POST') {
      adaptCalls += 1;
      await adaptGate;
      return json(route, {
        ...baseBlueprint,
        adaptations: [{ ...adaptationTwo, title: '新生成方案' }],
      });
    }
    if (path === '/v1/ref-confirm-book/story-map') return json(route, { plan: null, arcs: [], volumes: [], chapters: [] });
    if (path === '/v1/ref-confirm-book/agent/sessions') return json(route, []);
    return json(route, []);
  });

  await page.goto('/studio/ref-confirm-book/plan#reference');

  const cardOne = page.locator('.rw-plan').nth(0);
  const cardTwo = page.locator('.rw-plan').nth(1);
  await cardOne.click();

  const premiseInput = page.locator('.rw-editor label', { hasText: '一句话设定' }).locator('input');
  await premiseInput.fill('作者手工修改后的一句话设定');

  // Switching cards with edited === true opens ConfirmDialog; Escape cancels and preserves draft.
  await cardTwo.click();
  const switchDialog = page.getByRole('dialog', { name: '切换改写方案？' });
  await expect(switchDialog).toBeVisible();
  await expect(switchDialog.getByRole('button', { name: '取消' })).toBeFocused();
  await expectFocusTrappedInDialog(page, switchDialog, 6);

  await page.keyboard.press('Escape');
  await expect(switchDialog).toBeHidden();
  await expect(cardTwo).toBeFocused();
  await expect(premiseInput).toHaveValue('作者手工修改后的一句话设定');

  // Clicking Regenerate with edited === true opens ConfirmDialog; Cancel preserves draft.
  const regenButton = page.getByRole('button', { name: '重新生成 3 套改写方案' });
  await regenButton.click();
  const regenDialog = page.getByRole('dialog', { name: '重新生成改写方案？' });
  await expect(regenDialog).toBeVisible();
  await expect(regenDialog.getByRole('button', { name: '取消' })).toBeFocused();
  await regenDialog.getByRole('button', { name: '取消' }).click();
  await expect(regenDialog).toBeHidden();
  await expect(regenButton).toBeFocused();
  await expect(premiseInput).toHaveValue('作者手工修改后的一句话设定');
  expect(adaptCalls).toBe(0);

  // Confirming card switch loads card 2.
  await cardTwo.click();
  await expect(switchDialog).toBeVisible();
  await switchDialog.getByRole('button', { name: '确认切换' }).click();
  await expect(switchDialog).toBeHidden();
  await expect(premiseInput).toHaveValue('海底古钟每次鸣响都会换走一座岛的时间');

  // Edit card 2 and confirm regenerate — busy state locks Escape until adapt resolves.
  await premiseInput.fill('再次修改后的设定');
  await regenButton.click();
  await expect(regenDialog).toBeVisible();
  await regenDialog.getByRole('button', { name: '确认重新生成' }).click();
  await expect(regenDialog.getByRole('button', { name: '生成中…' })).toBeDisabled();

  await page.keyboard.press('Escape');
  await expect(regenDialog).toBeVisible();

  releaseAdapt();
  await expect(regenDialog).toBeHidden();
  await expect(page.locator('.rw-plan').first()).toContainText('新生成方案');
  expect(adaptCalls).toBe(1);
  expect(nativeDialogs).toBe(0);
});
