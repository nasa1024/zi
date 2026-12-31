import { describe, expect, it } from 'vitest';
import { computeDraftLineDiff } from './draftDiff';

describe('computeDraftLineDiff', () => {
  it('marks identical drafts as unchanged', () => {
    const text = '第一段：潮汐钟停止在午夜。\n第二段：站台上起雾了。';
    const diff = computeDraftLineDiff(text, text);

    expect(diff.identical).toBe(true);
    expect(diff.addedCount).toBe(0);
    expect(diff.removedCount).toBe(0);
    expect(diff.unchangedCount).toBe(2);
    expect(diff.lines).toEqual([
      { kind: 'equal', text: '第一段：潮汐钟停止在午夜。' },
      { kind: 'equal', text: '第二段：站台上起雾了。' },
    ]);
  });

  it('detects replaced, removed, and restored passages between drafts', () => {
    const current = '第一段：潮汐钟。\n第二段：AI 改写后的场景。\n第三段：尾声。';
    const target = '第一段：潮汐钟。\n第二段：作者原稿中的细节。\n补充段落：信封上的日期。\n第三段：尾声。';
    const diff = computeDraftLineDiff(current, target);

    expect(diff.identical).toBe(false);
    expect(diff.unchangedCount).toBe(2);
    expect(diff.removedCount).toBe(1);
    expect(diff.addedCount).toBe(2);
    expect(diff.lines).toEqual([
      { kind: 'equal', text: '第一段：潮汐钟。' },
      { kind: 'removed', text: '第二段：AI 改写后的场景。' },
      { kind: 'added', text: '第二段：作者原稿中的细节。' },
      { kind: 'added', text: '补充段落：信封上的日期。' },
      { kind: 'equal', text: '第三段：尾声。' },
    ]);
  });

  it('handles empty current draft when comparing against a historical revision', () => {
    const diff = computeDraftLineDiff('', '恢复的第一段\n恢复的第二段');
    expect(diff.identical).toBe(false);
    expect(diff.removedCount).toBe(0);
    expect(diff.addedCount).toBe(2);
  });

  it('falls back gracefully for very large drafts without freezing', () => {
    const a = Array.from({ length: 700 }, (_, i) => `current-${i}`).join('\n');
    const b = Array.from({ length: 700 }, (_, i) => `target-${i}`).join('\n');
    const diff = computeDraftLineDiff(a, b);
    expect(diff.identical).toBe(false);
    expect(diff.removedCount).toBe(700);
    expect(diff.addedCount).toBe(700);
  });
});
