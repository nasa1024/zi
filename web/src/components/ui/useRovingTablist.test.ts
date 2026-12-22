import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';
import { resolveNextTabIndex, useRovingTablist } from './useRovingTablist';

function DemoTabs({ active }: { active: 'manual' | 'generate' }): JSX.Element {
  const { getTabProps, getTabPanelProps } = useRovingTablist({
    items: ['manual', 'generate'] as const,
    activeValue: active,
    onSelect: () => undefined,
    idPrefix: 'demo',
  });

  return createElement(
    'div',
    null,
    createElement(
      'div',
      { role: 'tablist' },
      createElement('button', { type: 'button', ...getTabProps('manual') }, 'Manual'),
      createElement('button', { type: 'button', ...getTabProps('generate') }, 'Generate'),
    ),
    createElement('div', getTabPanelProps('manual'), 'Manual panel'),
    createElement('div', getTabPanelProps('generate'), 'Generate panel'),
  );
}

describe('useRovingTablist', () => {
  it('resolves ArrowRight, ArrowLeft, Home, and End with wrap-around', () => {
    expect(resolveNextTabIndex('ArrowRight', 0, 2)).toBe(1);
    expect(resolveNextTabIndex('ArrowRight', 1, 2)).toBe(0);
    expect(resolveNextTabIndex('ArrowLeft', 0, 2)).toBe(1);
    expect(resolveNextTabIndex('ArrowLeft', 1, 2)).toBe(0);
    expect(resolveNextTabIndex('Home', 1, 2)).toBe(0);
    expect(resolveNextTabIndex('End', 0, 2)).toBe(1);
    expect(resolveNextTabIndex('Enter', 0, 2)).toBeNull();
  });

  it('wires roving tabIndex, aria-selected, aria-controls, and tabpanel linkage', () => {
    const markup = renderToStaticMarkup(createElement(DemoTabs, { active: 'generate' }));

    expect(markup).toContain('id="demo-tab-manual"');
    expect(markup).toContain('aria-controls="demo-panel-manual"');
    expect(markup).toContain('aria-selected="false"');
    expect(markup).toContain('tabindex="-1"');

    expect(markup).toContain('id="demo-tab-generate"');
    expect(markup).toContain('aria-controls="demo-panel-generate"');
    expect(markup).toContain('aria-selected="true"');
    expect(markup).toContain('tabindex="0"');

    expect(markup).toContain('id="demo-panel-manual" role="tabpanel" aria-labelledby="demo-tab-manual"');
    expect(markup).toContain('id="demo-panel-generate" role="tabpanel" aria-labelledby="demo-tab-generate"');
  });
});
