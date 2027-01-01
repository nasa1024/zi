import type { PassageAction } from '../../api/types';

export const PASSAGE_MAX_SELECTED_CHARS = 4000;
export const PASSAGE_MAX_CONTEXT_CHARS = 1500;
export const PASSAGE_MAX_INSTRUCTION_CHARS = 1000;

export interface TextSelectionSpan {
  start: number;
  end: number;
  text: string;
}

export interface PassageSelectionSnapshot {
  start: number;
  end: number;
  selectedText: string;
  fullText: string;
  action: PassageAction;
  instruction: string;
}

export interface PassageUndoSnapshot {
  previousText: string;
  acceptedText: string;
  previousSelectionStart: number;
  previousSelectionEnd: number;
  action: PassageAction;
}

export interface UndoKeyEventLike {
  ctrlKey: boolean;
  metaKey: boolean;
  shiftKey: boolean;
  altKey?: boolean;
  key: string;
}

export interface ExtractedPassageContext {
  selectedText: string;
  prefixContext: string;
  suffixContext: string;
}

export interface DiffSegment {
  type: 'equal' | 'removed' | 'added';
  text: string;
}

export function readTextareaSelection(
  textarea: Pick<HTMLTextAreaElement, 'selectionStart' | 'selectionEnd' | 'value'>,
): TextSelectionSpan {
  const value = textarea.value ?? '';
  const rawStart = typeof textarea.selectionStart === 'number' ? textarea.selectionStart : 0;
  const rawEnd = typeof textarea.selectionEnd === 'number' ? textarea.selectionEnd : rawStart;
  const start = Math.max(0, Math.min(rawStart, value.length));
  const end = Math.max(start, Math.min(rawEnd, value.length));
  return {
    start,
    end,
    text: value.slice(start, end),
  };
}

export function hasActionableSelection(span: TextSelectionSpan | null): boolean {
  if (!span) return false;
  return span.end > span.start && span.text.trim().length > 0;
}

export function extractSelectionContext(
  fullText: string,
  start: number,
  end: number,
  maxContextChars: number = PASSAGE_MAX_CONTEXT_CHARS,
): ExtractedPassageContext {
  const clampedStart = Math.max(0, Math.min(start, fullText.length));
  const clampedEnd = Math.max(clampedStart, Math.min(end, fullText.length));
  const selectedText = fullText.slice(clampedStart, clampedEnd);
  const prefixContext = fullText.slice(Math.max(0, clampedStart - maxContextChars), clampedStart);
  const suffixContext = fullText.slice(clampedEnd, Math.min(fullText.length, clampedEnd + maxContextChars));
  return { selectedText, prefixContext, suffixContext };
}

/**
 * Detects whether the chapter text changed after a passage request started,
 * which invalidates the captured character offsets.
 */
export function isSelectionStale(
  currentText: string,
  snapshot: Pick<PassageSelectionSnapshot, 'start' | 'end' | 'selectedText' | 'fullText'> | null,
): boolean {
  if (!snapshot) return false;
  if (currentText !== snapshot.fullText) return true;
  if (currentText.slice(snapshot.start, snapshot.end) !== snapshot.selectedText) return true;
  return false;
}

/**
 * Splices an accepted passage revision or continuation into the chapter draft.
 * - For rewrite / expand / shorten: replaces [start, end) with replacement.
 * - For continue: inserts replacement at end (at cursor when collapsed, or right
 *   after the highlighted span when text was selected).
 */
export function splicePassageReplacement(
  fullText: string,
  start: number,
  end: number,
  replacement: string,
  action: PassageAction,
): { nextText: string; nextCursorStart: number; nextCursorEnd: number } {
  const clampedStart = Math.max(0, Math.min(start, fullText.length));
  const clampedEnd = Math.max(clampedStart, Math.min(end, fullText.length));

  if (action === 'continue') {
    const nextText = fullText.slice(0, clampedEnd) + replacement + fullText.slice(clampedEnd);
    return {
      nextText,
      nextCursorStart: clampedEnd,
      nextCursorEnd: clampedEnd + replacement.length,
    };
  }

  const nextText = fullText.slice(0, clampedStart) + replacement + fullText.slice(clampedEnd);
  return {
    nextText,
    nextCursorStart: clampedStart,
    nextCursorEnd: clampedStart + replacement.length,
  };
}

/**
 * Computes a lightweight inline diff by isolating common prefix and suffix
 * around the changed middle span. Fast and deterministic for prose passages.
 */
export function computeInlineDiff(original: string, proposed: string): DiffSegment[] {
  if (original === proposed) {
    return original ? [{ type: 'equal', text: original }] : [];
  }
  if (!original) {
    return proposed ? [{ type: 'added', text: proposed }] : [];
  }
  if (!proposed) {
    return [{ type: 'removed', text: original }];
  }

  let prefixLen = 0;
  const maxPrefix = Math.min(original.length, proposed.length);
  while (prefixLen < maxPrefix && original[prefixLen] === proposed[prefixLen]) {
    prefixLen += 1;
  }

  let suffixLen = 0;
  const maxSuffix = Math.min(original.length - prefixLen, proposed.length - prefixLen);
  while (
    suffixLen < maxSuffix
    && original[original.length - 1 - suffixLen] === proposed[proposed.length - 1 - suffixLen]
  ) {
    suffixLen += 1;
  }

  const segments: DiffSegment[] = [];
  if (prefixLen > 0) {
    segments.push({ type: 'equal', text: original.slice(0, prefixLen) });
  }
  const removedMid = original.slice(prefixLen, original.length - suffixLen);
  if (removedMid) {
    segments.push({ type: 'removed', text: removedMid });
  }
  const addedMid = proposed.slice(prefixLen, proposed.length - suffixLen);
  if (addedMid) {
    segments.push({ type: 'added', text: addedMid });
  }
  if (suffixLen > 0) {
    segments.push({ type: 'equal', text: original.slice(original.length - suffixLen) });
  }
  return segments;
}

/**
 * Captures the pre-accept chapter text and original selection span so authors
 * can reliably undo an accepted passage rewrite even after autosave runs.
 */
export function createPassageUndoSnapshot(
  previousText: string,
  acceptedText: string,
  snapshot: Pick<PassageSelectionSnapshot, 'start' | 'end' | 'action'>,
): PassageUndoSnapshot {
  const clampedStart = Math.max(0, Math.min(snapshot.start, previousText.length));
  const clampedEnd = Math.max(clampedStart, Math.min(snapshot.end, previousText.length));
  return {
    previousText,
    acceptedText,
    previousSelectionStart: clampedStart,
    previousSelectionEnd: clampedEnd,
    action: snapshot.action,
  };
}

/**
 * Returns true only while the editor text still matches the accepted rewrite
 * text, ensuring manual edits invalidate the one-step rewrite undo snapshot.
 */
export function isPassageUndoValid(
  currentText: string,
  undoSnapshot: PassageUndoSnapshot | null,
): undoSnapshot is PassageUndoSnapshot {
  return undoSnapshot != null && currentText === undoSnapshot.acceptedText;
}

/**
 * Detects Ctrl+Z / Cmd+Z (without Shift or Alt) for one-step rewrite undo.
 */
export function isUndoKeyShortcut(event: UndoKeyEventLike): boolean {
  return (
    (event.metaKey || event.ctrlKey)
    && !event.shiftKey
    && !event.altKey
    && event.key.toLowerCase() === 'z'
  );
}
