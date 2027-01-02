import { expect, test } from '@playwright/test';
import type { Page, Route } from '@playwright/test';

const project = {
  project_id: 'demo',
  name: '演示长篇作品',
  genre: '玄幻',
  db_path: '/tmp/demo.db',
  created_at: '2026-08-30T08:00:00Z',
  chapter_count: 6,
  canon_fact_count: 12,
  archived: false,
  content_language: 'zh-CN',
};

const candidateText = '月台灯带在雨夜里亮起，林默翻开来自未来的手稿。'.repeat(10);

const alignmentReport = {
  chapter: 4,
  goal_score: 0.72,
  beat_score: 0.68,
  arc_score: 0.74,
  volume_score: 0.81,
  reveal_score: 1,
  divergence_score: 0.34,
  level: 'moderate',
  recommended_plan_action: 'patch',
  decision: '建议检查并修订未来 5 章。',
  hard_reveal: false,
  detail: {},
  evidence_spans: [
    {
      kind: 'beat',
      label: '关键伏笔',
      text: '潮汐钟提前停摆，引出后续卷核心谜题。',
    },
  ],
};

async function json(route: Route, body: unknown, status = 200): Promise<void> {
  await route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });
}

async function mockWorkspaceApis(page: Page): Promise<void> {
  await page.route('**/health', (route) => json(route, { status: 'ok', version: 'test' }));
  await page.route('**/v1/**', async (route) => {
    const url = new URL(route.request().url());
    const path = url.pathname;

    if (path === '/v1/projects') return json(route, [project]);
    if (path === '/v1/projects/demo') return json(route, project);
    if (path === '/v1/demo/story-map') {
      return json(route, {
        plan: { title: '第一卷', summary: '雨夜启程' },
        arcs: [],
        volumes: [],
        chapters: Array.from({ length: 12 }, (_, idx) => ({
          chapter: idx + 1,
          title: `第 ${idx + 1} 章标题`,
          goal: `推进第 ${idx + 1} 章主线目标`,
          status: idx < 4 ? 'drafted' : 'planned',
          plan_version: 1,
          locked: false,
        })),
      });
    }
    if (path.includes('/chapter-cards')) {
      return json(route, Array.from({ length: 6 }, (_, idx) => ({
        chapter: idx + 1,
        title: `第 ${idx + 1} 章标题`,
        goal: `推进第 ${idx + 1} 章主线目标`,
        status: idx < 4 ? 'drafted' : 'planned',
        plan_version: 1,
      })));
    }
    if (path === '/v1/demo/chapters/4/draft') {
      return json(route, {
        chapter: 4,
        revision_id: 'rev-4',
        revision_round: 1,
        draft_text: candidateText,
        word_count: candidateText.length,
        status: 'drafted',
      });
    }
    if (path === '/v1/demo/chapters/4/contract') {
      return json(route, {
        chapter: 4,
        title: '潮汐钟',
        goal: '读懂来自未来的信',
        must_include: ['站台广播', '未来来信'],
        must_not_include: ['提前揭晓幕后黑手'],
        success_criteria: ['主角确认出发动机'],
        beats: [
          { index: 1, summary: '抵达雨夜站台', hard: false },
          { index: 2, summary: '发现未来来信', hard: true },
        ],
      });
    }
    if (path === '/v1/demo/chapters/4/alignment') {
      return json(route, alignmentReport);
    }
    if (path === '/v1/demo/chapters/4/plan-versions') {
      return json(route, [
        { version: 2, status: 'active', reason: '修订第四章节奏', created_at: '2026-08-30T08:00:00Z' },
        { version: 1, status: 'superseded', reason: '初始大纲', created_at: '2026-08-29T08:00:00Z' },
      ]);
    }
    if (path === '/v1/demo/pipeline/runs') {
      return json(route, [{
        run_id: 'run-4',
        chapter: 4,
        status: 'completed',
        started_at: '2026-08-30T08:10:00Z',
        finished_at: '2026-08-30T08:11:00Z',
      }]);
    }
    if (path === '/v1/demo/pipeline/runs/run-4') {
      return json(route, {
        run_id: 'run-4',
        chapter: 4,
        status: 'completed',
        started_at: '2026-08-30T08:10:00Z',
        finished_at: '2026-08-30T08:11:00Z',
        word_count: candidateText.length,
        quality_score: 8.8,
        draft_text: candidateText,
        winner_index: 0,
        selected_by: 'auto',
        candidates: [0, 1, 2].map((index) => ({
          index,
          draft_text: `候选 ${index + 1}：${candidateText}`,
          length: candidateText.length,
          score: 8.8 - index * 0.2,
          hard_blocks: 0,
          is_winner: index === 0,
          proposal_count: 1,
          plan_blocks: 0,
          contract_score: 0.9,
          arc_progress_score: 0.85,
          quality_score: 8.8 - index * 0.2,
        })),
      });
    }
    if (path === '/v1/demo/world-bible') {
      return json(route, { content: '# 世界设定\n\n雨夜之城由潮汐钟维持秩序。\n'.repeat(15) });
    }
    if (path === '/v1/demo/state-snapshot') {
      return json(route, {
        chapter: 4,
        characters: { 林默: { location: '站台', status: '清醒' } },
        factions: {},
        timeline: [],
      });
    }
    if (path === '/v1/demo/proposals') {
      return json(route, [
        {
          proposal_id: 'prop-1',
          chapter: 4,
          entity_type: 'character',
          entity_name: '林默',
          operation: 'update',
          reason: '第四章新增状态变更',
          payload: { location: '潮汐钟楼' },
          status: 'pending',
        },
        {
          proposal_id: 'prop-2',
          chapter: 4,
          entity_type: 'fact',
          entity_name: '潮汐钟',
          operation: 'create',
          reason: '新增世界规则',
          payload: { rule: '每逢暴雨停摆三分钟' },
          status: 'pending',
        },
      ]);
    }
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
    if (path === '/v1/catalogs/genres') {
      return json(route, { items: [{ id: 'xuanhuan', label: '玄幻' }] });
    }
    return json(route, []);
  });
}

