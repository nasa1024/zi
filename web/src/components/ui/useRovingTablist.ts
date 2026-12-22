import { useCallback, useRef } from 'react';
import type { KeyboardEvent } from 'react';

export interface UseRovingTablistOptions<T extends string> {
  items: readonly T[];
  activeValue: T;
  onSelect: (value: T) => void;
  idPrefix: string;
  disabled?: boolean;
}

export interface RovingTabProps {
  id: string;
  role: 'tab';
  'aria-selected': boolean;
  'aria-controls': string;
  tabIndex: 0 | -1;
  ref: (node: HTMLButtonElement | null) => void;
  onKeyDown: (event: KeyboardEvent<HTMLButtonElement>) => void;
}

export interface RovingTabPanelProps {
  id: string;
  role: 'tabpanel';
  'aria-labelledby': string;
}

export interface UseRovingTablistResult<T extends string> {
  getTabProps: (value: T) => RovingTabProps;
  getTabPanelProps: (value: T) => RovingTabPanelProps;
  focusTab: (value: T) => void;
}

export function resolveNextTabIndex(
  key: string,
  currentIndex: number,
  length: number,
): number | null {
  if (length <= 0 || currentIndex < 0 || currentIndex >= length) return null;
  switch (key) {
    case 'ArrowRight':
      return (currentIndex + 1) % length;
    case 'ArrowLeft':
      return (currentIndex - 1 + length) % length;
    case 'Home':
      return 0;
    case 'End':
      return length - 1;
    default:
      return null;
  }
}

export function useRovingTablist<T extends string>({
  items,
  activeValue,
  onSelect,
  idPrefix,
  disabled = false,
}: UseRovingTablistOptions<T>): UseRovingTablistResult<T> {
  const tabNodesRef = useRef<Map<T, HTMLButtonElement>>(new Map());

  const focusTab = useCallback((value: T): void => {
    tabNodesRef.current.get(value)?.focus();
  }, []);

  const getTabProps = useCallback((value: T): RovingTabProps => {
    const selected = activeValue === value;
    return {
      id: `${idPrefix}-tab-${value}`,
      role: 'tab',
      'aria-selected': selected,
      'aria-controls': `${idPrefix}-panel-${value}`,
      tabIndex: selected ? 0 : -1,
      ref: (node: HTMLButtonElement | null) => {
        if (node) {
          tabNodesRef.current.set(value, node);
        } else {
          tabNodesRef.current.delete(value);
        }
      },
      onKeyDown: (event: KeyboardEvent<HTMLButtonElement>) => {
        if (disabled) return;
        const currentIndex = items.indexOf(value);
        const nextIndex = resolveNextTabIndex(event.key, currentIndex, items.length);
        if (nextIndex === null) return;
        event.preventDefault();
        const nextValue = items[nextIndex];
        onSelect(nextValue);
        tabNodesRef.current.get(nextValue)?.focus();
      },
    };
  }, [activeValue, disabled, idPrefix, items, onSelect]);

  const getTabPanelProps = useCallback((value: T): RovingTabPanelProps => ({
    id: `${idPrefix}-panel-${value}`,
    role: 'tabpanel',
    'aria-labelledby': `${idPrefix}-tab-${value}`,
  }), [idPrefix]);

  return {
    getTabProps,
    getTabPanelProps,
    focusTab,
  };
}
