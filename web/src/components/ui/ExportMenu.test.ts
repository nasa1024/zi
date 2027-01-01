import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';
import { STUDIO_BOOK_EXPORT_OPTIONS } from '../../pages/StudioPage';
import ExportMenu, { runExportSelection } from './ExportMenu';
import type { ExportMenuOption } from './ExportMenu';

const SAMPLE_OPTION: ExportMenuOption = {
  id: 'book-docx',
  label: '全书 Word 文档 (.docx)',
  detail: '含分卷与世界观设定集附录',
  params: { format: 'docx', scope: 'book', include_bible: true },
};

describe('ExportMenu', () => {
  it('renders trigger cleanly in SSR', () => {
    const markup = renderToStaticMarkup(
      createElement(ExportMenu, {
        projectId: 'proj-1',
        options: STUDIO_BOOK_EXPORT_OPTIONS,
      }),
    );
    expect(markup).toContain('导出');
  });

  it('awaits onBeforeExport and downloads when it resolves true', async () => {
    const order: string[] = [];
    const onBeforeExport = vi.fn(async () => {
      order.push('before');
      return true;
    });
    const downloadExport = vi.fn(async () => {
      order.push('download');
      return '山海长歌.docx';
    });
    const setDownloadingId = vi.fn();
    const setLocalError = vi.fn();
    const setOpen = vi.fn();
    const onSuccess = vi.fn();
    const onError = vi.fn();

    const ok = await runExportSelection({
      projectId: 'proj-1',
      option: SAMPLE_OPTION,
      onBeforeExport,
      downloadExport,
      setDownloadingId,
      setLocalError,
      setOpen,
      onSuccess,
      onError,
    });

    expect(ok).toBe(true);
    expect(order).toEqual(['before', 'download']);
    expect(downloadExport).toHaveBeenCalledWith('proj-1', SAMPLE_OPTION.params);
    expect(setDownloadingId).toHaveBeenNthCalledWith(1, 'book-docx');
    expect(setDownloadingId).toHaveBeenLastCalledWith(null);
    expect(setOpen).toHaveBeenCalledWith(false);
    expect(onSuccess).toHaveBeenCalledWith('山海长歌.docx');
    expect(onError).not.toHaveBeenCalled();
  });

  it('aborts download and resets downloadingId when onBeforeExport resolves false', async () => {
    const onBeforeExport = vi.fn(async () => false);
    const downloadExport = vi.fn(async () => 'should-not-run.docx');
    const setDownloadingId = vi.fn();
    const setLocalError = vi.fn();
    const setOpen = vi.fn();
    const onSuccess = vi.fn();
    const onError = vi.fn();

    const ok = await runExportSelection({
      projectId: 'proj-1',
      option: SAMPLE_OPTION,
      onBeforeExport,
      downloadExport,
      setDownloadingId,
      setLocalError,
      setOpen,
      onSuccess,
      onError,
    });

    expect(ok).toBe(false);
    expect(onBeforeExport).toHaveBeenCalledTimes(1);
    expect(downloadExport).not.toHaveBeenCalled();
    expect(setDownloadingId).toHaveBeenNthCalledWith(1, 'book-docx');
    expect(setDownloadingId).toHaveBeenLastCalledWith(null);
    expect(setOpen).toHaveBeenCalledWith(false);
    expect(onSuccess).not.toHaveBeenCalled();
    expect(onError).not.toHaveBeenCalled();
  });

  it('aborts download, resets downloadingId, and reports error when onBeforeExport throws', async () => {
    const onBeforeExport = vi.fn(async () => {
      throw new Error('保存草稿失败');
    });
    const downloadExport = vi.fn(async () => 'should-not-run.docx');
    const setDownloadingId = vi.fn();
    const setLocalError = vi.fn();
    const setOpen = vi.fn();
    const onSuccess = vi.fn();
    const onError = vi.fn();

    const ok = await runExportSelection({
      projectId: 'proj-1',
      option: SAMPLE_OPTION,
      onBeforeExport,
      downloadExport,
      setDownloadingId,
      setLocalError,
      setOpen,
      onSuccess,
      onError,
    });

    expect(ok).toBe(false);
    expect(downloadExport).not.toHaveBeenCalled();
    expect(setDownloadingId).toHaveBeenLastCalledWith(null);
    expect(setLocalError).toHaveBeenLastCalledWith('保存草稿失败');
    expect(onError).toHaveBeenCalledWith('保存草稿失败');
    expect(onSuccess).not.toHaveBeenCalled();
  });

  it('reports error and resets downloadingId when downloadExport rejects', async () => {
    const downloadExport = vi.fn(async () => {
      throw new Error('导出服务暂不可用');
    });
    const setDownloadingId = vi.fn();
    const setLocalError = vi.fn();
    const setOpen = vi.fn();
    const onSuccess = vi.fn();
    const onError = vi.fn();

    const ok = await runExportSelection({
      projectId: 'proj-1',
      option: SAMPLE_OPTION,
      downloadExport,
      setDownloadingId,
      setLocalError,
      setOpen,
      onSuccess,
      onError,
    });

    expect(ok).toBe(false);
    expect(setDownloadingId).toHaveBeenLastCalledWith(null);
    expect(setLocalError).toHaveBeenLastCalledWith('导出服务暂不可用');
    expect(onError).toHaveBeenCalledWith('导出服务暂不可用');
    expect(onSuccess).not.toHaveBeenCalled();
  });
});

describe('STUDIO_BOOK_EXPORT_OPTIONS', () => {
  it('includes md, txt, docx, and epub book export formats with localized Chinese copy', () => {
    const bookFormats = new Set(
      STUDIO_BOOK_EXPORT_OPTIONS
        .filter((opt) => opt.params.scope === 'book')
        .map((opt) => opt.params.format),
    );
    expect(bookFormats).toEqual(new Set(['md', 'txt', 'docx', 'epub']));

    for (const option of STUDIO_BOOK_EXPORT_OPTIONS) {
      expect(option.label).not.toContain('Story Bible');
      expect(option.detail ?? '').not.toContain('Story Bible');
    }
  });
});
