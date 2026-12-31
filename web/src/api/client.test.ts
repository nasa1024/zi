import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  api,
  decodeReferenceText,
  normalizeAlignmentReport,
  normalizeChapterContract,
  normalizeProjectWritingProfile,
  normalizePlanningWindow,
  normalizeReferenceBlueprint,
  normalizeWritingProfileCatalog,
  referenceEncodingIssue,
  referenceTextLength,
} from './client';

describe('API response normalizers', () => {
  it('normalizes the versioned writing-profile catalog envelope', () => {
    const profiles = normalizeWritingProfileCatalog({
      catalog_version: '2026-07-21',
      items: [{
        id: 'en_progression_serial_v1',
        version: '1.0.0',
        display_name: 'Progression Fantasy Serial',
        description: 'Visible progress with forward-driving chapter endings.',
        language: 'en-US',
        market: 'global_english',
        publication_format: 'web_serial',
        compatible_genres: ['fantasy'],
        default_story_tags: ['progression_fantasy'],
        defaults: {
          pov: 'third_person_limited',
          tense: 'past',
          pace: 'fast',
          chapter_word_range: [1500, 2500],
        },
      }],
    });

    expect(profiles[0]).toMatchObject({
      id: 'en_progression_serial_v1',
      name: 'Progression Fantasy Serial',
      format: 'web_serial',
      default_story_tags: ['progression_fantasy'],
      prompt_rules: { pov: 'third_person_limited', tense: 'past', pace: 'fast' },
      quality_rules: { chapter_word_range: [1500, 2500] },
    });
  });

  it('unwraps current writing profile and preserves its version history', () => {
    const profile = normalizeProjectWritingProfile({
      current: {
        content_language: 'en-US',
        target_market: 'global_english',
        publication_format: 'web_serial',
        primary_genre: 'fantasy',
        story_tags: ['progression_fantasy'],
        audience_rating: 'general',
        content_warnings: [],
        writing_profile_id: 'en_progression_serial_v1',
        writing_profile_version: 2,
        writing_profile_catalog_version: '1.1.0',
        writing_profile_overrides: { pace: 'balanced' },
        effective_from_chapter: 8,
        display_name: 'Progression Fantasy Serial',
        description: 'Visible progress and forward-driving endings.',
        prompt_rules: { pace: 'balanced' },
        quality_rules: { chapter_word_range: [1500, 2500] },
      },
      history: [{
        content_language: 'en-US',
        target_market: 'global_english',
        publication_format: 'web_serial',
        revision: 1,
        profile_id: 'en_progression_serial_v1',
        overrides: {},
        effective_from_chapter: 1,
      }],
    });

    expect(profile).toMatchObject({
      writing_profile_id: 'en_progression_serial_v1',
      writing_profile_version: 2,
      writing_profile_effective_from_chapter: 8,
      profile: { name: 'Progression Fantasy Serial' },
    });
    expect(profile.history).toHaveLength(1);
    expect(profile.history[0].writing_profile_effective_from_chapter).toBe(1);
  });

  it('uses durable decision options when normalizing a planning window', () => {
    const normalized = normalizePlanningWindow({
      start_chapter: 4,
      horizon: 2,
      candidates: [
        {
          title: 'id-less generator draft',
          payload: { chapters: [{ chapter: 4, goal: '不应被采用' }] },
        },
      ],
      decision: {
        decision_id: 'dec-route',
        recommended_option_id: 'opt-b',
        options: [
          {
            id: 'opt-a',
            title: '稳健推进',
            summary: '先兑现本卷目标。',
            score: 0.82,
            payload: {
              chapters: [
                { chapter: 4, title: '入城', goal: '找到线人', beats: [] },
                { chapter: 5, title: '暗号', goal: '确认内应', beats: [] },
              ],
            },
          },
          {
            id: 'opt-b',
            title: '冒险推进',
            summary: '提前触发冲突。',
            payload: {
              chapters: [
                { chapter: 4, title: '伏击', goal: '逃出包围', beats: [] },
                { chapter: 5, title: '反追踪', goal: '找出叛徒', beats: [] },
              ],
            },
          },
        ],
      },
    });

    expect(normalized).toMatchObject({
      decision_id: 'dec-route',
      recommended_option_id: 'opt-b',
      start_chapter: 4,
      horizon: 2,
    });
    expect(normalized.candidates.map((candidate) => candidate.id)).toEqual(['opt-a', 'opt-b']);
    expect(normalized.candidates[0].chapters[0]).toMatchObject({
      chapter: 4,
      title: '入城',
      status: 'candidate',
    });
  });

  it('flattens a chapter-contract envelope without losing story anchors', () => {
    const normalized = normalizeChapterContract({
      chapter: 7,
      contract: {
        chapter: 7,
        title: '雨夜回信',
        goal: '确认导师失踪与密令有关',
        locked: 1,
        must_advance: ['导师失踪线'],
        must_not_reveal: ['王都内应身份'],
        target_state: { clue_count: 2 },
        beats: [{ seq: 1, beat_type: 'setup', summary: '收到残缺密信' }],
      },
      story_plan: {
        premise: '少年追查被抹去的王朝历史。',
        ending_direction: '公开真相但拒绝登基。',
      },
      current_volume: {
        volume_no: 2,
        title: '雾都旧案',
        objective: '找到第一份王朝原档',
        key_results: ['锁定档案馆入口'],
      },
      plan_version: { version: 4 },
    });

    expect(normalized).toMatchObject({
      chapter: 7,
      premise: '少年追查被抹去的王朝历史。',
      ending_direction: '公开真相但拒绝登基。',
      plan_version: 4,
      must_advance: ['导师失踪线'],
      must_not_reveal: ['王都内应身份'],
    });
    expect(normalized.volume?.key_results?.[0]).toMatchObject({
      text: '锁定档案馆入口',
      status: 'pending',
    });
  });

  it('maps persisted alignment evidence into the inspector shape', () => {
    const normalized = normalizeAlignmentReport({
      chapter: 7,
      goal_score: 0.5,
      beat_score: 0.4,
      arc_score: 0.8,
      volume_score: 0.6,
      reveal_score: 0,
      divergence_score: 0.52,
      divergence_level: 'severe',
      decision: 'pause',
      detail: { hard_reveal: true },
      actuals: {
        id: 'actual-7',
        payload: {
          chapter: 7,
          events: [],
          state_changes: [],
          completed_beats: [],
          arc_progress: [],
          revealed_information: [],
          unresolved_promises: [],
          involved_entities: [],
          evidence_spans: [
            { start_char: 12, end_char: 16, text: '内应身份', label: 'forbidden_reveal' },
          ],
        },
      },
    });

    expect(normalized).toMatchObject({
      level: 'severe',
      recommended_plan_action: 'pause',
      hard_reveal: true,
    });
    expect(normalized.evidence_spans).toEqual([
      {
        start: 12,
        end: 16,
        quote: '内应身份',
        label: 'forbidden_reveal',
        confidence: null,
      },
    ]);
  });

  it('requests summary view by default and supports explicit full view for listAgentSessions', async () => {
    const fetchMock = vi.fn().mockImplementation(async () => ({
      ok: true,
      status: 200,
      text: async () => '[]',
    }));
    vi.stubGlobal('fetch', fetchMock);
    try {
      await api.listAgentSessions('proj-1');
      await api.listAgentSessions('proj-1', 'summary');
      await api.listAgentSessions('proj-1', 'full');

      expect(fetchMock).toHaveBeenNthCalledWith(
        1,
        '/v1/proj-1/agent/sessions?view=summary',
        expect.objectContaining({ method: 'GET' }),
      );
      expect(fetchMock).toHaveBeenNthCalledWith(
        2,
        '/v1/proj-1/agent/sessions?view=summary',
        expect.objectContaining({ method: 'GET' }),
      );
      expect(fetchMock).toHaveBeenNthCalledWith(
        3,
        '/v1/proj-1/agent/sessions?view=full',
        expect.objectContaining({ method: 'GET' }),
      );
    } finally {
      vi.unstubAllGlobals();
    }
  });
});

