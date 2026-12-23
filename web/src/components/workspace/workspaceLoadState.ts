export type WorkspaceViewState = 'loading' | 'error' | 'ready';

export interface WorkspaceLoadStateInput {
  loading: boolean;
  hasLoaded: boolean;
  loadError: string | null;
}

/**
 * Gates initial workspace page rendering so a failed first load never falls
 * through to empty-success copy, zeroed metrics, or a locked blank editor.
 * Once a load error is visible, retries keep the error recovery panel mounted
 * with its retry button disabled until the reload settles.
 */
export function resolveWorkspaceViewState({
  loading,
  hasLoaded,
  loadError,
}: WorkspaceLoadStateInput): WorkspaceViewState {
  if (!hasLoaded && loadError) return 'error';
  if (loading && !hasLoaded) return 'loading';
  return 'ready';
}
