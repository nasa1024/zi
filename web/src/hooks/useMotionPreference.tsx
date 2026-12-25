import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  type JSX,
  type ReactNode,
} from 'react';

export const MOTION_STORAGE_KEY = 'zi:motion-preference';
export type StoredMotionPreference = 'paused' | 'running';

export interface MotionPreferenceContextValue {
  paused: boolean;
  hasExplicitPreference: boolean;
  setPaused: (paused: boolean) => void;
  toggleMotion: () => void;
}

const DEFAULT_CONTEXT: MotionPreferenceContextValue = {
  paused: false,
  hasExplicitPreference: false,
  setPaused: () => undefined,
  toggleMotion: () => undefined,
};

const MotionPreferenceContext = createContext<MotionPreferenceContextValue>(DEFAULT_CONTEXT);

export function readStoredMotionPreference(): StoredMotionPreference | null {
  if (typeof window === 'undefined') return null;
  try {
    const raw = window.localStorage.getItem(MOTION_STORAGE_KEY);
    if (raw === 'paused' || raw === 'running') {
      return raw;
    }
    return null;
  } catch {
    return null;
  }
}

export function writeStoredMotionPreference(value: StoredMotionPreference): void {
  if (typeof window === 'undefined') return;
  try {
    window.localStorage.setItem(MOTION_STORAGE_KEY, value);
  } catch {
    // Ignore storage errors in restricted browser modes.
  }
}

export function systemPrefersReducedMotion(): boolean {
  if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') {
    return false;
  }
  return window.matchMedia('(prefers-reduced-motion: reduce)').matches;
}

export function applyDocumentMotionState(
  paused: boolean,
  hasExplicitPreference: boolean,
): void {
  if (typeof document === 'undefined') return;
  const root = document.documentElement;
  if (paused) {
    root.setAttribute('data-motion', 'paused');
  } else if (hasExplicitPreference) {
    root.setAttribute('data-motion', 'running');
  } else {
    root.removeAttribute('data-motion');
  }
}

interface MotionState {
  paused: boolean;
  hasExplicitPreference: boolean;
}

function getInitialMotionState(): MotionState {
  const stored = readStoredMotionPreference();
  if (stored !== null) {
    return {
      paused: stored === 'paused',
      hasExplicitPreference: true,
    };
  }
  return {
    paused: systemPrefersReducedMotion(),
    hasExplicitPreference: false,
  };
}

export function MotionPreferenceProvider({ children }: { children: ReactNode }): JSX.Element {
  const [state, setState] = useState<MotionState>(getInitialMotionState);

  useEffect(() => {
    applyDocumentMotionState(state.paused, state.hasExplicitPreference);
  }, [state.paused, state.hasExplicitPreference]);

  useEffect(() => {
    if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') {
      return undefined;
    }
    const mediaQuery = window.matchMedia('(prefers-reduced-motion: reduce)');
    const handleChange = (event: MediaQueryListEvent): void => {
      setState((prev) => {
        if (prev.hasExplicitPreference) return prev;
        return {
          paused: event.matches,
          hasExplicitPreference: false,
        };
      });
    };

    if (typeof mediaQuery.addEventListener === 'function') {
      mediaQuery.addEventListener('change', handleChange);
      return () => mediaQuery.removeEventListener('change', handleChange);
    }
    mediaQuery.addListener(handleChange);
    return () => mediaQuery.removeListener(handleChange);
  }, []);

  const setPaused = useCallback((paused: boolean): void => {
    writeStoredMotionPreference(paused ? 'paused' : 'running');
    setState({
      paused,
      hasExplicitPreference: true,
    });
  }, []);

  const toggleMotion = useCallback((): void => {
    setState((prev) => {
      const nextPaused = !prev.paused;
      writeStoredMotionPreference(nextPaused ? 'paused' : 'running');
      return {
        paused: nextPaused,
        hasExplicitPreference: true,
      };
    });
  }, []);

  const value = useMemo<MotionPreferenceContextValue>(
    () => ({
      paused: state.paused,
      hasExplicitPreference: state.hasExplicitPreference,
      setPaused,
      toggleMotion,
    }),
    [state.paused, state.hasExplicitPreference, setPaused, toggleMotion],
  );

  return (
    <MotionPreferenceContext.Provider value={value}>
      {children}
    </MotionPreferenceContext.Provider>
  );
}

export function useMotionPreference(): MotionPreferenceContextValue {
  return useContext(MotionPreferenceContext);
}
