// React hooks over the zi API client. See SHARED CONTRACT.

import { useCallback, useEffect, useState } from 'react';
import { ApiError, api } from './client';
import type { ProjectResponse } from './types';
import { userFacingError } from '../utils/uiText';

export interface UseHealthResult {
  online: boolean | null;
  version: string | null;
  loading: boolean;
  refetch: () => void;
}

// Fetches /health once on mount. online=null while loading; catch → false.
export function useHealth(): UseHealthResult {
  const [online, setOnline] = useState<boolean | null>(null);
  const [version, setVersion] = useState<string | null>(null);
  const [loading, setLoading] = useState<boolean>(true);

  const refetch = useCallback(() => {
    let cancelled = false;
    setLoading(true);
    setOnline(null);
    api
      .health()
      .then((res) => {
        if (cancelled) return;
        setOnline(true);
        setVersion(res.version);
      })
      .catch(() => {
        if (cancelled) return;
        setOnline(false);
        setVersion(null);
      })
      .finally(() => {
        if (cancelled) return;
        setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    const cancel = refetch();
    return cancel;
  }, [refetch]);

  return { online, version, loading, refetch };
}

export interface UseProjectsOptions {
  includeArchived?: boolean;
}

export interface UseProjectsResult {
  projects: ProjectResponse[];
  loading: boolean;
  error: string | null;
  refetch: () => void;
  // 乐观注入一个刚创建的项目，避免“创建成功→列表未刷新→空态闪烁”。
  // 已存在同 id 则替换，否则追加。后续 refetch 会与后端对账。
  addProject: (p: ProjectResponse) => void;
}

export type ProjectErrorKind = 'not_found' | 'load_error';

export interface ClassifiedProjectError {
  kind: ProjectErrorKind;
  message: string;
}

export function classifyProjectError(err: unknown): ClassifiedProjectError {
  if (err instanceof ApiError && err.status === 404) {
    return {
      kind: 'not_found',
      message: '没有找到这本书，请返回书架重新选择。',
    };
  }
  return {
    kind: 'load_error',
    message: userFacingError(err, '作品加载失败，请稍后重试。'),
  };
}

export interface UseProjectResult {
  project: ProjectResponse | null;
  loading: boolean;
  error: string | null;
  errorKind: ProjectErrorKind | null;
  refetch: () => void;
}

// A routed workspace resolves only the project named in the URL. Listing the
// whole registry is reserved for /studio, so a large shelf cannot block a
// deep link to one manuscript.
export function useProject(projectId: string): UseProjectResult {
  const [project, setProject] = useState<ProjectResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [errorKind, setErrorKind] = useState<ProjectErrorKind | null>(null);

  const refetch = useCallback(() => {
    let cancelled = false;
    setLoading(true);
    api
      .getProject(projectId)
      .then((response) => {
        if (cancelled) return;
        setProject(response);
        setError(null);
        setErrorKind(null);
      })
      .catch((err: unknown) => {
        if (cancelled) return;
        const classified = classifyProjectError(err);
        setProject(null);
        setError(classified.message);
        setErrorKind(classified.kind);
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => { cancelled = true; };
  }, [projectId]);

  useEffect(() => {
    setProject(null);
    setError(null);
    setErrorKind(null);
    const cancel = refetch();
    return cancel;
  }, [projectId, refetch]);

  return { project, loading, error, errorKind, refetch };
}

export function useProjects(options?: UseProjectsOptions): UseProjectsResult {
  const includeArchived = Boolean(options?.includeArchived);
  const [projects, setProjects] = useState<ProjectResponse[]>([]);
  const [loading, setLoading] = useState<boolean>(true);
  const [error, setError] = useState<string | null>(null);

  const addProject = useCallback((p: ProjectResponse) => {
    setProjects((prev) => {
      const idx = prev.findIndex((x) => x.project_id === p.project_id);
      if (idx === -1) return [...prev, p];
      const next = prev.slice();
      next[idx] = p;
      return next;
    });
  }, []);

  const refetch = useCallback(() => {
    let cancelled = false;
    setLoading(true);
    setError(null);
    (includeArchived ? api.listProjects({ includeArchived: true }) : api.listProjects())
      .then((res) => {
        if (cancelled) return;
        setProjects(res);
      })
      .catch((err: unknown) => {
        if (cancelled) return;
        setError(userFacingError(err, '作品列表加载失败，请稍后重试。'));
      })
      .finally(() => {
        if (cancelled) return;
        setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [includeArchived]);

  useEffect(() => {
    const cancel = refetch();
    return cancel;
  }, [refetch]);

  return { projects, loading, error, refetch, addProject };
}
