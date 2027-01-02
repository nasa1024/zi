import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  clearDraftBackup,
  createDebouncedDraftBackup,
  DRAFT_BACKUP_DEBOUNCE_MS,
  draftBackupKey,
  readDraftBackup,
  writeDraftBackup,
} from './draftBackup';

function createMemoryStorage(): Storage {
  const data = new Map<string, string>();
  return {
    get length() {
      return data.size;
    },
    clear() {
      data.clear();
    },
    getItem(key: string) {
      return data.get(key) ?? null;
    },
    key(index: number) {
      return Array.from(data.keys())[index] ?? null;
    },
    removeItem(key: string) {
      data.delete(key);
    },
    setItem(key: string, value: string) {
      data.set(key, value);
    },
  };
}

describe('draftBackup', () => {
  it('writes, reads, and clears backups scoped by project and chapter', () => {
    const storage = createMemoryStorage();
    const ok = writeDraftBackup(
      'book/1',
      3,
      {
        text: '第三章未保存草稿',
        updatedAt: '2026-12-21T10:00:00Z',
        baseRevisionId: null,
      },
      storage,
    );

    expect(ok).toBe(true);
    expect(draftBackupKey('book/1', 3)).toBe('zi:draft-backup:book%2F1:3');
    expect(readDraftBackup('book/1', 3, storage)).toEqual({
      text: '第三章未保存草稿',
      updatedAt: '2026-12-21T10:00:00Z',
      baseRevisionId: null,
    });
    expect(readDraftBackup('book/1', 4, storage)).toBeNull();

    clearDraftBackup('book/1', 3, storage);
    expect(readDraftBackup('book/1', 3, storage)).toBeNull();
  });

  it('returns null for corrupt JSON payloads', () => {
    const storage = createMemoryStorage();
    storage.setItem(draftBackupKey('proj', 1), '{not-valid-json');
    expect(readDraftBackup('proj', 1, storage)).toBeNull();
  });

  it('handles quota and privacy-mode errors gracefully without throwing', () => {
    const throwingStorage: Storage = {
      length: 0,
      clear() {
        throw new Error('blocked');
      },
      getItem() {
        throw new Error('SecurityError');
      },
      key() {
        return null;
      },
      removeItem() {
        throw new Error('SecurityError');
      },
      setItem() {
        throw new Error('QuotaExceededError');
      },
    };

    expect(
      writeDraftBackup(
        'proj',
        2,
        { text: '草稿', updatedAt: '2026-12-21T10:00:00Z', baseRevisionId: 'rev-1' },
        throwingStorage,
      ),
    ).toBe(false);
    expect(readDraftBackup('proj', 2, throwingStorage)).toBeNull();
    expect(() => clearDraftBackup('proj', 2, throwingStorage)).not.toThrow();
  });
});

describe('createDebouncedDraftBackup', () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  it('coalesces 20 rapid updates within the debounce window into a single write', () => {
    vi.useFakeTimers();
    const storage = createMemoryStorage();
    const writeSpy = vi.fn(writeDraftBackup);
    const controller = createDebouncedDraftBackup({
      delayMs: DRAFT_BACKUP_DEBOUNCE_MS,
      storage,
      write: writeSpy,
    });

    for (let i = 1; i <= 20; i += 1) {
      controller.schedule('proj', 1, {
        text: `草稿-${i}`,
        updatedAt: '2026-12-21T10:00:00Z',
        baseRevisionId: 'rev-1',
      });
      vi.advanceTimersByTime(15);
    }

    expect(writeSpy).not.toHaveBeenCalled();
    expect(controller.hasPending()).toBe(true);

    vi.advanceTimersByTime(DRAFT_BACKUP_DEBOUNCE_MS);
    expect(writeSpy).toHaveBeenCalledTimes(1);
    expect(controller.hasPending()).toBe(false);
    expect(readDraftBackup('proj', 1, storage)?.text).toBe('草稿-20');
  });

  it('flushes immediately on demand and cancels pending writes on clear', () => {
    vi.useFakeTimers();
    const storage = createMemoryStorage();
    const writeSpy = vi.fn(writeDraftBackup);
    const onResult = vi.fn();
    const controller = createDebouncedDraftBackup({
      delayMs: DRAFT_BACKUP_DEBOUNCE_MS,
      storage,
      write: writeSpy,
    });

    controller.schedule(
      'proj',
      2,
      { text: '待刷新内容', updatedAt: '2026-12-21T10:00:00Z', baseRevisionId: null },
      onResult,
    );
    expect(controller.flush()).toBe(true);
    expect(writeSpy).toHaveBeenCalledTimes(1);
    expect(onResult).toHaveBeenCalledWith(true);
    expect(readDraftBackup('proj', 2, storage)?.text).toBe('待刷新内容');

    // Advancing timers after flush must not double-write
    vi.advanceTimersByTime(DRAFT_BACKUP_DEBOUNCE_MS * 2);
    expect(writeSpy).toHaveBeenCalledTimes(1);

    // Cancel prevents scheduled write from firing
    controller.schedule('proj', 2, {
      text: '将被取消的内容',
      updatedAt: '2026-12-21T10:01:00Z',
      baseRevisionId: null,
    });
    controller.cancel('proj', 2);
    expect(controller.hasPending()).toBe(false);
    vi.advanceTimersByTime(DRAFT_BACKUP_DEBOUNCE_MS * 2);
    expect(writeSpy).toHaveBeenCalledTimes(1);
    expect(readDraftBackup('proj', 2, storage)?.text).toBe('待刷新内容');
  });

  it('auto-flushes the previous chapter backup when scheduling for a different chapter', () => {
    vi.useFakeTimers();
    const storage = createMemoryStorage();
    const controller = createDebouncedDraftBackup({
      delayMs: DRAFT_BACKUP_DEBOUNCE_MS,
      storage,
    });

    controller.schedule('proj', 1, {
      text: '第一章未保存内容',
      updatedAt: '2026-12-21T10:00:00Z',
      baseRevisionId: null,
    });
    controller.schedule('proj', 2, {
      text: '第二章未保存内容',
      updatedAt: '2026-12-21T10:00:01Z',
      baseRevisionId: null,
    });

    expect(readDraftBackup('proj', 1, storage)?.text).toBe('第一章未保存内容');
    expect(readDraftBackup('proj', 2, storage)).toBeNull();

    vi.advanceTimersByTime(DRAFT_BACKUP_DEBOUNCE_MS);
    expect(readDraftBackup('proj', 2, storage)?.text).toBe('第二章未保存内容');
  });
});
