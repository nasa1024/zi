import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { FormEvent, JSX } from 'react';
import { ApiError, api } from '../../api/client';
import type {
  DraftReplaceResponse,
  DraftSearchMatch,
  DraftSearchResponse,
} from '../../api/types';
import { userFacingError } from '../../utils/uiText';
import AccessibleModal, {
  AccessibleModalDescription,
  AccessibleModalTitle,
} from '../ui/AccessibleModal';

export interface ManuscriptMatchTarget {
  chapter: number;
  startOffset: number;
  endOffset: number;
  lineNo: number;
}

export interface ManuscriptSearchModalProps {
  projectId: string;
  open: boolean;
  currentChapter: number;
  currentChapterDirty: boolean;
  initialQuery?: string;
  onClose: () => void;
  onJumpToMatch: (target: ManuscriptMatchTarget) => void;
  onSaveCurrentChapter: () => Promise<boolean>;
  onReplaceCompleted: (result: DraftReplaceResponse) => Promise<void> | void;
}

function parseOptionalChapter(raw: string): number | null {
  const trimmed = raw.trim();
  if (!trimmed) return null;
  const parsed = Number.parseInt(trimmed, 10);
  if (!Number.isFinite(parsed) || parsed < 1) return null;
  return parsed;
}

function renderHighlightedSnippet(match: DraftSearchMatch): JSX.Element {
  const start = Math.max(0, Math.min(match.snippet_match_start, match.snippet.length));
  const end = Math.max(start, Math.min(match.snippet_match_end, match.snippet.length));
  const before = match.snippet.slice(0, start);
  const hit = match.snippet.slice(start, end);
  const after = match.snippet.slice(end);
  return (
    <span className="manuscript-search-snippet">
      {before}
      <mark>{hit}</mark>
      {after}
    </span>
  );
}

function formatConflictError(error: unknown): string {
  if (error instanceof ApiError && error.status === 409) {
    const details = error.details ?? {};
    if (error.code === 'revision_conflict') {
      const conflicts = Array.isArray(details.conflicts)
        ? details.conflicts
        : [];
      const chapters = conflicts
        .map((item) => {
          if (item && typeof item === 'object' && 'chapter' in item) {
            const ch = (item as { chapter?: unknown }).chapter;
            return typeof ch === 'number' ? `第 ${ch} 章` : null;
          }
          return null;
        })
        .filter((v): v is string => v != null);
      if (chapters.length > 0) {
        return `版本冲突：${chapters.join('、')}已在服务端更新。请点击「预览替换」刷新最新修订后再提交。`;
      }
      if (typeof details.chapter === 'number') {
        return `版本冲突：第 ${details.chapter} 章已在服务端更新。请重新预览后再提交。`;
      }
    }
    if (error.message) {
      return error.message;
    }
  }
  return userFacingError(error, '操作失败，请稍后重试。');
}

