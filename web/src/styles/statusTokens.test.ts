import { describe, expect, it } from 'vitest';

interface NodeFsModule {
  readFileSync(path: URL, encoding: 'utf8'): string;
}

const nodeFsSpecifier = 'node:fs';
const nodeFs = (await import(/* @vite-ignore */ nodeFsSpecifier)) as unknown as NodeFsModule;

function readCssFile(relativePath: string): string {
  return nodeFs.readFileSync(new URL(relativePath, import.meta.url), 'utf8');
}

const globalCss = readCssFile('./global.css');
const referenceWorkbenchCss = readCssFile('./reference-workbench.css');
const workspaceCss = readCssFile('./workspace.css');
const writingRedesignCss = readCssFile('./writing-redesign.css');

function stripComments(css: string): string {
  return css.replace(/\/\*[\s\S]*?\*\//g, '');
}

function parseRootTokens(css: string): Map<string, string> {
  const cleaned = stripComments(css);
  const rootMatch = cleaned.match(/:root\s*\{([\s\S]*?)\}/);
  if (!rootMatch) {
    throw new Error('Could not locate :root block in global.css');
  }

  const tokens = new Map<string, string>();
  const propRe = /(--[a-zA-Z0-9-]+)\s*:\s*([^;]+);/g;
  for (const match of rootMatch[1].matchAll(propRe)) {
    tokens.set(match[1].trim(), match[2].trim());
  }
  return tokens;
}

function resolveColorToken(
  tokenName: string,
  tokens: Map<string, string>,
  seen = new Set<string>(),
): string {
  if (seen.has(tokenName)) {
    throw new Error(`Circular CSS custom property reference: ${tokenName}`);
  }
  const raw = tokens.get(tokenName);
  if (!raw) {
    throw new Error(`Undefined CSS custom property: ${tokenName}`);
  }
  const varMatch = raw.match(/^var\(\s*(--[a-zA-Z0-9-]+)\s*\)$/);
  if (varMatch) {
    const nextSeen = new Set(seen);
    nextSeen.add(tokenName);
    return resolveColorToken(varMatch[1], tokens, nextSeen);
  }
  return raw;
}

function parseHexColor(hex: string): [number, number, number] {
  const normalized = hex.trim().replace(/^#/, '');
  if (!/^[0-9a-fA-F]{6}$/.test(normalized)) {
    throw new Error(`Expected 6-digit hex color, got "${hex}"`);
  }
  return [
    Number.parseInt(normalized.slice(0, 2), 16),
    Number.parseInt(normalized.slice(2, 4), 16),
    Number.parseInt(normalized.slice(4, 6), 16),
  ];
}

function relativeLuminance(hex: string): number {
  const [r, g, b] = parseHexColor(hex).map((channel) => {
    const srgb = channel / 255;
    return srgb <= 0.04045 ? srgb / 12.92 : ((srgb + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

function contrastRatio(colorA: string, colorB: string): number {
  const lumA = relativeLuminance(colorA);
  const lumB = relativeLuminance(colorB);
  const lighter = Math.max(lumA, lumB);
  const darker = Math.min(lumA, lumB);
  return (lighter + 0.05) / (darker + 0.05);
}

describe('Semantic status tokens in global.css (WCAG 2.2 SC 1.4.3 / G18)', () => {
  const tokens = parseRootTokens(globalCss);

  it('defines all five paired semantic status tokens with >= 4.5:1 contrast', () => {
    const bgNames = [...tokens.keys()].filter((k) => /^--status-[a-z0-9-]+-bg$/.test(k));
    const fgNames = [...tokens.keys()].filter((k) => /^--status-[a-z0-9-]+-fg$/.test(k));

    const semanticNames = bgNames
      .map((name) => name.slice('--status-'.length, -'-bg'.length))
      .sort();

    expect(semanticNames).toEqual(['danger', 'info', 'neutral', 'success', 'warning']);
    expect(fgNames.map((name) => name.slice('--status-'.length, -'-fg'.length)).sort()).toEqual(
      semanticNames,
    );

    for (const semantic of semanticNames) {
      const bgHex = resolveColorToken(`--status-${semantic}-bg`, tokens);
      const fgHex = resolveColorToken(`--status-${semantic}-fg`, tokens);
      const ratio = contrastRatio(bgHex, fgHex);

      expect(
        ratio,
        `--status-${semantic} (${fgHex} on ${bgHex}) contrast ${ratio.toFixed(2)}:1 must be >= 4.5:1`,
      ).toBeGreaterThanOrEqual(4.5);
    }
  });

  it('explicitly pairs background and color on every .status-chip modifier (preventing WCAG F24)', () => {
    const cleaned = stripComments(globalCss);
    for (const semantic of ['success', 'warning', 'danger', 'info', 'neutral']) {
      const ruleRe = new RegExp(
        `\\.status-chip\\.is-${semantic}\\s*\\{([^}]*)\\}`,
      );
      const match = cleaned.match(ruleRe);
      expect(match, `Missing .status-chip.is-${semantic} rule in global.css`).not.toBeNull();
      const body = match![1];
      expect(body).toMatch(new RegExp(`background\\s*:\\s*var\\(--status-${semantic}-bg\\)`));
      expect(body).toMatch(new RegExp(`color\\s*:\\s*var\\(--status-${semantic}-fg\\)`));
    }
  });

  it('uses --status-danger-bg and --status-danger-fg across all three error badge stylesheets', () => {
    const targets: Array<{ file: string; css: string; selector: RegExp }> = [
      {
        file: 'reference-workbench.css',
        css: referenceWorkbenchCss,
        selector: /\.rw-status\.failed\s*\{([^}]*)\}/,
      },
      {
        file: 'workspace.css',
        css: workspaceCss,
        selector: /\.nf-import-status-badge\.status-error\s*\{([^}]*)\}/,
      },
      {
        file: 'writing-redesign.css',
        css: writingRedesignCss,
        selector: /\.writing-draft-state\.is-conflict\s*\{([^}]*)\}/,
      },
    ];

    for (const { file, css, selector } of targets) {
      const cleaned = stripComments(css);
      const match = cleaned.match(selector);
      expect(match, `Missing target rule in ${file}`).not.toBeNull();
      expect(match![1]).toMatch(/background\s*:\s*var\(--status-danger-bg\)/);
      expect(match![1]).toMatch(/color\s*:\s*var\(--status-danger-fg\)/);
    }
  });
});
