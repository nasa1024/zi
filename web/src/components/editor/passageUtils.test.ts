import { describe, expect, it } from 'vitest';
import {
  computeInlineDiff,
  extractSelectionContext,
  hasActionableSelection,
  isSelectionStale,
  readTextareaSelection,
  splicePassageReplacement,
} from './passageUtils';

describe('passageUtils', () => {
  it('reads and clamps textarea selection offsets accurately', () => {
    const span = readTextareaSelection({
      value: '雨夜里，林默推开了铁门。',
      selectionStart: 4,
      selectionEnd: 11,
    });
    expect(span).toEqual({
      start: 4,
      end: 11,
      text: '林默推开了铁门',
    });
    expect(hasActionableSelection(span)).toBe(true);
    expect(hasActionableSelection({ start: 4, end: 4, text: '' })).toBe(false);
    expect(hasActionableSelection({ start: 0, end: 2, text: '  ' })).toBe(false);
  });

  it('extracts bounded prefix and suffix context around the selection', () => {
    const fullText = 'A'.repeat(20) + 'TARGET' + 'B'.repeat(20);
    const ctx = extractSelectionContext(fullText, 20, 26, 8);
    expect(ctx.selectedText).toBe('TARGET');
    expect(ctx.prefixContext).toBe('A'.repeat(8));
    expect(ctx.suffixContext).toBe('B'.repeat(8));
  });

  it('splices rewrite, expand, and shorten replacements without altering surrounding text', () => {
    const original = '第一句。旧的中间段落。最后一句。';
    const start = original.indexOf('旧的中间段落。');
    const end = start + '旧的中间段落。'.length;

    const rewritten = splicePassageReplacement(original, start, end, '焕然一新的描写。', 'rewrite');
    expect(rewritten.nextText).toBe('第一句。焕然一新的描写。最后一句。');
    expect(rewritten.nextCursorStart).toBe(start);
    expect(rewritten.nextCursorEnd).toBe(start + '焕然一新的描写。'.length);

    const shortened = splicePassageReplacement(original, start, end, '精简句。', 'shorten');
    expect(shortened.nextText).toBe('第一句。精简句。最后一句。');
  });

  it('inserts continuation at cursor or after selection without deleting selected text', () => {
    const original = '钟声敲响。窗外起雾了。';
    const collapsed = splicePassageReplacement(original, 5, 5, '林默屏住呼吸。', 'continue');
    expect(collapsed.nextText).toBe('钟声敲响。林默屏住呼吸。窗外起雾了。');
    expect(collapsed.nextCursorStart).toBe(5);
    expect(collapsed.nextCursorEnd).toBe(12);

    const withSelection = splicePassageReplacement(original, 0, 5, '回声在走廊里散开。', 'continue');
    expect(withSelection.nextText).toBe('钟声敲响。回声在走廊里散开。窗外起雾了。');
    expect(withSelection.nextCursorStart).toBe(5);
  });

  it('detects stale selections when manual edits occur during an in-flight request', () => {
    const fullText = '前文。选中内容。后文。';
    const snapshot = {
      start: 3,
      end: 7,
      selectedText: '选中内容',
      fullText,
    };

    expect(isSelectionStale(fullText, snapshot)).toBe(false);
    // Editing before the selection shifts offsets -> stale
    expect(isSelectionStale('新增前文。选中内容。后文。', snapshot)).toBe(true);
    // Editing inside the selection -> stale
    expect(isSelectionStale('前文。改动内容。后文。', snapshot)).toBe(true);
    // Editing after the selection -> stale
    expect(isSelectionStale('前文。选中内容。后文补充。', snapshot)).toBe(true);
  });

  it('computes inline diff segments isolating common prefix and suffix', () => {
    const inserted = computeInlineDiff('林默推开铁门。', '林默推开生锈的铁门。');
    expect(inserted).toEqual([
      { type: 'equal', text: '林默推开' },
      { type: 'added', text: '生锈的' },
      { type: 'equal', text: '铁门。' },
    ]);

    const replaced = computeInlineDiff('旧句。', '新句。');
    expect(replaced).toEqual([
      { type: 'removed', text: '旧' },
      { type: 'added', text: '新' },
      { type: 'equal', text: '句。' },
    ]);
  });
});
