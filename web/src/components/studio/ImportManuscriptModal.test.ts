import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { ColdStartJobInfo } from '../../api/types';
import ExportMenu from '../ui/ExportMenu';
import {
  LARGE_MANUSCRIPT_CHAR_THRESHOLD,
  deriveTitleFromFilename,
  startColdStartJobPolling,
  validateManuscriptText,
} from './ImportManuscriptModal';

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
