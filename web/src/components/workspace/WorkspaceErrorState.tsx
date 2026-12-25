import type { JSX } from 'react';
import { Link } from 'react-router-dom';

export interface WorkspaceErrorStateProps {
  badge?: string;
  title?: string;
  message: string;
  retryLabel?: string;
  retrying?: boolean;
  onRetry?: () => void;
  showStudioLink?: boolean;
  studioLinkLabel?: string;
}

export default function WorkspaceErrorState({
  badge = '加载失败',
  title = '页面暂时无法加载',
  message,
  retryLabel = '重新加载',
  retrying = false,
  onRetry,
  showStudioLink = false,
  studioLinkLabel = '返回项目书架',
}: WorkspaceErrorStateProps): JSX.Element {
  return (
    <section className="workspace-error-state" role="alert">
      <span className="workspace-error-badge">{badge}</span>
      <h2>{title}</h2>
      <p>{message}</p>
      <div className="workspace-error-actions">
        {onRetry && (
          <button
            type="button"
            className="workspace-error-btn"
            onClick={onRetry}
            disabled={retrying}
          >
            {retrying ? '正在重试…' : retryLabel}
          </button>
        )}
        {showStudioLink && (
          <Link className="workspace-error-btn ghost" to="/studio">
            {studioLinkLabel}
          </Link>
        )}
      </div>
    </section>
  );
}
