import { createElement, createRef } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';
import ChapterEditor from './ChapterEditor';
import {
  createPassageUndoSnapshot,
  isPassageUndoValid,
  isUndoKeyShortcut,
  splicePassageReplacement,
} from './passageUtils';

describe('ChapterEditor', () => {
  it('shows an unknown target instead of inventing a word count', () => {
    const markup = renderToStaticMarkup(createElement(ChapterEditor, {
      chapter: 4,
      title: '月台尽头',
      text: '已有正文',
      textareaRef: createRef<HTMLTextAreaElement>(),
      dirty: false,
      canSave: true,
      saving: false,
      saveMessage: '正文已与服务端同步',
      generating: false,
      generationStages: [],
      contentLanguage: 'zh-CN',
      onChange: () => undefined,
      onSave: () => undefined,
      onGenerate: () => undefined,
    }));

    expect(markup).toContain('<span>目标字数</span><strong>—</strong>');
  });

  it('renders an unlocked blank chapter with editable placeholder and no AI lock copy', () => {
    const markup = renderToStaticMarkup(createElement(ChapterEditor, {
      chapter: 5,
      title: '失名列车',
      text: '',
      textareaRef: createRef<HTMLTextAreaElement>(),
      dirty: false,
      canSave: false,
      canEdit: true,
      saving: false,
      autosaveState: 'idle',
      saveMessage: '空白章节已解锁，可直接写作，停顿 2 秒后自动保存',
      generating: false,
      generationStages: [],
      contentLanguage: 'zh-CN',
      onChange: () => undefined,
      onSave: () => undefined,
      onGenerate: () => undefined,
    }));

    expect(markup).not.toContain('readOnly');
    expect(markup).not.toContain('先使用「生成候选」建立本章修订');
    expect(markup).toContain('空白稿纸');
    expect(markup).toContain('停顿 2 秒后自动保存');
  });

  it('renders autosave states and crash recovery banner', () => {
    const conflictMarkup = renderToStaticMarkup(createElement(ChapterEditor, {
      chapter: 5,
      title: '失名列车',
      text: '本地正文',
      textareaRef: createRef<HTMLTextAreaElement>(),
      dirty: true,
      canSave: true,
      canEdit: true,
      saving: false,
      autosaveState: 'conflict',
      saveMessage: '版本冲突：自动保存已暂停，本地正文已保留',
      pendingBackup: { text: '恢复内容', updatedAt: '2026-12-21T10:00:00Z' },
      onRestoreBackup: () => undefined,
      onDiscardBackup: () => undefined,
      generating: false,
      generationStages: [],
      contentLanguage: 'zh-CN',
      onChange: () => undefined,
      onSave: () => undefined,
      onGenerate: () => undefined,
    }));

    expect(conflictMarkup).toContain('版本冲突');
    expect(conflictMarkup).toContain('重新保存');
    expect(conflictMarkup).toContain('检测到未同步的本地草稿备份');
    expect(conflictMarkup).toContain('恢复本地草稿');

    const offlineMarkup = renderToStaticMarkup(createElement(ChapterEditor, {
      chapter: 5,
      title: '失名列车',
      text: '离线正文',
      textareaRef: createRef<HTMLTextAreaElement>(),
      dirty: true,
      canSave: true,
      canEdit: true,
      saving: false,
      autosaveState: 'offline_backup',
      saveMessage: '服务端保存失败，已保留本地离线备份',
      generating: false,
      generationStages: [],
      contentLanguage: 'zh-CN',
      onChange: () => undefined,
      onSave: () => undefined,
      onGenerate: () => undefined,
    }));

    expect(offlineMarkup).toContain('离线备份');
    expect(offlineMarkup).toContain('已保留本地离线备份');
  });

  it('exposes cursor continue when editable and disables whole-chapter generate while passage preview is open', () => {
    const markup = renderToStaticMarkup(createElement(ChapterEditor, {
      projectId: 'book-1',
      baseRevisionId: 'rev-1',
      chapter: 4,
      title: '潮汐钟',
      text: '林默推开铁门，雨点打在石阶上。',
      textareaRef: createRef<HTMLTextAreaElement>(),
      dirty: true,
      canSave: true,
      canEdit: true,
      saving: false,
      saveMessage: '待自动保存',
      generating: false,
      generationStages: [],
      passageOpen: true,
      contentLanguage: 'zh-CN',
      onChange: () => undefined,
      onSave: () => undefined,
      onGenerate: () => undefined,
    }));

    expect(markup).toContain('光标续写');
    expect(markup).not.toContain('readOnly');
    expect(markup).toContain('disabled=""');
    expect(markup).toContain('passage-overlay-anchor');
    expect(markup).toContain('passage-overlay-stack');
  });

  it('creates a pre-accept undo snapshot with clamped selection offsets for rewrite and continue', () => {
    const previousText = '前文。林默推开铁门。后文。';
    const start = previousText.indexOf('林默推开铁门。');
    const end = start + '林默推开铁门。'.length;
    const { nextText } = splicePassageReplacement(
      previousText,
      start,
      end,
      '林默猛地推开生锈的铁门。',
      'rewrite',
    );

    const undoSnapshot = createPassageUndoSnapshot(previousText, nextText, {
      start,
      end,
      action: 'rewrite',
    });

    expect(undoSnapshot).toEqual({
      previousText,
      acceptedText: nextText,
      previousSelectionStart: start,
      previousSelectionEnd: end,
      action: 'rewrite',
    });

    const clamped = createPassageUndoSnapshot('短文本', '短文本续写', {
      start: -5,
      end: 99,
      action: 'continue',
    });
    expect(clamped.previousSelectionStart).toBe(0);
    expect(clamped.previousSelectionEnd).toBe('短文本'.length);
    expect(clamped.action).toBe('continue');
  });

  it('matches Ctrl+Z and Cmd+Z without Shift/Alt and invalidates stale undo snapshots after manual edits', () => {
    expect(isUndoKeyShortcut({ ctrlKey: true, metaKey: false, shiftKey: false, altKey: false, key: 'z' })).toBe(true);
    expect(isUndoKeyShortcut({ ctrlKey: false, metaKey: true, shiftKey: false, altKey: false, key: 'Z' })).toBe(true);
    expect(isUndoKeyShortcut({ ctrlKey: true, metaKey: false, shiftKey: true, altKey: false, key: 'z' })).toBe(false);
    expect(isUndoKeyShortcut({ ctrlKey: false, metaKey: true, shiftKey: true, altKey: false, key: 'z' })).toBe(false);
    expect(isUndoKeyShortcut({ ctrlKey: true, metaKey: false, shiftKey: false, altKey: true, key: 'z' })).toBe(false);
    expect(isUndoKeyShortcut({ ctrlKey: false, metaKey: false, shiftKey: false, altKey: false, key: 'z' })).toBe(false);

    const snapshot = createPassageUndoSnapshot('原文段落。', '改写后段落。', {
      start: 0,
      end: 5,
      action: 'rewrite',
    });
    expect(isPassageUndoValid('改写后段落。', snapshot)).toBe(true);
    expect(isPassageUndoValid('改写后段落。手写补充。', snapshot)).toBe(false);
    expect(isPassageUndoValid('改写后段落。', null)).toBe(false);
  });
});
