import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';
import FormField from './FormField';

describe('FormField', () => {
  it('binds label htmlFor to the rendered control id via useId()', () => {
    const markup = renderToStaticMarkup(
      createElement(FormField, {
        label: '🎯 本卷目标',
        full: true,
        children: (id: string) => createElement('input', { id, className: 'nf-input' }),
      }),
    );

    const forMatch = markup.match(/<label[^>]*for="([^"]+)"/);
    const idMatch = markup.match(/<input[^>]*id="([^"]+)"/);
    expect(forMatch?.[1]).toBeTruthy();
    expect(idMatch?.[1]).toBe(forMatch?.[1]);
    expect(markup).toContain('class="nf-field full"');
    expect(markup).toContain('🎯 本卷目标');
  });

  it('supports explicit id and required indicator', () => {
    const markup = renderToStaticMarkup(
      createElement(FormField, {
        id: 'custom-volume-title',
        label: '卷名',
        required: true,
        children: (id: string) => createElement('input', { id, className: 'nf-input' }),
      }),
    );

    expect(markup).toContain('for="custom-volume-title"');
    expect(markup).toContain('id="custom-volume-title"');
    expect(markup).toContain('<span class="req">*</span>');
  });
});
