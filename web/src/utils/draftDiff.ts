export type DiffLineKind = 'equal' | 'removed' | 'added';

export interface DiffLine {
  kind: DiffLineKind;
  text: string;
}

export interface DraftDiffResult {
  lines: DiffLine[];
  addedCount: number;
  removedCount: number;
  unchangedCount: number;
  identical: boolean;
}

const MAX_LCS_CELLS = 400_000;

function splitLines(text: string): string[] {
  if (!text) return [];
  return text.replace(/\r\n?/g, '\n').split('\n');
}

/**
 * Computes a line-level diff from `currentText` (the editor's current draft)
 * to `targetText` (the historical revision being previewed for restore).
 *
 * - `removed`: lines present in the current draft that restoring would remove
 * - `added`: lines present in the target revision that restoring would bring back
 * - `equal`: lines unchanged between both drafts
 */
export function computeDraftLineDiff(
  currentText: string,
  targetText: string,
): DraftDiffResult {
  if (currentText === targetText) {
    const sameLines = splitLines(targetText);
    return {
      lines: sameLines.map((text) => ({ kind: 'equal', text })),
      addedCount: 0,
      removedCount: 0,
      unchangedCount: sameLines.length,
      identical: true,
    };
  }

  const a = splitLines(currentText);
  const b = splitLines(targetText);

  let prefix = 0;
  const minLen = Math.min(a.length, b.length);
  while (prefix < minLen && a[prefix] === b[prefix]) {
    prefix += 1;
  }

  let suffix = 0;
  while (
    suffix < minLen - prefix
    && a[a.length - 1 - suffix] === b[b.length - 1 - suffix]
  ) {
    suffix += 1;
  }

  const aMid = a.slice(prefix, a.length - suffix);
  const bMid = b.slice(prefix, b.length - suffix);

  const midLines: DiffLine[] = [];
  if (aMid.length === 0) {
    for (const line of bMid) midLines.push({ kind: 'added', text: line });
  } else if (bMid.length === 0) {
    for (const line of aMid) midLines.push({ kind: 'removed', text: line });
  } else if (aMid.length * bMid.length > MAX_LCS_CELLS) {
    for (const line of aMid) midLines.push({ kind: 'removed', text: line });
    for (const line of bMid) midLines.push({ kind: 'added', text: line });
  } else {
    const rows = aMid.length;
    const cols = bMid.length;
    const dp = new Uint32Array((rows + 1) * (cols + 1));
    const stride = cols + 1;

    for (let i = rows - 1; i >= 0; i -= 1) {
      for (let j = cols - 1; j >= 0; j -= 1) {
        if (aMid[i] === bMid[j]) {
          dp[i * stride + j] = dp[(i + 1) * stride + (j + 1)] + 1;
        } else {
          const down = dp[(i + 1) * stride + j];
          const right = dp[i * stride + (j + 1)];
          dp[i * stride + j] = down >= right ? down : right;
        }
      }
    }

    let i = 0;
    let j = 0;
    while (i < rows && j < cols) {
      if (aMid[i] === bMid[j]) {
        midLines.push({ kind: 'equal', text: aMid[i] });
        i += 1;
        j += 1;
      } else if (dp[(i + 1) * stride + j] >= dp[i * stride + (j + 1)]) {
        midLines.push({ kind: 'removed', text: aMid[i] });
        i += 1;
      } else {
        midLines.push({ kind: 'added', text: bMid[j] });
        j += 1;
      }
    }
    while (i < rows) {
      midLines.push({ kind: 'removed', text: aMid[i] });
      i += 1;
    }
    while (j < cols) {
      midLines.push({ kind: 'added', text: bMid[j] });
      j += 1;
    }
  }

  const lines: DiffLine[] = [
    ...a.slice(0, prefix).map((text): DiffLine => ({ kind: 'equal', text })),
    ...midLines,
    ...a.slice(a.length - suffix).map((text): DiffLine => ({ kind: 'equal', text })),
  ];

  let addedCount = 0;
  let removedCount = 0;
  let unchangedCount = 0;
  for (const line of lines) {
    if (line.kind === 'added') addedCount += 1;
    else if (line.kind === 'removed') removedCount += 1;
    else unchangedCount += 1;
  }

  return {
    lines,
    addedCount,
    removedCount,
    unchangedCount,
    identical: addedCount === 0 && removedCount === 0,
  };
}
