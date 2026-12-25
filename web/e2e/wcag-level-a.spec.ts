import { expect, test } from '@playwright/test';
import type { Page, Route } from '@playwright/test';

async function json(route: Route, body: unknown, status = 200): Promise<void> {
  await route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });
}

const project = {
  project_id: 'wcag-book',
  name: '星海长歌',
  genre: '科幻',
  db_path: '/tmp/wcag-book.db',
  created_at: '2026-08-30T08:00:00Z',
  chapter_count: 4,
  canon_fact_count: 6,
  archived: false,
  content_language: 'zh-CN',
};

async function mockAllApis(page: Page): Promise<void> {
  await page.route('**/health', (route) => json(route, { status: 'ok', version: '0.3.0' }));
  await page.route('**/v1/**', async (route) => {
    const url = new URL(route.request().url());
    const path = url.pathname;

    if (path === '/v1/projects') return json(route, [project]);
    if (path === '/v1/projects/wcag-book') return json(route, project);
    if (path === '/v1/wcag-book/agent/sessions') return json(route, []);
    if (path === '/v1/wcag-book/volumes') return json(route, []);
    if (path === '/v1/wcag-book/story-map') {
      return json(route, {
        plan: null,
        arcs: [],
        volumes: [],
        chapters: [
          { chapter: 4, title: '轨道黎明', goal: '启动星门', status: 'drafted', plan_version: 1, locked: false },
        ],
      });
    }
    if (path === '/v1/wcag-book/chapter-cards') {
      return json(route, [
        { chapter: 4, title: '轨道黎明', goal: '启动星门', status: 'drafted', plan_version: 1 },
      ]);
    }
    if (path === '/v1/wcag-book/chapters/4/draft') {
      return json(route, {
        chapter: 4,
        draft_text: '星门在黎明前缓缓点亮。',
        word_count: 11,
        revision_id: 'rev-1',
        revision_round: 1,
      });
    }
    if (path === '/v1/wcag-book/chapters/4/contract') return json(route, { detail: 'not found' }, 404);
    if (path === '/v1/wcag-book/chapters/4/alignment') return json(route, { detail: 'not found' }, 404);
    if (path === '/v1/wcag-book/chapters/4/plan-versions') return json(route, []);
    if (path === '/v1/wcag-book/pipeline/runs') return json(route, []);
    if (path === '/v1/wcag-book/plan-windows') return json(route, []);
    if (path === '/v1/wcag-book/bible') return json(route, { content: '# 已确认设定总览\n', fact_count: 0 });
    if (path === '/v1/wcag-book/state') {
      return json(route, {
        as_of_chapter: 4,
        power_ranks: {},
        knowledge_edges: [],
        timeline_events: [],
        item_ownership: {},
        gimmick_rules: [],
        numeric_facts: {},
      });
    }
    if (path === '/v1/wcag-book/reviews' || path === '/v1/wcag-book/staging') return json(route, []);
    if (path === '/v1/wcag-book/writing-profile') {
      return json(route, {
        content_language: 'zh-CN',
        target_market: 'cn_web',
        publication_format: 'web_serial',
        primary_genre: 'kehuan',
        story_tags: [],
        audience_rating: 'general',
        content_warnings: [],
        writing_profile_id: 'cn_web_serial_default',
        writing_profile_version: 1,
        writing_profile_overrides: {},
        writing_profile_effective_from_chapter: 1,
        history: [],
      });
    }
    if (path === '/v1/catalogs/writing-profiles') {
      return json(route, [
        {
          id: 'cn_web_serial_default',
          version: '1.0',
          name: '中文网文标准',
          description: '强钩子、快节奏中文连载风格',
          preview: '以强节奏推进剧情。',
          language: 'zh-CN',
          market: 'cn_web',
          format: 'web_serial',
          prompt_rules: { pov: 'third_person_limited', tense: 'past', pace: 'fast' },
          quality_rules: { chapter_word_range: [2500, 3500] },
        },
      ]);
    }
    if (path === '/v1/catalogs/genres') {
      return json(route, [{ id: 'kehuan', label: '科幻' }]);
    }
    if (path === '/v1/wcag-book/memory/health') {
      const layer = { rows: 4, chapters: 4, completed_chapters: 4, coverage_pct: 100, details: {} };
      return json(route, {
        latest_chapter: 4,
        settings: {},
        layers: { l0: layer, l1: layer, l2: layer, summaries: layer },
        warnings: [],
      });
    }
    if (path === '/v1/wcag-book/memory/settings') {
      return json(route, {
        enable_l2: true,
        enable_vector: true,
        enable_l3: true,
        enable_summaries: true,
        l2_every_n_chapters: 2,
        l2_max_scenes_per_chapter: 8,
        vector_top_k: 6,
        summary_window_chapters: 5,
        embedding_provider: 'local-provider',
        embedding_model: 'local-model-v1',
        env_overrides: [],
      });
    }
    return json(route, {});
  });
}

const ROUTES = [
  { path: '/', expectedTitle: 'zi · 让冷引擎，写出滚烫的故事' },
  { path: '/studio', expectedTitle: '创作书架 · zi' },
  { path: '/studio/wcag-book/plan', expectedTitle: '规划室 · 星海长歌 · zi' },
  { path: '/studio/wcag-book/write/4', expectedTitle: '写作台 · 第 4 章 · 星海长歌 · zi' },
  { path: '/studio/wcag-book/world', expectedTitle: '世界档案室 · 星海长歌 · zi' },
  { path: '/studio/wcag-book/review', expectedTitle: '审核印刷台 · 星海长歌 · zi' },
  { path: '/studio/wcag-book/settings', expectedTitle: '项目设置 · 星海长歌 · zi' },
] as const;

