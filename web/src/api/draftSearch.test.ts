import { afterEach, describe, expect, it, vi } from 'vitest';
import { api } from './client';

describe('manuscript search & batch replace client methods', () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('builds searchDrafts query string with options', async () => {
    const payload = {
      query: '林风',
      case_sensitive: true,
      whole_word: true,
      chapter_from: 2,
      chapter_to: 5,
      search_mode: 'l0_scan',
      total_matches: 1,
      total_chapters: 1,
      returned_matches: 1,
      truncated: false,
      limit: 20,
      offset: 0,
      chapters: [],
    };
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      headers: new Headers({ 'content-type': 'application/json' }),
      text: async () => JSON.stringify(payload),
    });
    vi.stubGlobal('fetch', fetchMock);

    await api.searchDrafts('prj_1', '林风', {
      case_sensitive: true,
      whole_word: true,
      chapter_from: 2,
      chapter_to: 5,
      limit: 20,
      offset: 0,
    });

    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(init.method).toBe('GET');
    expect(url).toContain('/v1/prj_1/search/drafts?');
    expect(url).toContain('q=%E6%9E%97%E9%A3%8E');
    expect(url).toContain('case_sensitive=true');
    expect(url).toContain('whole_word=true');
    expect(url).toContain('chapter_from=2');
    expect(url).toContain('chapter_to=5');
    expect(url).toContain('limit=20');
    expect(url).toContain('offset=0');
  });

  it('sends replaceDrafts payload to POST /v1/{project_id}/drafts/replace', async () => {
    const payload = {
      dry_run: true,
      query: '林风',
      replacement: '林渊',
      case_sensitive: false,
      whole_word: false,
      total_replacements: 3,
      affected_chapters: 2,
      snippets_truncated: false,
      chapters: [],
    };
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      headers: new Headers({ 'content-type': 'application/json' }),
      text: async () => JSON.stringify(payload),
    });
    vi.stubGlobal('fetch', fetchMock);

    await api.replaceDrafts('prj_1', {
      query: '林风',
      replacement: '林渊',
      dry_run: true,
      exclude_chapters: [1],
    });

    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toBe('/v1/prj_1/drafts/replace');
    expect(init.method).toBe('POST');
    expect(JSON.parse(String(init.body))).toEqual({
      query: '林风',
      replacement: '林渊',
      dry_run: true,
      exclude_chapters: [1],
    });
  });
});
