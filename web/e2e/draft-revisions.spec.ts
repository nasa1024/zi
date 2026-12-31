import { expect, test } from '@playwright/test';
import type { Page, Route } from '@playwright/test';

const project = {
  project_id: 'rev-book',
  name: '修订历史测试书',
  genre: '悬疑',
  db_path: '/tmp/rev-book.db',
  created_at: '2026-08-30T08:00:00Z',
  chapter_count: 2,
  canon_fact_count: 5,
  archived: false,
  content_language: 'zh-CN',
};

interface StoredRevision {
  revision_id: string;
  revision_round: number;
  draft_text: string;
  word_count: number;
  status: string;
  sha256: string;
  created_at: string;
}

async function json(route: Route, body: unknown, status = 200): Promise<void> {
  await route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });
}

async function mockDraftRevisionsApi(page: Page) {
  const revisions: StoredRevision[] = [
    {
      revision_id: 'draft-r0',
      revision_round: 0,
      draft_text: '第一段：潮汐钟停止在午夜。\n第二段：林默在旧站台拆开了第一封信。\n第三段：远处传来汽笛声。',
      word_count: 42,
      status: 'draft',
      sha256: 'sha-r0',
      created_at: '2026-08-30T08:10:00Z',
    },
    {
      revision_id: 'draft-r1',
      revision_round: 1,
      draft_text: '第一段：潮汐钟停止在午夜。\n第二段：AI 改写了这一段，加入了过多解释。\n第三段：远处传来汽笛声。',
      word_count: 45,
      status: 'draft',
      sha256: 'sha-r1',
      created_at: '2026-08-30T08:15:00Z',
    },
  ];

  const restoreCalls: Array<{ target: string; base: string | null }> = [];

  await page.route('**/health', (route) => json(route, { status: 'ok', version: 'test' }));
  await page.route('**/v1/**', async (route) => {
    const url = new URL(route.request().url());
    const path = url.pathname;
    const method = route.request().method();

    if (path === '/v1/projects/rev-book') return json(route, project);
    if (path === '/v1/rev-book/story-map') {
      return json(route, {
        plan: null,
        arcs: [],
        volumes: [],
        chapters: [
          { chapter: 1, title: '潮汐钟', goal: '揭开第一封信', status: 'drafted', plan_version: 1, locked: false },
        ],
      });
    }
    if (path === '/v1/rev-book/chapters/1/contract') {
      return json(route, {
        chapter: 1,
        title: '潮汐钟',
        goal: '揭开第一封信',
        plan_version: 1,
        locked: false,
        arc_targets: [],
        volume_kr_targets: [],
        milestone_targets: [],
        must_advance: ['拆开第一封来信'],
        must_resolve: [],
        must_include_entities: ['林默'],
        must_not_reveal: [],
        must_not_resolve: [],
        forbidden_state_changes: [],
        target_state: {},
        success_criteria: [],
        beats: [],
      });
    }
    if (path === '/v1/rev-book/chapters/1/alignment') return json(route, null, 404);
    if (path === '/v1/rev-book/chapters/1/plan-versions') return json(route, []);
    if (path === '/v1/rev-book/pipeline/runs') return json(route, []);

    const head = revisions[revisions.length - 1];

    if (path === '/v1/rev-book/chapters/1/draft' && method === 'GET') {
      return json(route, {
        chapter: 1,
        revision_id: head.revision_id,
        revision_round: head.revision_round,
        draft_text: head.draft_text,
        word_count: head.word_count,
        status: head.status,
        sha256: head.sha256,
        created_at: head.created_at,
      });
    }

    if (path === '/v1/rev-book/chapters/1/draft' && method === 'PATCH') {
      const body = route.request().postDataJSON() as { draft_text: string; base_revision_id: string | null };
      if (body.base_revision_id !== head.revision_id) {
        return json(route, { message: 'conflict' }, 409);
      }
      const nextRound = head.revision_round + 1;
      const created: StoredRevision = {
        revision_id: `draft-r${nextRound}`,
        revision_round: nextRound,
        draft_text: body.draft_text,
        word_count: body.draft_text.replace(/\s/g, '').length,
        status: 'draft',
        sha256: `sha-r${nextRound}`,
        created_at: `2026-08-30T08:${20 + nextRound}:00Z`,
      };
      revisions.push(created);
      return json(route, {
        chapter: 1,
        revision_id: created.revision_id,
        revision_round: created.revision_round,
        draft_text: created.draft_text,
        word_count: created.word_count,
        status: created.status,
        sha256: created.sha256,
        created_at: created.created_at,
        alignment_status: 'stale',
      });
    }

    if (path === '/v1/rev-book/chapters/1/draft/revisions' && method === 'GET') {
      const ordered = revisions.slice().reverse();
      return json(route, {
        chapter: 1,
        total: ordered.length,
        limit: 20,
        offset: 0,
        revisions: ordered.map((item) => ({
          revision_id: item.revision_id,
          revision_round: item.revision_round,
          word_count: item.word_count,
          status: item.status,
          sha256: item.sha256,
          created_at: item.created_at,
          is_current: item.revision_id === head.revision_id,
        })),
      });
    }

    const detailMatch = path.match(/^\/v1\/rev-book\/chapters\/1\/draft\/revisions\/([^/]+)$/);
    if (detailMatch && method === 'GET') {
      const found = revisions.find((item) => item.revision_id === detailMatch[1]);
      if (!found) return json(route, { message: 'not found' }, 404);
      return json(route, {
        chapter: 1,
        ...found,
        is_current: found.revision_id === head.revision_id,
      });
    }

    const restoreMatch = path.match(/^\/v1\/rev-book\/chapters\/1\/draft\/revisions\/([^/]+)\/restore$/);
    if (restoreMatch && method === 'POST') {
      const found = revisions.find((item) => item.revision_id === restoreMatch[1]);
      if (!found) return json(route, { message: 'not found' }, 404);
      const body = route.request().postDataJSON() as { base_revision_id: string | null };
      restoreCalls.push({ target: found.revision_id, base: body.base_revision_id });
      if (body.base_revision_id !== head.revision_id) {
        return json(route, { message: 'conflict' }, 409);
      }
      const nextRound = head.revision_round + 1;
      const created: StoredRevision = {
        revision_id: `draft-r${nextRound}`,
        revision_round: nextRound,
        draft_text: found.draft_text,
        word_count: found.word_count,
        status: 'draft',
        sha256: found.sha256,
        created_at: `2026-08-30T08:${20 + nextRound}:00Z`,
      };
      revisions.push(created);
      return json(route, {
        chapter: 1,
        revision_id: created.revision_id,
        revision_round: created.revision_round,
        draft_text: created.draft_text,
        word_count: created.word_count,
        status: created.status,
        sha256: created.sha256,
        created_at: created.created_at,
        alignment_status: 'stale',
        restored_from_revision_id: found.revision_id,
      });
    }

    return json(route, { message: `unhandled ${method} ${path}` }, 404);
  });

  return { revisions, restoreCalls };
}

