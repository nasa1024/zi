// Marquee — restores <div class="marquee"> from design-reference.html.
// Two identical repeated spans for the seamless infinite scroll.
// See SHARED CONTRACT.

import { useMotionPreference } from '../hooks/useMotionPreference';

export default function Marquee() {
  const { paused, toggleMotion } = useMotionPreference();

  return (
    <div className="marquee">
      <div className="marquee-track">
        <span>
          确定性一致性 <i className="star">✦</i> 分层记忆召回 <i className="star">✦</i> 双模式治理{' '}
          <i className="star">✦</i> 追更力工艺层 <i className="star">✦</i> 按章节还原状态{' '}
          <i className="star">✦</i> 伏笔必回收 <i className="star">✦</i>
        </span>
        <span aria-hidden="true">
          确定性一致性 <i className="star">✦</i> 分层记忆召回 <i className="star">✦</i> 双模式治理{' '}
          <i className="star">✦</i> 追更力工艺层 <i className="star">✦</i> 按章节还原状态{' '}
          <i className="star">✦</i> 伏笔必回收 <i className="star">✦</i>
        </span>
      </div>
      <button
        type="button"
        className="motion-toggle marquee-toggle"
        aria-pressed={paused}
        onClick={toggleMotion}
      >
        <span className={`motion-toggle-icon${paused ? ' is-play' : ' is-pause'}`} aria-hidden="true" />
        <span>{paused ? '恢复动画' : '暂停动画'}</span>
      </button>
    </div>
  );
}
