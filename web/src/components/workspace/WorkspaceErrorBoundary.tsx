import { Component } from 'react';
import type { ErrorInfo, ReactNode } from 'react';
import WorkspaceErrorState from './WorkspaceErrorState';

export interface WorkspaceErrorBoundaryProps {
  children: ReactNode;
  resetKey?: string;
  badge?: string;
  title?: string;
  description?: string;
  retryLabel?: string;
  showStudioLink?: boolean;
  onReset?: () => void;
}

export interface WorkspaceErrorBoundaryState {
  hasError: boolean;
}

export default class WorkspaceErrorBoundary extends Component<
  WorkspaceErrorBoundaryProps,
  WorkspaceErrorBoundaryState
> {
  state: WorkspaceErrorBoundaryState = { hasError: false };

  static getDerivedStateFromError(): WorkspaceErrorBoundaryState {
    return { hasError: true };
  }

  componentDidCatch(error: Error, info: ErrorInfo): void {
    console.error('[WorkspaceErrorBoundary]', error, info.componentStack);
  }

  componentDidUpdate(prevProps: WorkspaceErrorBoundaryProps): void {
    if (this.state.hasError && prevProps.resetKey !== this.props.resetKey) {
      this.setState({ hasError: false });
    }
  }

  handleRetry = (): void => {
    this.setState({ hasError: false });
    this.props.onReset?.();
  };

  render(): ReactNode {
    if (this.state.hasError) {
      return (
        <div className="workspace-boundary-shell">
          <WorkspaceErrorState
            badge={this.props.badge ?? '视图异常'}
            title={this.props.title ?? '当前页面暂时出现异常'}
            message={
              this.props.description
              ?? '页面渲染时遇到意外情况。你可以重试当前视图，或返回项目书架继续创作。'
            }
            retryLabel={this.props.retryLabel ?? '重试当前视图'}
            onRetry={this.handleRetry}
            showStudioLink={this.props.showStudioLink ?? true}
          />
        </div>
      );
    }

    return this.props.children;
  }
}