describe('reference blueprint client', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('treats empty, error and mock-array responses as "no blueprint yet"', () => {
    expect(normalizeReferenceBlueprint(null)).toBeNull();
    expect(normalizeReferenceBlueprint(undefined)).toBeNull();
    expect(normalizeReferenceBlueprint([])).toBeNull();
    expect(normalizeReferenceBlueprint({})).toBeNull();
    expect(normalizeReferenceBlueprint({ detail: 'unmocked request: GET /v1/x/reference/blueprint' })).toBeNull();
    expect(normalizeReferenceBlueprint('rbp_1')).toBeNull();
  });

  it('keeps an analyzing blueprint usable even when every data field is missing', () => {
    const blueprint = normalizeReferenceBlueprint({
      id: 'rbp_1',
      status: 'analyzing',
      progress: { stage: 'structure', done: 2, total: '8' },
    });
    expect(blueprint).toMatchObject({
      id: 'rbp_1',
      status: 'analyzing',
      progress: { stage: 'structure', done: 2, total: 8 },
      content_language: 'zh-CN',
      books: [],
      chapters: [],
      adaptations: [],
      style_anchors: [],
      character_slots: [],
      applied: null,
      degraded: { structure: false, style: false, archetype: false, adaptation: false },
    });
    expect(blueprint?.style_profile.techniques).toEqual([]);
    expect(blueprint?.setting_archetype.power_ladder).toEqual([]);
    expect(blueprint?.metrics.dialogue_ratio).toBeNull();
  });

  it('drops malformed nested items and unknown enum values instead of crashing the preview', () => {
    const blueprint = normalizeReferenceBlueprint({
      id: 'rbp_2',
      status: 'mystery-state',
      books: { 0: 'not a list' },
      style_profile: { techniques: ['短句推进', 3, ''], avoid: 'not a list' },
      style_anchors: [
        { key: 'a1', emotion: '紧张', content: '（已脱敏）【人物A】推门而入。', chapter_no: 3 },
        { key: 'a2', content: '   ' },
        'garbage',
      ],
      chapters: [
        { index: 1, function: '开局受辱', polarity: 'positive', turning_point: '揭示', hook_type: 'reveal', beats: ['受辱', null, '立誓'] },
        { index: 'x', function: '无章号' },
        null,
      ],
      adaptations: [
        { title: '方案一', setting: { premise: '新故事', power_ranks: ['一阶', '', 7] }, characters: [{ name: '沈砚' }], chapter_goals: [{ index: 1, goal: '立誓' }, { goal: '无章号' }] },
        'garbage',
      ],
      applied: { adaptation_index: 0, start_chapter: 3, report: { style_anchors: 2, skipped: ['未确认摘录使用权利，未写入文风锚点'] } },
      degraded: { structure: true, style: 'yes', reasons: { structure: 'no_llm_key', style: 42 } },
    });

    expect(blueprint?.status).toBe('failed');
    expect(blueprint?.books).toEqual([]);
    expect(blueprint?.style_profile.techniques).toEqual(['短句推进']);
    expect(blueprint?.style_profile.avoid).toEqual([]);
    expect(blueprint?.style_anchors.map((anchor) => anchor.key)).toEqual(['a1']);
    expect(blueprint?.chapters).toHaveLength(1);
    expect(blueprint?.chapters[0]).toMatchObject({
      index: 1,
      polarity: null,             // 只接受后端已归一的 + - ±
      turning_point: null,
      opening_hook_type: 'other',
      hook_type: 'reveal',
      beats: ['受辱', '立誓'],
    });
    expect(blueprint?.adaptations).toHaveLength(1);
    expect(blueprint?.adaptations[0].setting.power_ranks).toEqual(['一阶']);
    expect(blueprint?.adaptations[0].characters[0]).toMatchObject({ slot: 'other', name: '沈砚', identity: '' });
    expect(blueprint?.adaptations[0].chapter_goals).toEqual([{ index: 1, goal: '立誓' }]);
    expect(blueprint?.applied?.start_chapter).toBe(3);
    expect(blueprint?.applied?.report).toMatchObject({ style_anchors: 2, character_cards: 0, start_chapter: 1 });
    expect(blueprint?.degraded).toMatchObject({
      structure: true,
      style: false,
      reasons: { structure: 'no_llm_key', style: null },
    });
  });

  it('returns null for a missing blueprint endpoint but surfaces other failures', async () => {
    const fetchMock = vi.fn(async () => new Response(
      JSON.stringify({ detail: 'unmocked request' }),
      { status: 404, headers: { 'Content-Type': 'application/json' } },
    ));
    vi.stubGlobal('fetch', fetchMock);
    await expect(api.getReferenceBlueprint('demo book')).resolves.toBeNull();
    expect(fetchMock).toHaveBeenCalledWith('/v1/demo%20book/reference/blueprint', expect.anything());

    vi.stubGlobal('fetch', vi.fn(async () => new Response(
      JSON.stringify({ detail: '服务异常' }),
      { status: 500, headers: { 'Content-Type': 'application/json' } },
    )));
    await expect(api.getReferenceBlueprint('demo')).rejects.toMatchObject({ status: 500 });
  });

  it('decodes UTF-8 text and falls back to GB18030 for legacy Chinese files', () => {
    const utf8 = new TextEncoder().encode('第一章 风起');
    expect(decodeReferenceText(utf8)).toBe('第一章 风起');
    // "中文" in GBK/GB18030 bytes is not valid UTF-8.
    expect(decodeReferenceText(new Uint8Array([0xD6, 0xD0, 0xCE, 0xC4]))).toBe('中文');
  });

  it('keeps a UTF-8 file whose last character was cut in half by a byte-level split', () => {
    const original = '第一章 风起\n林默推开旧港档案室的门，雾气涌了进来。'.repeat(40);
    const bytes = new TextEncoder().encode(original);
    const decoded = decodeReferenceText(bytes.slice(0, bytes.length - 2));
    expect(decoded.startsWith(original.slice(0, -1))).toBe(true);
    expect(decoded.endsWith('�')).toBe(true);
    expect(referenceEncodingIssue(decoded)).toBeNull();
  });

  it('decodes UTF-16 files saved with a byte order mark', () => {
    const text = '第一章 风起\n雾气涌了进来。';
    const le = new Uint8Array(2 + text.length * 2);
    const be = new Uint8Array(2 + text.length * 2);
    le.set([0xFF, 0xFE]);
    be.set([0xFE, 0xFF]);
    for (let i = 0; i < text.length; i += 1) {
      const code = text.charCodeAt(i);
      le[2 + i * 2] = code & 0xFF;
      le[3 + i * 2] = code >> 8;
      be[2 + i * 2] = code >> 8;
      be[3 + i * 2] = code & 0xFF;
    }
    expect(decodeReferenceText(le)).toBe(text);
    expect(decodeReferenceText(be)).toBe(text);
  });

  it('prefers GB18030 for GBK files, including a truncated last character', () => {
    const gbk = [0xD6, 0xD0, 0xCE, 0xC4];   // "中文"
    const longGbk = new Uint8Array(Array.from({ length: 200 }, () => gbk).flat().concat([0xD6]));
    const decoded = decodeReferenceText(longGbk);
    expect(decoded.startsWith('中文'.repeat(200))).toBe(true);
    expect(referenceEncodingIssue(decoded)).toBeNull();
  });

  it('flags text that is still garbled after decoding so it cannot be submitted', () => {
    const message = '文件编码无法识别，请另存为 UTF-8 后重试。';
    // 任何编码下都不合法的字节。
    expect(referenceEncodingIssue(decodeReferenceText(new Uint8Array(4000).fill(0xFF)))).toBe(message);
    // 没有 BOM 的 UTF-16：ASCII 字符的高字节解成 NUL。
    const noBom = new Uint8Array(Array.from('chapter one\n'.repeat(200)).flatMap((ch) => [ch.charCodeAt(0), 0]));
    expect(referenceEncodingIssue(decodeReferenceText(noBom))).toBe(message);
    expect(referenceEncodingIssue('正常的中文正文。'.repeat(500))).toBeNull();
  });

  it('counts characters by code point after trimming, like the backend', () => {
    expect(referenceTextLength('  第一章  ')).toBe(3);
    expect(referenceTextLength('𠀀字')).toBe(2);
  });
});

