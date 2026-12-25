import { Link } from 'react-router-dom';
import { useHealth } from '../api/hooks';
import { useMotionPreference } from '../hooks/useMotionPreference';

export interface NavProps {
  onStart: () => void;
}

export default function Nav({ onStart }: NavProps) {
  const { online, version } = useHealth();
  const { paused, toggleMotion } = useMotionPreference();

  let dotColor: string;
  let label: string;
  if (online === null) {
    dotColor = 'var(--ink-soft)';
    label = '连接中…';
  } else if (online) {
    dotColor = 'var(--lime)';
    label = version ? `引擎在线 v${version}` : '引擎在线';
  } else {
    dotColor = 'var(--orange)';
    label = '引擎离线';
  }

  return (
    <nav className="nav">
      <div className="wrap nav-in">
        <a href="#top" className="brand">
          <span className="spark">
            <svg width="18" height="18" viewBox="0 0 24 24" fill="none" aria-hidden="true" focusable="false">
              <path
                d="M12 2l2.4 6.6L21 11l-6.6 2.4L12 20l-2.4-6.6L3 11l6.6-2.4L12 2z"
                fill="#FBF1E3"
                stroke="#181624"
                strokeWidth="1.5"
                strokeLinejoin="round"
              />
            </svg>
          </span>
          zi
        </a>
        <div className="nav-links">
          <a href="#saga">情绪滑梯</a>
          <a href="#pillars">三大支柱</a>
          <a href="#pipeline">写作流水线</a>
          <a href="#genres">题材覆盖</a>
          <Link to="/studio">工作台</Link>
          <a href="#docs">文档</a>
        </div>
        <div className="nav-actions">
          <div className="hero-tag nav-status" style={{ marginBottom: 0 }}>
            <span className="dot" style={{ background: dotColor }} />
            {label}
          </div>
          <button
            type="button"
            className="motion-toggle"
            aria-pressed={paused}
            onClick={toggleMotion}
          >
            <span className={`motion-toggle-icon${paused ? ' is-play' : ' is-pause'}`} aria-hidden="true" />
            <span>{paused ? '恢复动画' : '暂停动画'}</span>
          </button>
          <button
            type="button"
            className="btn nav-cta pink"
            onClick={onStart}
          >
            开始创作 →
          </button>
          <Link to="/studio" className="burger" aria-label="进入工作台">
            ☰
          </Link>
        </div>
      </div>
    </nav>
  );
}
