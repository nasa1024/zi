import { describe, expect, it } from 'vitest';
import {
  clearDraftBackup,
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
