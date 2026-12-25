import type { JSX } from 'react';

export interface RootErrorFallbackProps {
  onReload?: () => void;
}

export default function RootErrorFallback({ onReload }: RootErrorFallbackProps): JSX.Element {
  const handleReload = (): void => {
    if (onReload) {
      onReload();
      return;
    }
    window.location.reload();
  };

  return (
    <main className="root-error-fallback" role="alert">
      <div className="workspace-error-state">
        <span className="workspace-error-badge">页面异常</span>
        <h1>应用暂时遇到一点问题</h1>
        <p>页面渲染时发生意外中断。你可以重新加载当前页面，或返回项目书架继续创作。</p>
        <div className="workspace-error-actions">
          <button
            type="button"
            className="workspace-error-btn"
            onClick={handleReload}
          >
            重新加载页面
          </button>
          <a className="workspace-error-btn ghost" href="/studio">
            返回项目书架
          </a>
        </div>
      </div>
    </main>
  );
}
