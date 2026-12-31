import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  ApiError,
  api,
  parseContentDispositionFilename,
  setApiKey,
} from './client';

function stubLocalStorage(): Map<string, string> {
  const store = new Map<string, string>();
  vi.stubGlobal('localStorage', {
    getItem: (key: string) => store.get(key) ?? null,
    setItem: (key: string, value: string) => { store.set(key, value); },
    removeItem: (key: string) => { store.delete(key); },
  });
  return store;
}

describe('Cold-start import & export API client', () => {
  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it('calls POST /v1/cold_start/preview for stateless split preview', async () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify({
      chapters_total: 2,
      chapters: [
        { chapter_no: 1, title: '第一章 开局', chars: 1200 },
        { chapter_no: 2, title: '第二章 试炼', chars: 1500 },
      ],
    }), { status: 200, headers: { 'Content-Type': 'application/json' } }));
    vi.stubGlobal('fetch', fetchMock);

    const preview = await api.coldStartPreview({
      full_text: '第一章 开局\n正文A\n第二章 试炼\n正文B',
    });

    expect(preview.chapters_total).toBe(2);
    expect(preview.chapters[1]).toEqual({ chapter_no: 2, title: '第二章 试炼', chars: 1500 });
    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toBe('/v1/cold_start/preview');
    expect(init.method).toBe('POST');
    expect(JSON.parse(String(init.body))).toEqual({
      full_text: '第一章 开局\n正文A\n第二章 试炼\n正文B',
    });
  });

  it('calls POST /v1/{id}/cold_start/import with dry_run=true for split preview', async () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify({
      chapters_total: 2,
      chapters: [
        { chapter_no: 1, title: '第一章 开局', chars: 1200 },
        { chapter_no: 2, title: '第二章 试炼', chars: 1500 },
      ],
    }), { status: 202, headers: { 'Content-Type': 'application/json' } }));
    vi.stubGlobal('fetch', fetchMock);

    const preview = await api.coldStartImportPreview('proj_1', {
      full_text: '第一章 开局\n正文A\n第二章 试炼\n正文B',
    });

    expect(preview.chapters_total).toBe(2);
    expect(preview.chapters[0]).toEqual({ chapter_no: 1, title: '第一章 开局', chars: 1200 });
    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toBe('/v1/proj_1/cold_start/import');
    expect(init.method).toBe('POST');
    expect(JSON.parse(String(init.body))).toMatchObject({
      dry_run: true,
      full_text: '第一章 开局\n正文A\n第二章 试炼\n正文B',
    });
  });

  it('surfaces 422 validation errors from cold_start/import cleanly as ApiError', async () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify({
      detail: '切章结果为空——检查正文内容',
    }), { status: 422, headers: { 'Content-Type': 'application/json' } }));
    vi.stubGlobal('fetch', fetchMock);

    await expect(
      api.coldStartImportPreview('proj_1', { full_text: '   ' }),
    ).rejects.toMatchObject({
      name: 'ApiError',
      status: 422,
      message: '切章结果为空——检查正文内容',
    });
  });

  it('starts an import job and queries job list and status', async () => {
    const jobPayload = {
      job_id: 'csj_001',
      project_id: 'proj_1',
      status: 'running',
      chapters_total: 3,
      chapters_done: 1,
      proposals_extracted: 4,
      dedup_dropped: 0,
      candidates_created: 0,
      auto_promoted: 0,
      staged_low: 0,
      queued_review: 0,
      error: null,
      started_at: '2026-12-21T00:00:00Z',
      finished_at: null,
    };

    const fetchMock = vi.fn()
      .mockResolvedValueOnce(new Response(JSON.stringify(jobPayload), { status: 202 }))
      .mockResolvedValueOnce(new Response(JSON.stringify([jobPayload]), { status: 200 }))
      .mockResolvedValueOnce(new Response(JSON.stringify({
        ...jobPayload,
        status: 'completed',
        chapters_done: 3,
      }), { status: 200 }));
    vi.stubGlobal('fetch', fetchMock);

    const started = await api.coldStartImport('proj_1', {
      full_text: '第一章\n内容',
      auto_promote_low_risk: true,
    });
    expect(started.job_id).toBe('csj_001');
    const [, startInit] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(JSON.parse(String(startInit.body))).toMatchObject({
      dry_run: false,
      auto_promote_low_risk: true,
    });

    const jobs = await api.listColdStartJobs('proj_1');
    expect(jobs).toHaveLength(1);
    expect(fetchMock.mock.calls[1][0]).toBe('/v1/proj_1/cold_start/jobs');

    const latest = await api.getColdStartJob('proj_1', 'csj_001');
    expect(latest.status).toBe('completed');
    expect(latest.chapters_done).toBe(3);
    expect(fetchMock.mock.calls[2][0]).toBe('/v1/proj_1/cold_start/jobs/csj_001');
  });

  it('sends Bearer API key on exportProject and parses UTF-8 attachment filename', async () => {
    stubLocalStorage();
    setApiKey('my-secret-key');

    const fetchMock = vi.fn().mockResolvedValue(new Response('# 山海长歌\n\n## 第 1 章\n正文', {
      status: 200,
      headers: {
        'Content-Type': 'text/markdown; charset=utf-8',
        'Content-Disposition': "attachment; filename=\"proj_1.md\"; filename*=UTF-8''%E5%B1%B1%E6%B5%B7%E9%95%BF%E6%AD%8C.md",
      },
    }));
    vi.stubGlobal('fetch', fetchMock);

    const result = await api.exportProject('proj_1', {
      format: 'md',
      scope: 'book',
      include_bible: true,
    });

    expect(result.filename).toBe('山海长歌.md');
    expect(result.contentType).toContain('text/markdown');
    expect(await result.blob.text()).toContain('# 山海长歌');

    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toBe('/v1/proj_1/export?format=md&scope=book&include_bible=true');
    expect((init.headers as Record<string, string>).Authorization).toBe('Bearer my-secret-key');
  });

  it('throws ApiError on 404 from exportProject', async () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify({
      error: { code: 'not_found', message: '第 99 章不存在' },
    }), { status: 404, headers: { 'Content-Type': 'application/json' } }));
    vi.stubGlobal('fetch', fetchMock);

    let caught: unknown;
    try {
      await api.exportProject('proj_1', { format: 'txt', scope: 'chapter', chapter_no: 99 });
    } catch (err) {
      caught = err;
    }
    expect(caught).toBeInstanceOf(ApiError);
    expect((caught as ApiError).status).toBe(404);
    expect((caught as ApiError).message).toBe('第 99 章不存在');
  });

  it('parses Content-Disposition filenames safely with UTF-8 and ASCII fallbacks', () => {
    expect(parseContentDispositionFilename(
      "attachment; filename=\"book.md\"; filename*=UTF-8''%E4%BF%AE%E4%BB%99%E4%BC%A0.md",
      'fallback.md',
    )).toBe('修仙传.md');
    expect(parseContentDispositionFilename(
      'attachment; filename="my_book-ch1.txt"',
      'fallback.txt',
    )).toBe('my_book-ch1.txt');
    expect(parseContentDispositionFilename(null, 'fallback.md')).toBe('fallback.md');
  });

  it('supports docx and epub export formats with standard fallback MIME types', async () => {
    const docxHeaders = new Headers({
      'Content-Disposition': "attachment; filename=\"proj_1-ch1.docx\"; filename*=UTF-8''%E5%B1%B1%E6%B5%B7-ch1.docx",
    });
    const epubHeaders = new Headers({
      'Content-Disposition': "attachment; filename=\"proj_1.epub\"; filename*=UTF-8''%E5%B1%B1%E6%B5%B7.epub",
    });

    const fetchMock = vi.fn()
      .mockResolvedValueOnce({
        ok: true,
        status: 200,
        headers: docxHeaders,
        blob: async () => new Blob([new Uint8Array([0x50, 0x4b, 0x03, 0x04])]),
      } as unknown as Response)
      .mockResolvedValueOnce({
        ok: true,
        status: 200,
        headers: epubHeaders,
        blob: async () => new Blob([new Uint8Array([0x50, 0x4b, 0x03, 0x04])]),
      } as unknown as Response);
    vi.stubGlobal('fetch', fetchMock);

    const docxRes = await api.exportProject('proj_1', {
      format: 'docx',
      scope: 'chapter',
      chapter_no: 1,
    });
    expect(docxRes.filename).toBe('山海-ch1.docx');
    expect(docxRes.contentType).toBe(
      'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
    );
    expect(fetchMock.mock.calls[0][0]).toBe('/v1/proj_1/export?format=docx&scope=chapter&chapter_no=1');

    const epubRes = await api.exportProject('proj_1', {
      format: 'epub',
      scope: 'book',
      include_bible: true,
    });
    expect(epubRes.filename).toBe('山海.epub');
    expect(epubRes.contentType).toBe('application/epub+zip');
    expect(fetchMock.mock.calls[1][0]).toBe('/v1/proj_1/export?format=epub&scope=book&include_bible=true');
  });
});