test('first Tab reveals SkipLink, Enter focuses #main-content, and document.title updates on all 7 routes', async ({ page }) => {
  await mockAllApis(page);
  const seenTitles = new Set<string>();

  for (const route of ROUTES) {
    await page.goto(route.path);
    await expect(page.locator('main#main-content')).toBeVisible();
    await expect(page).toHaveTitle(route.expectedTitle);
    seenTitles.add(await page.title());

    await page.keyboard.press('Tab');
    const skipLink = page.locator('a.skip-link');
    await expect(skipLink).toBeFocused();
    await expect(skipLink).toHaveText('跳到正文');

    await page.keyboard.press('Enter');
    await expect(page.locator('main#main-content')).toBeFocused();
  }

  expect(seenTitles.size).toBe(ROUTES.length);
});

test('landing page motion toggle pauses animations, syncs both buttons, and persists across reloads', async ({ page }) => {
  await mockAllApis(page);
  await page.emulateMedia({ reducedMotion: 'no-preference' });
  await page.goto('/');

  const navToggle = page.locator('.nav .motion-toggle');
  const marqueeToggle = page.locator('.marquee .marquee-toggle');

  await expect(navToggle).toHaveAttribute('aria-pressed', 'false');
  await expect(marqueeToggle).toHaveAttribute('aria-pressed', 'false');
  await expect(navToggle).toContainText('暂停动画');

  await navToggle.click();

  await expect(navToggle).toHaveAttribute('aria-pressed', 'true');
  await expect(marqueeToggle).toHaveAttribute('aria-pressed', 'true');
  await expect(navToggle).toContainText('恢复动画');
  await expect(page.locator('html')).toHaveAttribute('data-motion', 'paused');

  const states = await page.evaluate(() => {
    const selectors = ['.marquee-track', '.hero-tag .dot', '.float-card', '.deco'];
    return selectors.map((sel) => {
      const el = document.querySelector(sel);
      return el ? getComputedStyle(el).animationPlayState : 'missing';
    });
  });
  expect(states).toEqual(['paused', 'paused', 'paused', 'paused']);

  await page.reload();
  await expect(page.locator('html')).toHaveAttribute('data-motion', 'paused');
  await expect(navToggle).toHaveAttribute('aria-pressed', 'true');
  await expect(marqueeToggle).toHaveAttribute('aria-pressed', 'true');

  // Toggle back via marquee button
  await marqueeToggle.click();
  await expect(navToggle).toHaveAttribute('aria-pressed', 'false');
  await expect(marqueeToggle).toHaveAttribute('aria-pressed', 'false');
});

test('respects prefers-reduced-motion: reduce by default when no user override exists', async ({ page }) => {
  await mockAllApis(page);
  await page.emulateMedia({ reducedMotion: 'reduce' });
  await page.goto('/');

  await expect(page.locator('html')).toHaveAttribute('data-motion', 'paused');
  await expect(page.locator('.nav .motion-toggle')).toHaveAttribute('aria-pressed', 'true');
  await expect(page.locator('.marquee .marquee-toggle')).toHaveAttribute('aria-pressed', 'true');
});

test('landing page SVGs are hidden from assistive tech, headings do not skip levels, and CTA triggers are buttons', async ({ page }) => {
  await mockAllApis(page);
  await page.goto('/');

  // 14 inline SVGs all carry aria-hidden="true" and focusable="false"
  const svgAudit = await page.evaluate(() => {
    const svgs = Array.from(document.querySelectorAll('svg'));
    return {
      total: svgs.length,
      unhidden: svgs.filter((el) => el.getAttribute('aria-hidden') !== 'true').length,
      focusableNotFalse: svgs.filter((el) => el.getAttribute('focusable') !== 'false').length,
    };
  });
  expect(svgAudit.total).toBe(14);
  expect(svgAudit.unhidden).toBe(0);
  expect(svgAudit.focusableNotFalse).toBe(0);

  // Heading outline has no skipped levels from h1 through h3
  const headingLevels = await page.evaluate(() =>
    Array.from(document.querySelectorAll('h1, h2, h3, h4, h5, h6')).map((el) =>
      Number.parseInt(el.tagName.slice(1), 10),
    ),
  );
  expect(headingLevels.length).toBeGreaterThan(0);
  expect(headingLevels[0]).toBe(1);
  for (let i = 1; i < headingLevels.length; i += 1) {
    expect(
      headingLevels[i] - headingLevels[i - 1],
      `Heading jumped from h${headingLevels[i - 1]} to h${headingLevels[i]} at index ${i}`,
    ).toBeLessThanOrEqual(1);
  }
  expect(Math.max(...headingLevels)).toBeLessThanOrEqual(3);

  // Nav and Hero modal triggers are native <button type="button"> and activate on Enter and Space
  const navCta = page.getByRole('button', { name: '开始创作 →' });
  await expect(navCta).toHaveAttribute('type', 'button');
  await navCta.focus();
  await page.keyboard.press('Enter');
  await expect(page.getByRole('dialog')).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(page.getByRole('dialog')).toBeHidden();

  const heroCta = page.getByRole('button', { name: '⚡ 立即开写' });
  await expect(heroCta).toHaveAttribute('type', 'button');
  await heroCta.focus();
  await page.keyboard.press('Space');
  await expect(page.getByRole('dialog')).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(page.getByRole('dialog')).toBeHidden();
});
