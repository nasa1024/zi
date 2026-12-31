import { createElement, createRef } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';
import ChapterEditor from '../editor/ChapterEditor';
import AlignmentReportPanel from '../planning/AlignmentReportPanel';
import { ImportManuscriptProgressCard } from '../studio/ImportManuscriptModal';
import ProgressMeter from './ProgressMeter';

describe('ProgressMeter primitive and adoptions', () => {
  it('renders progressbar and meter roles with clamped values, accessible names, and valuetext', () => {
    const progressMarkup = renderToStaticMarkup(
      createElement(ProgressMeter, {
        kind: 'progressbar',
        value: 140,
        min: 0,
        max: 100,
        ariaLabel: '任务进度',
        valueText: '100% 完成',
        className: 'custom-progress',
      }),
    );

    expect(progressMarkup).toContain('role="progressbar"');
    expect(progressMarkup).toContain('aria-label="任务进度"');
    expect(progressMarkup).toContain('aria-valuenow="100"');
    expect(progressMarkup).toContain('aria-valuemin="0"');
    expect(progressMarkup).toContain('aria-valuemax="100"');
    expect(progressMarkup).toContain('aria-valuetext="100% 完成"');
    expect(progressMarkup).toContain('width:100%');
    expect(progressMarkup).toContain('aria-hidden="true"');

    const meterMarkup = renderToStaticMarkup(
      createElement(ProgressMeter, {
        kind: 'meter',
        value: -10,
        min: 0,
        max: 100,
        ariaLabelledBy: 'meter-heading',
        valueText: '偏航程度 0%',
      }),
    );

    expect(meterMarkup).toContain('role="meter"');
    expect(meterMarkup).toContain('aria-labelledby="meter-heading"');
    expect(meterMarkup).toContain('aria-valuenow="0"');
    expect(meterMarkup).toContain('aria-valuetext="偏航程度 0%"');
  });

  it('renders a named progressbar in ImportManuscriptModal progress card', () => {
    const markup = renderToStaticMarkup(
      createElement(ImportManuscriptProgressCard, {
        progressPercent: 67,
        job: {
          job_id: 'job-1',
          project_id: 'proj-1',
          status: 'running',
          chapters_total: 3,
          chapters_done: 2,
          proposals_extracted: 5,
          dedup_dropped: 0,
          candidates_created: 4,
          auto_promoted: 1,
          staged_low: 0,
          queued_review: 3,
          error: null,
          started_at: '2026-12-28T00:00:00Z',
          finished_at: null,
        },
      }),
    );

    expect(markup).toContain('class="nf-import-progress-bar"');
    expect(markup).toContain('role="progressbar"');
    expect(markup).toContain('aria-label="稿件导入进度"');
    expect(markup).toContain('aria-valuenow="67"');
    expect(markup).toContain('aria-valuemin="0"');
    expect(markup).toContain('aria-valuemax="100"');
    expect(markup).toContain('aria-valuetext="2 / 3 章（67%）"');
  });

  it('renders a named progressbar in ChapterEditor generation rail', () => {
    const markup = renderToStaticMarkup(
      createElement(ChapterEditor, {
        chapter: 2,
        title: '雾港来信',
        text: '正文内容',
        textareaRef: createRef<HTMLTextAreaElement>(),
        dirty: false,
        canSave: true,
        saving: false,
        saveMessage: '已保存',
        generating: true,
        generationStages: [{ event: 'stage', stage: 'drafting', status: 'running', detail: {} }],
        contentLanguage: 'zh-CN',
        onChange: () => undefined,
        onSave: () => undefined,
        onGenerate: () => undefined,
      }),
    );

    expect(markup).toContain('class="writing-generation-progress"');
    expect(markup).toContain('role="progressbar"');
    expect(markup).toContain('aria-label="章节生成进度"');
    expect(markup).toContain('aria-valuemin="0"');
    expect(markup).toContain('aria-valuemax="100"');
    expect(markup).toMatch(/aria-valuenow="\d+"/);
    expect(markup).toMatch(/aria-valuetext="[^"]+"/);
  });

  it('renders a named meter with descriptive aria-valuetext in AlignmentReportPanel', () => {
    const markup = renderToStaticMarkup(
      createElement(AlignmentReportPanel, {
        loading: false,
        report: {
          chapter: 2,
          divergence_score: 0.24,
          level: 'minor',
          decision: 'keep',
          goal_score: 0.9,
          beat_score: 0.85,
          arc_score: 0.8,
          volume_score: 0.88,
          reveal_score: 1,
          hard_reveal: false,
          evidence_spans: [],
        },
        onRevise: () => undefined,
        onReplan: () => undefined,
        onKeep: () => undefined,
      }),
    );

    expect(markup).toContain('class="divergence-ruler"');
    expect(markup).toContain('role="meter"');
    expect(markup).toContain('aria-label="偏航程度"');
    expect(markup).toContain('aria-valuenow="24"');
    expect(markup).toContain('aria-valuemin="0"');
    expect(markup).toContain('aria-valuemax="100"');
    expect(markup).toContain('aria-valuetext="偏航程度 24%"');
  });
});