export default function ManuscriptSearchModal({
  projectId,
  open,
  currentChapter,
  currentChapterDirty,
  initialQuery = '',
  onClose,
  onJumpToMatch,
  onSaveCurrentChapter,
  onReplaceCompleted,
}: ManuscriptSearchModalProps): JSX.Element {
  const [query, setQuery] = useState(initialQuery);
  const [replacement, setReplacement] = useState('');
  const [caseSensitive, setCaseSensitive] = useState(false);
  const [wholeWord, setWholeWord] = useState(false);
  const [chapterFromRaw, setChapterFromRaw] = useState('');
  const [chapterToRaw, setChapterToRaw] = useState('');
  const [excludeCurrentChapter, setExcludeCurrentChapter] = useState(false);

  const [activeTab, setActiveTab] = useState<'search' | 'preview'>('search');
  const [searchResult, setSearchResult] = useState<DraftSearchResponse | null>(null);
  const [previewResult, setPreviewResult] = useState<DraftReplaceResponse | null>(null);
  const [commitResult, setCommitResult] = useState<DraftReplaceResponse | null>(null);

  const [searching, setSearching] = useState(false);
  const [previewing, setPreviewing] = useState(false);
  const [committing, setCommitting] = useState(false);
  const [savingDirty, setSavingDirty] = useState(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);

  const searchInputRef = useRef<HTMLInputElement | null>(null);

  const busy = searching || previewing || committing || savingDirty;

  // Reset transient state when opening with a new initialQuery
  useEffect(() => {
    if (!open) return;
    setErrorMessage(null);
    setCommitResult(null);
    if (initialQuery && initialQuery.trim()) {
      setQuery(initialQuery.trim());
    }
  }, [open, initialQuery]);

  // Invalidate preview whenever replacement parameters change so commit always matches preview
  const invalidatePreview = useCallback(() => {
    setPreviewResult(null);
    setCommitResult(null);
    setErrorMessage(null);
  }, []);

  const chapterFrom = useMemo(() => parseOptionalChapter(chapterFromRaw), [chapterFromRaw]);
  const chapterTo = useMemo(() => parseOptionalChapter(chapterToRaw), [chapterToRaw]);

  const rangeInvalid = chapterFrom != null && chapterTo != null && chapterFrom > chapterTo;
  const queryValid = query.length >= 1 && query.length <= 500;

  const previewIncludesDirtyCurrent = Boolean(
    currentChapterDirty
    && previewResult
    && previewResult.chapters.some((ch) => ch.chapter === currentChapter),
  );

  const canConfirmReplace = Boolean(
    previewResult
    && previewResult.dry_run
    && previewResult.affected_chapters > 0
    && !previewIncludesDirtyCurrent
    && !busy
    && !rangeInvalid,
  );

  const runSearch = useCallback(async () => {
    if (!queryValid || rangeInvalid || busy) return;
    setSearching(true);
    setErrorMessage(null);
    setCommitResult(null);
    try {
      const res = await api.searchDrafts(projectId, query, {
        case_sensitive: caseSensitive,
        whole_word: wholeWord,
        chapter_from: chapterFrom,
        chapter_to: chapterTo,
        limit: 100,
        offset: 0,
      });
      setSearchResult(res);
      setActiveTab('search');
    } catch (error: unknown) {
      setErrorMessage(userFacingError(error, '全文查找失败，请稍后重试。'));
    } finally {
      setSearching(false);
    }
  }, [busy, caseSensitive, chapterFrom, chapterTo, projectId, query, queryValid, rangeInvalid, wholeWord]);

  const runPreview = useCallback(async () => {
    if (!queryValid || rangeInvalid || busy) return;
    setPreviewing(true);
    setErrorMessage(null);
    setCommitResult(null);
    try {
      const res = await api.replaceDrafts(projectId, {
        query,
        replacement,
        case_sensitive: caseSensitive,
        whole_word: wholeWord,
        chapter_from: chapterFrom,
        chapter_to: chapterTo,
        exclude_chapters: excludeCurrentChapter ? [currentChapter] : undefined,
        dry_run: true,
        max_snippets_per_chapter: 5,
        max_total_snippets: 50,
      });
      setPreviewResult(res);
      setActiveTab('preview');
    } catch (error: unknown) {
      setErrorMessage(formatConflictError(error));
    } finally {
      setPreviewing(false);
    }
  }, [
    busy,
    caseSensitive,
    chapterFrom,
    chapterTo,
    currentChapter,
    excludeCurrentChapter,
    projectId,
    query,
    queryValid,
    rangeInvalid,
    replacement,
    wholeWord,
  ]);

  const handleSaveDirtyChapter = useCallback(async () => {
    if (busy) return;
    setSavingDirty(true);
    setErrorMessage(null);
    try {
      const saved = await onSaveCurrentChapter();
      if (!saved) {
        setErrorMessage(`第 ${currentChapter} 章保存失败，请先处理保存错误或勾选排除当前章。`);
        return;
      }
      // Re-run preview so expected_base_revisions reflects the newly saved revision
      setPreviewResult(null);
    } catch (error: unknown) {
      setErrorMessage(userFacingError(error, '保存当前章节失败。'));
    } finally {
      setSavingDirty(false);
    }
  }, [busy, currentChapter, onSaveCurrentChapter]);

  const runCommit = useCallback(async () => {
    if (!previewResult || !canConfirmReplace) return;
    setCommitting(true);
    setErrorMessage(null);
    try {
      const expectedBaseRevisions: Record<string, string> = {};
      for (const ch of previewResult.chapters) {
        expectedBaseRevisions[String(ch.chapter)] = ch.base_revision_id;
      }
      const res = await api.replaceDrafts(projectId, {
        query,
        replacement,
        case_sensitive: caseSensitive,
        whole_word: wholeWord,
        chapter_from: chapterFrom,
        chapter_to: chapterTo,
        exclude_chapters: excludeCurrentChapter ? [currentChapter] : undefined,
        dry_run: false,
        expected_base_revisions: expectedBaseRevisions,
      });
      setCommitResult(res);
      setPreviewResult(null);
      await onReplaceCompleted(res);
    } catch (error: unknown) {
      setErrorMessage(formatConflictError(error));
      if (error instanceof ApiError && error.status === 409) {
        setPreviewResult(null);
      }
    } finally {
      setCommitting(false);
    }
  }, [
    canConfirmReplace,
    caseSensitive,
    chapterFrom,
    chapterTo,
    currentChapter,
    excludeCurrentChapter,
    onReplaceCompleted,
    previewResult,
    projectId,
    query,
    replacement,
    wholeWord,
  ]);

  const handleSubmit = (event: FormEvent) => {
    event.preventDefault();
    void runSearch();
  };

  return (
    <AccessibleModal
      open={open}
      onClose={onClose}
      dismissible={!busy}
      closeOnBackdropClick={!busy}
      overlayClassName="replan-backdrop"
      contentClassName="replan-dialog has-preview manuscript-search-dialog"
      initialFocusRef={searchInputRef}
    >
      <button
        type="button"
        className="replan-close"
        onClick={onClose}
        aria-label="关闭全文查找与批量替换"
        disabled={busy}
      >
        ×
      </button>

      <span className="replan-kicker">全文检索 · 批量替换（⌘/Ctrl + Shift + F）</span>
      <AccessibleModalTitle asChild>
        <h2>全文查找与批量替换</h2>
      </AccessibleModalTitle>
      <AccessibleModalDescription asChild>
        <p>
          跨章节定位正文词句，点击结果可直接跳转到对应章节并选中匹配内容；批量替换需先预览，且会为每个改动章节追加新的修订记录。
        </p>
      </AccessibleModalDescription>

      <form className="manuscript-search-form" onSubmit={handleSubmit}>
        <div className="manuscript-search-inputs">
          <label className="manuscript-search-field">
            <span>查找内容</span>
            <input
              ref={searchInputRef}
              type="text"
              value={query}
              maxLength={500}
              placeholder="输入角色名、地名、短语或标点…"
              onChange={(event) => {
                setQuery(event.target.value);
                invalidatePreview();
              }}
              aria-label="查找内容"
            />
          </label>
          <label className="manuscript-search-field">
            <span>替换为</span>
            <input
              type="text"
              value={replacement}
              maxLength={2000}
              placeholder="输入替换后的文本（留空表示删除）"
              onChange={(event) => {
                setReplacement(event.target.value);
                invalidatePreview();
              }}
              aria-label="替换为"
            />
          </label>
        </div>

        <div className="manuscript-search-options">
          <label className="manuscript-search-toggle">
            <input
              type="checkbox"
              checked={caseSensitive}
              onChange={(event) => {
                setCaseSensitive(event.target.checked);
                invalidatePreview();
              }}
            />
            <span>区分大小写</span>
          </label>
          <label className="manuscript-search-toggle">
            <input
              type="checkbox"
              checked={wholeWord}
              onChange={(event) => {
                setWholeWord(event.target.checked);
                invalidatePreview();
              }}
            />
            <span>全词匹配</span>
          </label>
          <div className="manuscript-search-range">
            <span>章节范围</span>
            <input
              type="number"
              min={1}
              inputMode="numeric"
              placeholder="起始章"
              value={chapterFromRaw}
              onChange={(event) => {
                setChapterFromRaw(event.target.value);
                invalidatePreview();
              }}
              aria-label="起始章节"
            />
            <span>—</span>
            <input
              type="number"
              min={1}
              inputMode="numeric"
              placeholder="结束章"
              value={chapterToRaw}
              onChange={(event) => {
                setChapterToRaw(event.target.value);
                invalidatePreview();
              }}
              aria-label="结束章节"
            />
          </div>
          {currentChapterDirty && (
            <label className="manuscript-search-toggle">
              <input
                type="checkbox"
                checked={excludeCurrentChapter}
                onChange={(event) => {
                  setExcludeCurrentChapter(event.target.checked);
                  invalidatePreview();
                }}
              />
              <span>排除当前第 {currentChapter} 章</span>
            </label>
          )}
        </div>

        {rangeInvalid && (
          <div className="manuscript-search-alert" role="alert">
            起始章节不能大于结束章节。
          </div>
        )}

        {currentChapterDirty && (
          <div className="manuscript-search-dirty-banner" role="status">
            <div>
              <strong>第 {currentChapter} 章有未保存的本地修改</strong>
              <p>
                批量替换会基于服务端已保存草稿执行。建议先保存当前章，或勾选「排除当前第 {currentChapter} 章」。
              </p>
            </div>
            <button
              type="button"
              className="desk-button secondary"
              onClick={() => void handleSaveDirtyChapter()}
              disabled={busy}
            >
              {savingDirty ? '正在保存…' : `先保存第 ${currentChapter} 章`}
            </button>
          </div>
        )}

        <div className="manuscript-search-actions">
          <button
            type="submit"
            className="desk-button secondary"
            disabled={!queryValid || rangeInvalid || busy}
          >
            {searching ? '查找中…' : '查找'}
          </button>
          <button
            type="button"
            className="desk-button secondary"
            onClick={() => void runPreview()}
            disabled={!queryValid || rangeInvalid || busy}
          >
            {previewing ? '生成预览…' : '预览替换'}
          </button>
          <button
            type="button"
            className="desk-button primary"
            onClick={() => void runCommit()}
            disabled={!canConfirmReplace}
            title={
              previewIncludesDirtyCurrent
                ? `请先保存或排除未保存的第 ${currentChapter} 章`
                : !previewResult
                  ? '请先点击「预览替换」确认影响范围'
                  : undefined
            }
          >
            {committing
              ? '正在批量替换…'
              : previewResult && previewResult.affected_chapters > 0
                ? `确认替换（${previewResult.affected_chapters} 章 / ${previewResult.total_replacements} 处）`
                : '确认批量替换'}
          </button>
        </div>
      </form>

      {errorMessage && (
        <div className="manuscript-search-alert" role="alert">
          {errorMessage}
        </div>
      )}

      {commitResult && (
        <div className="manuscript-search-success" role="status">
          已完成批量替换：共更新 {commitResult.affected_chapters} 章，替换 {commitResult.total_replacements} 处。每个改动章节均已保留历史修订。
        </div>
      )}

      <div className="draft-revision-tabs" role="tablist" aria-label="查找与预览视图">
        <button
          type="button"
          role="tab"
          aria-selected={activeTab === 'search'}
          className={activeTab === 'search' ? 'active' : ''}
          onClick={() => setActiveTab('search')}
        >
          查找结果
          {searchResult ? ` (${searchResult.total_matches})` : ''}
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={activeTab === 'preview'}
          className={activeTab === 'preview' ? 'active' : ''}
          onClick={() => setActiveTab('preview')}
        >
          替换预览
          {previewResult ? ` (${previewResult.total_replacements})` : ''}
        </button>
      </div>

      <div className="manuscript-search-results" role="region" aria-label="结果列表">
        {activeTab === 'search' ? (
          searchResult == null ? (
            <p className="manuscript-search-empty">
              输入关键词后点击「查找」或按 Enter，即可跨章节检索正文。
            </p>
          ) : searchResult.chapters.length === 0 ? (
            <p className="manuscript-search-empty">
              未在所选章节范围内找到「{searchResult.query}」。
            </p>
          ) : (
            <>
              <div className="manuscript-search-summary">
                <span>
                  共找到 <strong>{searchResult.total_matches}</strong> 处匹配，分布在{' '}
                  <strong>{searchResult.total_chapters}</strong> 章
                </span>
                {searchResult.truncated && (
                  <span>仅展示前 {searchResult.returned_matches} 处匹配，可缩小章节范围查看</span>
                )}
              </div>
              <div className="manuscript-search-groups">
                {searchResult.chapters.map((group) => (
                  <section key={group.chapter} className="manuscript-search-group">
                    <header className="manuscript-search-group-head">
                      <strong>
                        第 {group.chapter} 章{group.title ? ` · ${group.title}` : ''}
                      </strong>
                      <span className="manuscript-search-count">{group.match_count} 处</span>
                    </header>
                    <ul className="manuscript-search-hit-list">
                      {group.matches.map((hit, idx) => (
                        <li key={`${group.chapter}-${hit.start_offset}-${idx}`}>
                          <button
                            type="button"
                            className="manuscript-search-hit-btn"
                            onClick={() => {
                              onJumpToMatch({
                                chapter: group.chapter,
                                startOffset: hit.start_offset,
                                endOffset: hit.end_offset,
                                lineNo: hit.line_no,
                              });
                              onClose();
                            }}
                          >
                            <span className="manuscript-search-line">L{hit.line_no}</span>
                            {renderHighlightedSnippet(hit)}
                          </button>
                        </li>
                      ))}
                    </ul>
                  </section>
                ))}
              </div>
            </>
          )
        ) : previewResult == null ? (
          <p className="manuscript-search-empty">
            点击「预览替换」查看受影响章节、命中次数和替换前后片段，确认无误后再执行批量替换。
          </p>
        ) : previewResult.chapters.length === 0 ? (
          <p className="manuscript-search-empty">
            所选范围内没有需要替换的内容。
          </p>
        ) : (
          <>
            <div className="manuscript-search-summary">
              <span>
                预计修改 <strong>{previewResult.affected_chapters}</strong> 章，共替换{' '}
                <strong>{previewResult.total_replacements}</strong> 处
              </span>
              {previewResult.snippets_truncated && (
                <span>为保持流畅，每章仅展示部分前后对照片段</span>
              )}
            </div>
            <div className="manuscript-search-groups">
              {previewResult.chapters.map((item) => (
                <section key={item.chapter} className="manuscript-search-group">
                  <header className="manuscript-search-group-head">
                    <strong>
                      第 {item.chapter} 章{item.title ? ` · ${item.title}` : ''}
                    </strong>
                    <span className="manuscript-search-meta">
                      当前第 {item.base_revision_round} 次修订 · 将替换 {item.replacement_count} 处
                    </span>
                  </header>
                  <div className="manuscript-replace-snippets">
                    {item.snippets.map((snippet, idx) => (
                      <div key={`${item.chapter}-${snippet.line_no}-${idx}`} className="manuscript-replace-pair">
                        <span className="manuscript-search-line">L{snippet.line_no}</span>
                        <div className="manuscript-replace-lines">
                          <div className="manuscript-replace-before">− {snippet.before}</div>
                          <div className="manuscript-replace-after">+ {snippet.after}</div>
                        </div>
                      </div>
                    ))}
                  </div>
                </section>
              ))}
            </div>
          </>
        )}
      </div>
    </AccessibleModal>
  );
}
