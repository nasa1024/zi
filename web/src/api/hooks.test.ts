import { describe, expect, it } from 'vitest';
import { ApiError } from './client';
import { classifyProjectError } from './hooks';

describe('classifyProjectError', () => {
  it('classifies 404 ApiError as not_found with plain Chinese copy', () => {
    const result = classifyProjectError(new ApiError('Not Found /v1/projects/p1', 404));

    expect(result.kind).toBe('not_found');
    expect(result.message).toBe('没有找到这本书，请返回书架重新选择。');
    expect(result.message).not.toMatch(/404|\/v1\//);
  });

  it('classifies 5xx ApiError as load_error with localized message', () => {
    const result = classifyProjectError(new ApiError('HTTP 500 internal_error', 500));

    expect(result.kind).toBe('load_error');
    expect(result.message).toBe('服务暂时开小差，请稍后再试。');
    expect(result.message).not.toMatch(/500|internal_error/);
  });

  it('classifies network failures as load_error', () => {
    const result = classifyProjectError(new TypeError('Failed to fetch'));

    expect(result.kind).toBe('load_error');
    expect(result.message).toBe('网络连接失败，请检查服务状态后重试。');
  });

  it('falls back to a safe Chinese message for unknown errors', () => {
    const result = classifyProjectError(new Error('unexpected_boom'));

    expect(result.kind).toBe('load_error');
    expect(result.message).toBe('作品加载失败，请稍后重试。');
  });
});