describe('project lifecycle API methods', () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('calls GET /v1/projects with optional include_archived query parameter', async () => {
    const fetchMock = vi.fn().mockImplementation(() => Promise.resolve(
      new Response(JSON.stringify([]), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }),
    ));
    vi.stubGlobal('fetch', fetchMock);

    await api.listProjects();
    expect(fetchMock).toHaveBeenLastCalledWith(
      '/v1/projects',
      expect.objectContaining({ method: 'GET' }),
    );

    await api.listProjects({ includeArchived: true });
    expect(fetchMock).toHaveBeenLastCalledWith(
      '/v1/projects?include_archived=true',
      expect.objectContaining({ method: 'GET' }),
    );
  });

  it('calls DELETE /v1/projects/{id} and POST /v1/projects/{id}/restore', async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(new Response(null, { status: 204 }))
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ project_id: 'prj_1', archived: false }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
      );
    vi.stubGlobal('fetch', fetchMock);

    await api.archiveProject('prj_1');
    expect(fetchMock).toHaveBeenNthCalledWith(
      1,
      '/v1/projects/prj_1',
      expect.objectContaining({ method: 'DELETE' }),
    );

    const restored = await api.restoreProject('prj_1');
    expect(fetchMock).toHaveBeenNthCalledWith(
      2,
      '/v1/projects/prj_1/restore',
      expect.objectContaining({ method: 'POST' }),
    );
    expect(restored.archived).toBe(false);
  });
});

