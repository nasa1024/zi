import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';
import SkipLink from './SkipLink';

describe('SkipLink', () => {
  it('renders a skip link targeting #main-content by default', () => {
    const markup = renderToStaticMarkup(createElement(SkipLink));
    expect(markup).toBe('<a href="#main-content" class="skip-link">跳到正文</a>');
  });

  it('supports custom targetId and label props', () => {
    const markup = renderToStaticMarkup(
      createElement(SkipLink, { targetId: 'editor-body', label: '跳到编辑器' }),
    );
    expect(markup).toBe('<a href="#editor-body" class="skip-link">跳到编辑器</a>');
  });
});
