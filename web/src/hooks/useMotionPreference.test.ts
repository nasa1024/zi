import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  MOTION_STORAGE_KEY,
  applyDocumentMotionState,
  readStoredMotionPreference,
  systemPrefersReducedMotion,
  writeStoredMotionPreference,
} from './useMotionPreference';

describe('useMotionPreference helpers', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('returns null when window is unavailable', () => {
    expect(readStoredMotionPreference()).toBeNull();
    expect(systemPrefersReducedMotion()).toBe(false);
  });

  it('reads and writes valid localStorage values and ignores invalid values', () => {
    const store = new Map<string, string>();
    vi.stubGlobal('window', {
      localStorage: {
        getItem: (key: string) => store.get(key) ?? null,
        setItem: (key: string, value: string) => {
          store.set(key, value);
        },
      },
    });

    expect(readStoredMotionPreference()).toBeNull();

    writeStoredMotionPreference('paused');
    expect(store.get(MOTION_STORAGE_KEY)).toBe('paused');
    expect(readStoredMotionPreference()).toBe('paused');

    writeStoredMotionPreference('running');
    expect(readStoredMotionPreference()).toBe('running');

    store.set(MOTION_STORAGE_KEY, 'unexpected');
    expect(readStoredMotionPreference()).toBeNull();
  });

  it('guards against restricted localStorage throwing errors', () => {
    vi.stubGlobal('window', {
      localStorage: {
        getItem: () => {
          throw new Error('SecurityError');
        },
        setItem: () => {
          throw new Error('QuotaExceededError');
        },
      },
    });

    expect(readStoredMotionPreference()).toBeNull();
    expect(() => writeStoredMotionPreference('paused')).not.toThrow();
  });

  it('reads prefers-reduced-motion media query', () => {
    vi.stubGlobal('window', {
      matchMedia: (query: string) => ({
        matches: query === '(prefers-reduced-motion: reduce)',
      }),
    });

    expect(systemPrefersReducedMotion()).toBe(true);
  });

  it('applies data-motion attribute on documentElement', () => {
    const attrs = new Map<string, string>();
    vi.stubGlobal('document', {
      documentElement: {
        setAttribute: (name: string, value: string) => {
          attrs.set(name, value);
        },
        removeAttribute: (name: string) => {
          attrs.delete(name);
        },
      },
    });

    applyDocumentMotionState(true, false);
    expect(attrs.get('data-motion')).toBe('paused');

    applyDocumentMotionState(false, true);
    expect(attrs.get('data-motion')).toBe('running');

    applyDocumentMotionState(false, false);
    expect(attrs.has('data-motion')).toBe(false);
  });
});