describe('governance batchApprove and revertFact API methods', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('calls POST /v1/{project_id}/reviews/batch_approve with candidate_ids, actor, and require_no_conflict', async () => {
    const fetchMock = vi.fn().mockResolvedValueOnce(
      new Response(JSON.stringify({
        approved: [{ candidate_id: 'cand-1', fact_id: 'fact-1', new_status: 'canon' }],
        skipped: [{ candidate_id: 'cand-2', reason: 'has_conflict_flags' }],
      }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }),
    );
    vi.stubGlobal('fetch', fetchMock);

    const result = await api.batchApprove('book 1', {
      candidate_ids: ['cand-1', 'cand-2'],
      actor: 'web-author',
      require_no_conflict: true,
    });

    expect(fetchMock).toHaveBeenCalledWith(
      '/v1/book%201/reviews/batch_approve',
      expect.objectContaining({
        method: 'POST',
        body: JSON.stringify({
          candidate_ids: ['cand-1', 'cand-2'],
          actor: 'web-author',
          require_no_conflict: true,
        }),
      }),
    );
    expect(result.approved).toHaveLength(1);
    expect(result.skipped).toEqual([{ candidate_id: 'cand-2', reason: 'has_conflict_flags' }]);
  });

  it('calls POST /v1/{project_id}/facts/{fact_id}/revert and surfaces 404 ApiError', async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(
        new Response(JSON.stringify({
          fact_id: 'fact-1',
          reverted_to: 'rev-1',
          promotion_log_id: 'plog-2',
        }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
      )
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ detail: 'fact fact-2 没有可回退的前一版本（只有 1 条修订）' }), {
          status: 404,
          headers: { 'Content-Type': 'application/json' },
        }),
      );
    vi.stubGlobal('fetch', fetchMock);

    const reverted = await api.revertFact('book-1', 'fact-1', {
      actor: 'web-author',
      reason: '第 12 章误判境界',
    });

    expect(fetchMock).toHaveBeenNthCalledWith(
      1,
      '/v1/book-1/facts/fact-1/revert',
      expect.objectContaining({
        method: 'POST',
        body: JSON.stringify({
          actor: 'web-author',
          reason: '第 12 章误判境界',
        }),
      }),
    );
    expect(reverted).toEqual({
      fact_id: 'fact-1',
      reverted_to: 'rev-1',
      promotion_log_id: 'plog-2',
    });

    await expect(api.revertFact('book-1', 'fact-2', {
      actor: 'web-author',
      reason: '撤销误操作',
    })).rejects.toMatchObject({ status: 404 });
  });
});
