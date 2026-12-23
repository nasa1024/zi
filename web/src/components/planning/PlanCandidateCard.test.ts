import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';
import PlanCandidateCard from './PlanCandidateCard';

describe('PlanCandidateCard', () => {
  it('renders route index, recommended and selected badges, summary, and chapter list', () => {
    const markup = renderToStaticMarkup(
      createElement(PlanCandidateCard, {
        candidate: {
          id: 'opt-2',
          title: '提前揭秘线',
          summary: '在第 5 章提前抛出幕后线索，提高悬疑张力。',
          chapters: [
            { chapter: 5, title: '失名列车', goal: '查明站台来信', status: 'planned', beats: [] },
            { chapter: 6, title: '雾中密谈', goal: '与守阁长老对质', status: 'planned', beats: [] },
          ],
        },
        index: 1,
        recommended: true,
        selected: true,
        actionLabel: '已选此路线',
        actionPressed: true,
        onAction: vi.fn(),
      }),
    );

    expect(markup).toContain('class="recommended selected"');
    expect(markup).toContain('路线 2');
    expect(markup).toContain('智能推荐');
    expect(markup).toContain('已选');
    expect(markup).toContain('提前揭秘线');
    expect(markup).toContain('在第 5 章提前抛出幕后线索，提高悬疑张力。');
    expect(markup).toContain('<b>5</b><span>失名列车</span>');
    expect(markup).toContain('<b>6</b><span>雾中密谈</span>');
    expect(markup).toContain('aria-pressed="true"');
    expect(markup).toContain('已选此路线');
  });

  it('omits aria-pressed and selected markers when used as a direct-approve card', () => {
    const markup = renderToStaticMarkup(
      createElement(PlanCandidateCard, {
        candidate: {
          id: 'opt-1',
          title: '稳健收束线',
          summary: '保持既有节奏。',
          chapters: [{ chapter: 5, title: '', goal: '稳住主角处境', status: 'planned', beats: [] }],
        },
        index: 0,
        recommended: false,
        actionLabel: '采用这条路线',
        onAction: vi.fn(),
      }),
    );

    expect(markup).toContain('路线 1');
    expect(markup).not.toContain('智能推荐');
    expect(markup).not.toContain('aria-pressed');
    expect(markup).toContain('<b>5</b><span>稳住主角处境</span>');
    expect(markup).toContain('采用这条路线');
  });
});