test.use({ reducedMotion: 'reduce' });

test.beforeEach(async ({ page }) => {
  await mockWorkspaceApis(page);
});

for (const viewport of [
  { width: 1180, height: 800 },
  { width: 860, height: 800 },
  { width: 560, height: 800 },
  { width: 375, height: 812 },
  { width: 320, height: 640 },
]) {
  test(`docks full-width bottom nav with equal targets and legible labels at ${viewport.width}x${viewport.height}`, async ({ page }) => {
    await page.setViewportSize(viewport);
    await page.goto('/studio/demo/write/4');

    const nav = page.locator('.workspace-primary-nav');
    await expect(nav).toBeVisible();

    const navBox = await nav.boundingBox();
    expect(navBox).not.toBeNull();
    expect(navBox!.x).toBeLessThanOrEqual(1);
    expect(navBox!.width).toBeGreaterThanOrEqual(viewport.width - 1);
    expect(navBox!.y + navBox!.height).toBeCloseTo(viewport.height, 0);

    const overflow = await page.evaluate(() => (
      document.documentElement.scrollWidth - document.documentElement.clientWidth
    ));
    expect(overflow).toBeLessThanOrEqual(0);

    const expectedLabels = ['写作', '规划', '世界', '审核', '设置'];
    const links = nav.locator('.workspace-nav-link');
    await expect(links).toHaveCount(5);

    const widths: number[] = [];
    for (let i = 0; i < expectedLabels.length; i += 1) {
      const link = links.nth(i);
      const box = await link.boundingBox();
      expect(box).not.toBeNull();
      expect(box!.width).toBeGreaterThanOrEqual(44);
      expect(box!.height).toBeGreaterThanOrEqual(44);
      widths.push(box!.width);

      const label = link.locator('.workspace-nav-label');
      await expect(label).toBeVisible();
      await expect(label).toHaveText(expectedLabels[i]);

      const fontSize = await label.evaluate((el) => Number.parseFloat(getComputedStyle(el).fontSize));
      expect(fontSize).toBeGreaterThanOrEqual(12.8);

      const shortDisplay = await link.locator('.workspace-nav-short').evaluate((el) => getComputedStyle(el).display);
      if (viewport.width <= 560) {
        expect(shortDisplay).toBe('none');
      } else {
        expect(shortDisplay).not.toBe('none');
      }
    }

    const minWidth = Math.min(...widths);
    const maxWidth = Math.max(...widths);
    expect(maxWidth - minWidth).toBeLessThanOrEqual(2);
  });
}

for (const viewport of [
  { width: 1024, height: 768 },
  { width: 768, height: 900 },
  { width: 375, height: 812 },
]) {
  test(`bottom writing and inspector controls clear docked nav at ${viewport.width}x${viewport.height}`, async ({ page }) => {
    await page.setViewportSize(viewport);
    await page.goto('/studio/demo/write/4');

    const nav = page.locator('.workspace-primary-nav');
    await expect(nav).toBeVisible();
    // Wait for entrance animations (e.g. .writing-workspace desk-open) to settle before measuring layout
    await page.evaluate(async () => {
      await Promise.all(document.getAnimations().map((anim) => anim.finished));
    });
    const navBox = (await nav.boundingBox())!;

    if (viewport.width > 860) {
      const workspaceBox = (await page.locator('.workspace-shell > .writing-workspace').boundingBox())!;
      expect(workspaceBox.y + workspaceBox.height).toBeLessThanOrEqual(navBox.y + 1);
    }

    // Scroll manuscript center (and page on <= 860px) to the bottom and check last .proof-adopt
    const lastProofAdopt = page.locator('.proof-adopt').last();
    await expect(lastProofAdopt).toBeVisible();
    await page.evaluate(() => {
      const center = document.querySelector('.writing-center');
      if (center) center.scrollTop = center.scrollHeight;
    });
    if (viewport.width <= 860) {
      await lastProofAdopt.evaluate((el) => {
        el.scrollIntoView({ block: 'center', behavior: 'instant' });
      });
    }
    const adoptBox = (await lastProofAdopt.boundingBox())!;
    expect(adoptBox.y + adoptBox.height).toBeLessThanOrEqual(navBox.y);

    // Switch to alignment tab and scroll inspector to bottom, verifying .alignment-actions clears nav
    await page.locator('.inspector-tabs button').nth(1).click();
    const alignmentActions = page.locator('.alignment-actions');
    await expect(alignmentActions).toBeVisible();
    await page.evaluate(() => {
      const inspector = document.querySelector('.inspector-scroll');
      if (inspector) inspector.scrollTop = inspector.scrollHeight;
      window.scrollTo({ top: document.documentElement.scrollHeight, behavior: 'instant' });
    });
    const actionsBox = (await alignmentActions.boundingBox())!;
    expect(actionsBox.y + actionsBox.height).toBeLessThanOrEqual(navBox.y);
  });
}

