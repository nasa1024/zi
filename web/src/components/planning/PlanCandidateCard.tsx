import type { JSX } from 'react';
import type { PlanningWindowCandidate } from '../../api/types';

export interface PlanCandidateCardProps {
  candidate: PlanningWindowCandidate;
  index: number;
  recommended: boolean;
  selected?: boolean;
  actionLabel: string;
  onAction: () => void;
  actionDisabled?: boolean;
  actionPressed?: boolean;
}

export default function PlanCandidateCard({
  candidate,
  index,
  recommended,
  selected = false,
  actionLabel,
  onAction,
  actionDisabled = false,
  actionPressed,
}: PlanCandidateCardProps): JSX.Element {
  const classes = [
    recommended ? 'recommended' : '',
    selected ? 'selected' : '',
  ]
    .filter(Boolean)
    .join(' ');

  return (
    <article className={classes || undefined}>
      <div className="plan-window-index">
        <span>路线 {index + 1}</span>
        <div className="plan-window-badges">
          {recommended && <span className="plan-window-badge recommended">智能推荐</span>}
          {selected && <span className="plan-window-badge selected">已选</span>}
        </div>
      </div>
      <h3>{candidate.title || `未来 ${candidate.chapters.length} 章`}</h3>
      {candidate.summary && <p>{candidate.summary}</p>}
      <ol>
        {candidate.chapters.map((chapter) => (
          <li key={chapter.chapter}>
            <b>{chapter.chapter}</b>
            <span>{chapter.title || chapter.goal || '待定'}</span>
          </li>
        ))}
      </ol>
      <button
        type="button"
        className={selected ? 'is-selected' : undefined}
        aria-pressed={actionPressed}
        onClick={onAction}
        disabled={actionDisabled}
      >
        {actionLabel}
      </button>
    </article>
  );
}
