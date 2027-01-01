import type { JSX } from 'react';
import type { ChapterDraftRevisionSummary } from '../../api/types';

interface DraftVersionTimelineProps {
  revisions: ChapterDraftRevisionSummary[];
  total: number;
  contentLanguage?: string | null;
  loadingMore?: boolean;
  onInspect: (revision: ChapterDraftRevisionSummary) => void;
  onLoadMore?: () => void;
}

function formatRevisionTime(value: string): string {
  if (!value) return '时间未知';
  const normalized = value.includes('T') ? value : `${value.replace(' ', 'T')}Z`;
  const parsed = new Date(normalized);
  if (Number.isNaN(parsed.getTime())) return value;
  const pad = (n: number): string => String(n).padStart(2, '0');
  return `${parsed.getMonth() + 1}/${parsed.getDate()} ${pad(parsed.getHours())}:${pad(parsed.getMinutes())}`;
}

function formatWordCount(count: number, contentLanguage?: string | null): string {
  if ((contentLanguage ?? 'zh-CN').toLowerCase().startsWith('en')) {
    return `${count} 词`;
  }
  return `${count} 字`;
}

export default function DraftVersionTimeline({
  revisions,
  total,
  contentLanguage,
  loadingMore = false,
  onInspect,
  onLoadMore,
}: DraftVersionTimelineProps): JSX.Element | null {
  if (revisions.length === 0) return null;

  const sorted = revisions.slice().sort((a, b) => b.revision_round - a.revision_round);
  const hasMore = total > revisions.length && onLoadMore != null;

  return (
    <section className="draft-version-panel" aria-labelledby="draft-version-title">
      <div className="inspector-section-head">
        <span>正文修订 · {total} 版</span>
        <h3 id="draft-version-title">草稿历史</h3>
      </div>
      <ol className="draft-version-list">
        {sorted.map((revision) => (
          <li
            className={revision.is_current ? 'current' : 'historical'}
            key={revision.revision_id}
          >
            <span className="draft-version-dot" aria-hidden="true" />
            <div className="draft-version-item-body">
              <div className="draft-version-item-head">
                <b>第 {revision.revision_round} 次修订</b>
                {revision.is_current && (
                  <span className="draft-version-current-badge">当前版本</span>
                )}
              </div>
              <p className="draft-version-meta">
                <span>{formatRevisionTime(revision.created_at)}</span>
                <span>·</span>
                <span>{formatWordCount(revision.word_count, contentLanguage)}</span>
              </p>
              <button
                type="button"
                className="draft-version-action"
                onClick={() => onInspect(revision)}
              >
                {revision.is_current ? '查看正文' : '对比与恢复'}
              </button>
            </div>
          </li>
        ))}
      </ol>
      {hasMore && (
        <button
          type="button"
          className="draft-version-load-more"
          disabled={loadingMore}
          onClick={onLoadMore}
        >
          {loadingMore ? '正在加载更早修订…' : `加载更早修订（已显示 ${revisions.length}/${total}）`}
        </button>
      )}
    </section>
  );
}
