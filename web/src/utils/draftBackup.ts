export interface LocalDraftBackup {
  text: string;
  updatedAt: string;
  baseRevisionId: string | null;
}

const BACKUP_KEY_PREFIX = 'zi:draft-backup:';

export function draftBackupKey(projectId: string, chapter: number): string {
  return `${BACKUP_KEY_PREFIX}${encodeURIComponent(projectId)}:${chapter}`;
}

function getStorage(storage?: Storage | null): Storage | null {
  if (storage !== undefined) return storage;
  try {
    if (typeof window === 'undefined') return null;
    return window.localStorage ?? null;
  } catch {
    return null;
  }
}

export function readDraftBackup(
  projectId: string,
  chapter: number,
  storage?: Storage | null,
): LocalDraftBackup | null {
  const target = getStorage(storage);
  if (!target) return null;
  try {
    const raw = target.getItem(draftBackupKey(projectId, chapter));
    if (!raw) return null;
    const parsed: unknown = JSON.parse(raw);
    if (!parsed || typeof parsed !== 'object') return null;
    const record = parsed as Record<string, unknown>;
    if (typeof record.text !== 'string') return null;
    return {
      text: record.text,
      updatedAt: typeof record.updatedAt === 'string' ? record.updatedAt : '',
      baseRevisionId: typeof record.baseRevisionId === 'string' ? record.baseRevisionId : null,
    };
  } catch {
    return null;
  }
}

export function writeDraftBackup(
  projectId: string,
  chapter: number,
  backup: LocalDraftBackup,
  storage?: Storage | null,
): boolean {
  const target = getStorage(storage);
  if (!target) return false;
  try {
    target.setItem(draftBackupKey(projectId, chapter), JSON.stringify(backup));
    return true;
  } catch {
    return false;
  }
}

export function clearDraftBackup(
  projectId: string,
  chapter: number,
  storage?: Storage | null,
): void {
  const target = getStorage(storage);
  if (!target) return;
  try {
    target.removeItem(draftBackupKey(projectId, chapter));
  } catch {
    // Ignore storage privacy/quota errors so editing and saving remain unblocked.
  }
}
