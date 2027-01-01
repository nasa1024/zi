import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { ColdStartJobInfo } from '../../api/types';
import ExportMenu from '../ui/ExportMenu';
import {
  IMPORT_POLL_MAX_RETRIES,
  LARGE_MANUSCRIPT_CHAR_THRESHOLD,
  deriveTitleFromFilename,
  resolveLatestImportedChapter,
  startColdStartJobPolling,
  validateManuscriptText,
} from './ImportManuscriptModal';
import type { PollErrorContext } from './ImportManuscriptModal';

function makeJob(overrides: Partial<ColdStartJobInfo> = {}): ColdStartJobInfo {
  return {
    job_id: 'csj_test_1',
    project_id: 'proj_1',
    status: 'running',
    chapters_total: 3,
    chapters_done: 0,
    proposals_extracted: 0,
    dedup_dropped: 0,
    candidates_created: 0,
    auto_promoted: 0,
    staged_low: 0,
    queued_review: 0,
    error: null,
    started_at: '2026-12-21T00:00:00Z',
    finished_at: null,
    ...overrides,
  };
}

describe('ImportManuscriptModal helpers & job polling', () => {
  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it('validates non-empty manuscript text and emits large payload warning', () => {
    expect(validateManuscriptText('   \n\t  ')).toEqual({
      valid: false,
      error: '请上传 .txt / .md 文件或粘贴至少一章正文内容。',
      warning: null,
    });

    const normal = validateManuscriptText('第一章 开局\n主角踏入山门。');
    expect(normal.valid).toBe(true);
    expect(normal.error).toBeNull();
    expect(normal.warning).toBeNull();

    const oversized = validateManuscriptText('字'.repeat(LARGE_MANUSCRIPT_CHAR_THRESHOLD + 1));
    expect(oversized.valid).toBe(true);
    expect(oversized.error).toBeNull();
    expect(oversized.warning).toContain('超过');
  });

  it('derives clean project title from uploaded .md or .txt filename', () => {
    expect(deriveTitleFromFilename('山海长歌.md')).toBe('山海长歌');
    expect(deriveTitleFromFilename('my-fantasy-draft.v2.txt')).toBe('my-fantasy-draft.v2');
  });

  it('resolves the latest imported chapter from job counts and preview chapters', () => {
    expect(resolveLatestImportedChapter(null, null)).toBe(1);
    expect(resolveLatestImportedChapter(makeJob({ chapters_total: 1, chapters_done: 1 }), null)).toBe(1);
    expect(resolveLatestImportedChapter(makeJob({ chapters_total: 120, chapters_done: 120 }), null)).toBe(120);
    expect(resolveLatestImportedChapter(
      makeJob({ chapters_total: 2, chapters_done: 2 }),
      {
        chapters_total: 2,
        chapters: [
          { chapter_no: 1, title: '第一章', chars: 100 },
          { chapter_no: 12, title: '第十二章', chars: 120 },
        ],
      },
    )).toBe(12);
  });

  it('polls a running cold-start job until status becomes completed', async () => {
    vi.useFakeTimers();
    const fetchJob = vi.fn()
      .mockResolvedValueOnce(makeJob({ status: 'running', chapters_done: 1, proposals_extracted: 2 }))
      .mockResolvedValueOnce(makeJob({ status: 'running', chapters_done: 2, proposals_extracted: 5 }))
      .mockResolvedValueOnce(makeJob({
        status: 'completed',
        chapters_done: 3,
        proposals_extracted: 7,
        candidates_created: 6,
        queued_review: 4,
      }));
    const updates: ColdStartJobInfo[] = [];
    const onError = vi.fn();

    const stop = startColdStartJobPolling({
      projectId: 'proj_1',
      jobId: 'csj_test_1',
      fetchJob,
      onUpdate: (job) => updates.push(job),
      onError,
      intervalMs: 100,
    });

    await vi.advanceTimersByTimeAsync(100);
    expect(updates).toHaveLength(1);
    expect(updates[0].chapters_done).toBe(1);

    await vi.advanceTimersByTimeAsync(100);
    expect(updates).toHaveLength(2);
    expect(updates[1].chapters_done).toBe(2);

    await vi.advanceTimersByTimeAsync(100);
    expect(updates).toHaveLength(3);
    expect(updates[2].status).toBe('completed');
    expect(updates[2].candidates_created).toBe(6);

    // Should stop polling after completion.
    await vi.advanceTimersByTimeAsync(500);
    expect(fetchJob).toHaveBeenCalledTimes(3);
    expect(onError).not.toHaveBeenCalled();
    stop();
  });

  it('stops polling immediately when cleanup is called', async () => {
    vi.useFakeTimers();
    const fetchJob = vi.fn().mockResolvedValue(makeJob({ status: 'running', chapters_done: 1 }));
    const onUpdate = vi.fn();
    const stop = startColdStartJobPolling({
      projectId: 'proj_1',
      jobId: 'csj_test_1',
      fetchJob,
      onUpdate,
      onError: vi.fn(),
      intervalMs: 100,
    });

    stop();
    await vi.advanceTimersByTimeAsync(500);
    expect(fetchJob).not.toHaveBeenCalled();
    expect(onUpdate).not.toHaveBeenCalled();
  });

  it('blocks validation when text contains NUL or excessive replacement characters', () => {
    const nulResult = validateManuscriptText('第一章\u0000损坏字节');
    expect(nulResult.valid).toBe(false);
    expect(nulResult.error).toBe('文件编码无法识别，请另存为 UTF-8 后重试。');

    const garbledResult = validateManuscriptText('\uFFFD'.repeat(10));
    expect(garbledResult.valid).toBe(false);
    expect(garbledResult.error).toBe('文件编码无法识别，请另存为 UTF-8 后重试。');
  });

  it('retries transient polling failures with bounded backoff and recovers on next success', async () => {
    vi.useFakeTimers();
    const fetchJob = vi.fn()
      .mockRejectedValueOnce(new TypeError('Failed to fetch'))
      .mockRejectedValueOnce(new TypeError('Failed to fetch'))
      .mockResolvedValueOnce(makeJob({ status: 'running', chapters_done: 1 }))
      .mockResolvedValueOnce(makeJob({ status: 'completed', chapters_done: 3 }));
    const updates: ColdStartJobInfo[] = [];
    const errorContexts: PollErrorContext[] = [];

    const stop = startColdStartJobPolling({
      projectId: 'proj_1',
      jobId: 'csj_test_1',
      fetchJob,
      onUpdate: (job) => updates.push(job),
      onError: (_err, ctx) => errorContexts.push(ctx),
      intervalMs: 100,
      maxBackoffMs: 500,
    });

    // Tick 1 at 100ms -> fails (attempt 1, schedules retry at 200ms)
    await vi.advanceTimersByTimeAsync(100);
    expect(errorContexts).toEqual([{ attempt: 1, maxRetries: IMPORT_POLL_MAX_RETRIES, exhausted: false }]);
    expect(updates).toHaveLength(0);

    // Tick 2 at +200ms -> fails (attempt 2, schedules retry at 400ms)
    await vi.advanceTimersByTimeAsync(200);
    expect(errorContexts).toHaveLength(2);
    expect(errorContexts[1]).toEqual({ attempt: 2, maxRetries: IMPORT_POLL_MAX_RETRIES, exhausted: false });

    // Tick 3 at +400ms -> succeeds! Resumes normal 100ms interval.
    await vi.advanceTimersByTimeAsync(400);
    expect(updates).toHaveLength(1);
    expect(updates[0].chapters_done).toBe(1);

    // Tick 4 at +100ms -> completes and stops.
    await vi.advanceTimersByTimeAsync(100);
    expect(updates).toHaveLength(2);
    expect(updates[1].status).toBe('completed');

    await vi.advanceTimersByTimeAsync(1000);
    expect(fetchJob).toHaveBeenCalledTimes(4);
    stop();
  });

  it('pauses polling after 5 consecutive failures and marks context exhausted', async () => {
    vi.useFakeTimers();
    const fetchJob = vi.fn().mockRejectedValue(new TypeError('Failed to fetch'));
    const errorContexts: PollErrorContext[] = [];

    const stop = startColdStartJobPolling({
      projectId: 'proj_1',
      jobId: 'csj_test_1',
      fetchJob,
      onUpdate: vi.fn(),
      onError: (_err, ctx) => errorContexts.push(ctx),
      intervalMs: 100,
      maxBackoffMs: 1000,
    });

    // 100 + 200 + 400 + 800 + 1000 = 2500ms covers 5 consecutive attempts
    await vi.advanceTimersByTimeAsync(3000);
    expect(fetchJob).toHaveBeenCalledTimes(5);
    expect(errorContexts).toHaveLength(5);
    expect(errorContexts[3].exhausted).toBe(false);
    expect(errorContexts[4]).toEqual({ attempt: 5, maxRetries: 5, exhausted: true });

    // Must remain paused after exhaustion
    await vi.advanceTimersByTimeAsync(5000);
    expect(fetchJob).toHaveBeenCalledTimes(5);
    stop();
  });

  it('renders ExportMenu trigger with accessible menu semantics', () => {
    const markup = renderToStaticMarkup(createElement(ExportMenu, {
      projectId: 'proj_1',
      buttonLabel: '导出',
      options: [
        { id: 'book-md', label: '全书 Markdown (.md)', params: { format: 'md', scope: 'book' } },
      ],
    }));

    expect(markup).toContain('aria-haspopup="menu"');
    expect(markup).toContain('aria-expanded="false"');
    expect(markup).toContain('导出');
  });
});