for (const routePath of ['/studio/demo/plan', '/studio/demo/world', '/studio/demo/review', '/studio/demo/settings']) {
  for (const viewport of [
    { width: 1024, height: 768 },
    { width: 375, height: 812 },
  ]) {
    test(`${routePath} clears docked nav at ${viewport.width}x${viewport.height} with no horizontal overflow`, async ({ page }) => {
      await page.setViewportSize(viewport);
      await page.goto(routePath);

      const nav = page.locator('.workspace-primary-nav');
      await expect(nav).toBeVisible();
      const navBox = (await nav.boundingBox())!;

      const overflow = await page.evaluate(() => (
        document.documentElement.scrollWidth - document.documentElement.clientWidth
      ));
      expect(overflow).toBeLessThanOrEqual(0);

      await page.evaluate(() => {
        window.scrollTo({ top: document.documentElement.scrollHeight, behavior: 'instant' });
      });

      const lastChildBottom = await page.evaluate(() => {
        const pageEl = document.querySelector('.routed-workspace-page');
        if (!pageEl) return 0;
        const children = Array.from(pageEl.children).filter((el) => {
          const rect = el.getBoundingClientRect();
          return rect.height > 0 && rect.width > 0;
        });
        const last = children[children.length - 1];
        return last ? last.getBoundingClientRect().bottom : 0;
      });
      expect(lastChildBottom).toBeLessThanOrEqual(navBox.y);
    });
  }
}

test('replan modal backdrop covers docked bottom nav on narrow screens without bleed-through', async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 812 });
  await page.goto('/studio/demo/write/4');

  await page.locator('.inspector-tabs button').nth(1).click();
  await page.locator('.alignment-actions button.primary').click();

  const backdrop = page.locator('.replan-backdrop');
  await expect(backdrop).toBeVisible();

  const stacking = await page.evaluate(() => {
    const navEl = document.querySelector('.workspace-primary-nav');
    const backdropEl = document.querySelector('.replan-backdrop');
    if (!navEl || !backdropEl) return null;
    const navRect = navEl.getBoundingClientRect();
    const topElAtNav = document.elementFromPoint(
      Math.round(navRect.left + navRect.width / 2),
      Math.round(navRect.top + navRect.height / 2),
    );
    return {
      navZ: Number.parseInt(getComputedStyle(navEl).zIndex, 10),
      backdropZ: Number.parseInt(getComputedStyle(backdropEl).zIndex, 10),
      coveredByBackdrop: Boolean(topElAtNav && backdropEl.contains(topElAtNav)),
    };
  });

  expect(stacking).not.toBeNull();
  expect(stacking!.navZ).toBe(75);
  expect(stacking!.backdropZ).toBeGreaterThan(stacking!.navZ);
  expect(stacking!.coveredByBackdrop).toBe(true);
});

test('desktop viewport preserves inline header nav and zero bottom nav clearance', async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  await page.goto('/studio/demo/write/4');

  const nav = page.locator('.workspace-primary-nav');
  await expect(nav).toBeVisible();

  const desktopMetrics = await page.evaluate(() => {
    const navEl = document.querySelector('.workspace-primary-nav');
    const topbarEl = document.querySelector('.workspace-topbar');
    const bottomVar = getComputedStyle(document.documentElement).getPropertyValue('--desk-bottom-nav').trim();
    if (!navEl || !topbarEl) return null;
    const navRect = navEl.getBoundingClientRect();
    const topbarRect = topbarEl.getBoundingClientRect();
    return {
      position: getComputedStyle(navEl).position,
      insideTopbar: navRect.top >= topbarRect.top && navRect.bottom <= topbarRect.bottom + 1,
      bottomVar,
    };
  });

  expect(desktopMetrics).not.toBeNull();
  expect(desktopMetrics!.position).toBe('static');
  expect(desktopMetrics!.insideTopbar).toBe(true);
  expect(desktopMetrics!.bottomVar).toBe('0px');
});