test('browse draft revisions, preview diff, restore non-destructively, and guard unsaved edits', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  const { restoreCalls } = await mockDraftRevisionsApi(page);

  await page.goto('/studio/rev-book/write/1');

  const timeline = page.locator('.draft-version-panel');
  await expect(timeline).toBeVisible();
  await expect(timeline.getByText('草稿历史')).toBeVisible();
  await expect(timeline.getByText('第 1 次修订')).toBeVisible();
  await expect(timeline.getByText('当前版本')).toBeVisible();
  await expect(timeline.getByText('第 0 次修订')).toBeVisible();

  // Open diff preview for revision 0.
  await timeline.getByRole('button', { name: '对比与恢复' }).click();

  const dialog = page.getByRole('dialog');
  await expect(dialog).toBeVisible();
  await expect(dialog.getByText('第 1 章 · 第 0 次修订')).toBeVisible();
  await expect(dialog.locator('.draft-diff-line.removed')).toContainText('AI 改写了这一段');
  await expect(dialog.locator('.draft-diff-line.added')).toContainText('林默在旧站台拆开了第一封信');

  // Confirm and restore revision 0 -> creates revision 2 without deleting revision 1.
  await dialog.getByRole('button', { name: '恢复为第 0 次修订' }).click();
  await expect(dialog.getByText('确认恢复为第 0 次修订？')).toBeVisible();
  await dialog.getByRole('button', { name: '确认恢复' }).click();

  await expect(dialog).toBeHidden();
  await expect(page.locator('textarea')).toHaveValue(/林默在旧站台拆开了第一封信/);
  await expect(timeline.getByText('第 2 次修订')).toBeVisible();
  expect(restoreCalls).toEqual([{ target: 'draft-r0', base: 'draft-r1' }]);

  // Now make an unsaved local edit and verify the dirty-edit guard prompts the author.
  const editor = page.locator('textarea');
  await editor.fill('本地未保存的新段落：钟摆再次逆转。');

  // Open revision 1 to restore while dirty.
  const r1Item = timeline.locator('li', { hasText: '第 1 次修订' });
  await r1Item.getByRole('button', { name: '对比与恢复' }).click();
  await expect(dialog).toBeVisible();
  await dialog.getByRole('button', { name: '恢复为第 1 次修订' }).click();

  await expect(dialog.getByText('编辑器中有未保存的本地修改')).toBeVisible();
  await expect(dialog.getByRole('button', { name: '先保存当前修改，再恢复此版本' })).toBeVisible();
  await expect(dialog.getByRole('button', { name: '放弃未保存修改并恢复' })).toBeVisible();

  // Choose "save local first, then restore": saves local as r3, then restores r1 as r4.
  await dialog.getByRole('button', { name: '先保存当前修改，再恢复此版本' }).click();
  await expect(dialog).toBeHidden();
  await expect(editor).toHaveValue(/AI 改写了这一段/);
  await expect(timeline.getByText('第 4 次修订')).toBeVisible();
  await expect(timeline.getByText('第 3 次修订')).toBeVisible();
});
