import { useEffect, useId, useRef, useState } from 'react';
import type { ChangeEvent, FormEvent, JSX } from 'react';
import { useNavigate } from 'react-router-dom';
import { api, decodeReferenceText, referenceEncodingIssue } from '../../api/client';
import type {
  ColdStartJobInfo,
  ColdStartSplitPreview,
  ContentLanguage,
  ProjectResponse,
} from '../../api/types';
import { contentLanguageLabel, genreLabel, userFacingError } from '../../utils/uiText';
import AccessibleModal, {
  AccessibleModalDescription,
  AccessibleModalTitle,
} from '../ui/AccessibleModal';
import ProgressMeter from '../ui/ProgressMeter';
import ScrollableRegion from '../ui/ScrollableRegion';

export const LARGE_MANUSCRIPT_CHAR_THRESHOLD = 500_000;
export const IMPORT_POLL_INTERVAL_MS = 1200;
export const IMPORT_POLL_MAX_RETRIES = 5;
export const IMPORT_POLL_MAX_BACKOFF_MS = 10_000;

export interface ImportManuscriptProgressCardProps {
  job: ColdStartJobInfo;
  progressPercent: number;
  pollError?: string | null;
  pollPaused?: boolean;
  onRetryPolling?: () => void;
}

export function ImportManuscriptProgressCard({
  job,
  progressPercent,
  pollError = null,
  pollPaused = false,
  onRetryPolling,
}: ImportManuscriptProgressCardProps): JSX.Element {
  return (
    <div className="nf-import-progress-card">
      <div className="nf-import-progress-top">
        <span className={`nf-import-status-badge status-${job.status}`}>
          {job.status === 'running'
            ? '导入与抽取进行中…'
            : job.status === 'completed'
              ? '导入完成'
              : '导入出错'}
        </span>
        <b>{job.chapters_done} / {job.chapters_total} 章（{progressPercent}%）</b>
      </div>
      <ProgressMeter
        kind="progressbar"
        className="nf-import-progress-bar"
        fillAs="div"
        value={progressPercent}
        min={0}
        max={100}
        ariaLabel="稿件导入进度"
        valueText={`${job.chapters_done} / ${job.chapters_total} 章（${progressPercent}%）`}
      />

      <dl className="nf-import-stats">
        <div><dt>抽取提案</dt><dd>{job.proposals_extracted}</dd></div>
        <div><dt>入库候选</dt><dd>{job.candidates_created}</dd></div>
        <div><dt>自动晋升</dt><dd>{job.auto_promoted}</dd></div>
        <div><dt>待人工审核</dt><dd>{job.queued_review}</dd></div>
      </dl>

      {pollError && !pollPaused && (
        <div className="nf-import-alert warning" role="status">
          {pollError}
        </div>
      )}

      {pollError && pollPaused && (
        <div className="nf-import-alert error nf-import-alert-inline" role="alert">
          <span>{pollError}</span>
          <button
            type="button"
            className="nf-import-btn ghost"
            onClick={onRetryPolling}
          >
            重试获取进度
          </button>
        </div>
      )}

      {job.error && (
        <div className="nf-import-alert error" role="alert">
          任务错误：{userFacingError(new Error(job.error), '导入任务执行失败，请稍后重试。')}
        </div>
      )}
    </div>
  );
}

export interface ManuscriptValidationResult {
  valid: boolean;
  error: string | null;
  warning: string | null;
}

export function deriveTitleFromFilename(filename: string): string {
  const base = filename.replace(/\.[^.]+$/, '').trim();
  return base.slice(0, 60);
}

export function resolveLatestImportedChapter(
  job: ColdStartJobInfo | null,
  preview: ColdStartSplitPreview | null,
): number {
  let latest = 1;
  if (job) {
    if (Number.isFinite(job.chapters_total)) {
      latest = Math.max(latest, Math.trunc(job.chapters_total));
    }
    if (Number.isFinite(job.chapters_done)) {
      latest = Math.max(latest, Math.trunc(job.chapters_done));
    }
  }
  if (preview?.chapters?.length) {
    for (const ch of preview.chapters) {
      if (Number.isFinite(ch.chapter_no)) {
        latest = Math.max(latest, Math.trunc(ch.chapter_no));
      }
    }
  }
  return Math.max(1, latest);
}

export function validateManuscriptText(text: string): ManuscriptValidationResult {
  const trimmed = text.trim();
  if (!trimmed) {
    return {
      valid: false,
      error: '请上传 .txt / .md 文件或粘贴至少一章正文内容。',
      warning: null,
    };
  }
  const encodingIssue = referenceEncodingIssue(text);
  if (encodingIssue) {
    return {
      valid: false,
      error: encodingIssue,
      warning: null,
    };
  }
  const warning = trimmed.length > LARGE_MANUSCRIPT_CHAR_THRESHOLD
    ? `当前稿件共 ${trimmed.length.toLocaleString('zh-CN')} 字，超过 ${(LARGE_MANUSCRIPT_CHAR_THRESHOLD / 10_000).toFixed(0)} 万字阈值。上传与切章可能需要较长时间，建议确认后继续或分批导入。`
    : null;
  return { valid: true, error: null, warning };
}

export interface PollErrorContext {
  attempt: number;
  maxRetries: number;
  exhausted: boolean;
}

export interface PollColdStartJobOptions {
  projectId: string;
  jobId: string;
  fetchJob: (projectId: string, jobId: string) => Promise<ColdStartJobInfo>;
  onUpdate: (job: ColdStartJobInfo) => void;
  onError: (error: unknown, context: PollErrorContext) => void;
  intervalMs?: number;
  maxRetries?: number;
  maxBackoffMs?: number;
}

/**
 * Starts polling a running cold-start job and returns a cleanup function.
 * Retries transient fetch failures with bounded exponential backoff up to
 * maxRetries consecutive attempts before pausing, and stops automatically
 * once status leaves 'running'.
 */
export function startColdStartJobPolling({
  projectId,
  jobId,
  fetchJob,
  onUpdate,
  onError,
  intervalMs = IMPORT_POLL_INTERVAL_MS,
  maxRetries = IMPORT_POLL_MAX_RETRIES,
  maxBackoffMs = IMPORT_POLL_MAX_BACKOFF_MS,
}: PollColdStartJobOptions): () => void {
  let active = true;
  let timerId: ReturnType<typeof setTimeout> | null = null;
  let consecutiveErrors = 0;

  const scheduleNext = (delayMs: number) => {
    if (!active) return;
    timerId = setTimeout(() => { void tick(); }, delayMs);
  };

  const tick = async () => {
    if (!active) return;
    try {
      const latest = await fetchJob(projectId, jobId);
      if (!active) return;
      consecutiveErrors = 0;
      onUpdate(latest);
      if (latest.status === 'running') {
        scheduleNext(intervalMs);
      }
    } catch (err) {
      if (!active) return;
      consecutiveErrors += 1;
      const exhausted = consecutiveErrors >= maxRetries;
      onError(err, { attempt: consecutiveErrors, maxRetries, exhausted });
      if (!exhausted) {
        const backoffMs = Math.min(intervalMs * (2 ** consecutiveErrors), maxBackoffMs);
        scheduleNext(backoffMs);
      }
    }
  };

  scheduleNext(intervalMs);

  return () => {
    active = false;
    if (timerId !== null) {
      clearTimeout(timerId);
    }
  };
}

const GENRES_BY_LANGUAGE: Record<'zh-CN' | 'en-US', string[]> = {
  'zh-CN': ['xuanhuan', 'xianxia', 'dushi', 'kehuan', 'lishi', 'wuxia', 'yanqing', 'xuanyi'],
  'en-US': ['fantasy', 'science_fiction', 'romance', 'mystery', 'thriller', 'young_adult', 'speculative_fiction'],
};

export interface ImportResumeTarget {
  projectId: string;
  projectName: string;
  job: ColdStartJobInfo;
}

export interface ImportManuscriptModalProps {
  open: boolean;
  onClose: () => void;
  onProjectCreated?: (project: ProjectResponse) => void;
  onImportCompleted?: (projectId: string) => void;
  resumeTarget?: ImportResumeTarget | null;
}

type ModalStep = 'input' | 'preview' | 'progress';

export default function ImportManuscriptModal({
  open,
  onClose,
  onProjectCreated,
  onImportCompleted,
  resumeTarget = null,
}: ImportManuscriptModalProps): JSX.Element {
  const navigate = useNavigate();
  const titleId = useId();
  const descId = useId();
  const fileInputRef = useRef<HTMLInputElement>(null);
  const nameInputRef = useRef<HTMLInputElement>(null);

  const [step, setStep] = useState<ModalStep>('input');
  const [bookName, setBookName] = useState('');
  const [contentLanguage, setContentLanguage] = useState<ContentLanguage>('zh-CN');
  const [genre, setGenre] = useState('xuanhuan');
  const [manuscriptText, setManuscriptText] = useState('');
  const [uploadedFileName, setUploadedFileName] = useState<string | null>(null);
  const [autoPromoteLowRisk, setAutoPromoteLowRisk] = useState(false);

  const [projectId, setProjectId] = useState<string | null>(null);
  const [projectName, setProjectName] = useState('');
  const [preview, setPreview] = useState<ColdStartSplitPreview | null>(null);
  const [job, setJob] = useState<ColdStartJobInfo | null>(null);

  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [pollError, setPollError] = useState<string | null>(null);
  const [pollPaused, setPollPaused] = useState(false);
  const [pollRetryNonce, setPollRetryNonce] = useState(0);

  // Sync modal state when opened or when resuming an existing job.
  useEffect(() => {
    if (!open) return;
    if (resumeTarget) {
      setStep('progress');
      setProjectId(resumeTarget.projectId);
      setProjectName(resumeTarget.projectName);
      setJob(resumeTarget.job);
      setError(null);
      setPollError(null);
      setPollPaused(false);
      setLoading(false);
    } else {
      setStep('input');
      setBookName('');
      setContentLanguage('zh-CN');
      setGenre('xuanhuan');
      setManuscriptText('');
      setUploadedFileName(null);
      setAutoPromoteLowRisk(false);
      setProjectId(null);
      setProjectName('');
      setPreview(null);
      setJob(null);
      setError(null);
      setPollError(null);
      setPollPaused(false);
      setLoading(false);
    }
  }, [open, resumeTarget]);

  // Poll active import job while running.
  const activeJobId = job?.job_id ?? null;
  const activeJobStatus = job?.status ?? null;
  useEffect(() => {
    if (!open || step !== 'progress' || !projectId || !activeJobId || activeJobStatus !== 'running') {
      return undefined;
    }
    return startColdStartJobPolling({
      projectId,
      jobId: activeJobId,
      fetchJob: (pid, jid) => api.getColdStartJob(pid, jid),
      onUpdate: (latest) => {
        setPollError(null);
        setPollPaused(false);
        setError(null);
        setJob(latest);
        if (latest.status === 'completed') {
          onImportCompleted?.(projectId);
        }
      },
      onError: (err, ctx) => {
        const friendly = userFacingError(err, '轮询导入进度失败，请稍后重试。');
        if (ctx.exhausted) {
          setPollPaused(true);
          setPollError(friendly);
        } else {
          setPollPaused(false);
          setPollError(`${friendly}（正在自动重试 ${ctx.attempt}/${ctx.maxRetries}…）`);
        }
      },
    });
  }, [open, step, projectId, activeJobId, activeJobStatus, pollRetryNonce, onImportCompleted]);

  const validation = validateManuscriptText(manuscriptText);
  const encodingIssue = referenceEncodingIssue(manuscriptText);
  const isEnglish = contentLanguage.startsWith('en');
  const genreOptions = isEnglish ? GENRES_BY_LANGUAGE['en-US'] : GENRES_BY_LANGUAGE['zh-CN'];

  const handleRetryPolling = () => {
    setPollError(null);
    setPollPaused(false);
    setError(null);
    setPollRetryNonce((n) => n + 1);
  };

  const handleLanguageChange = (nextLang: ContentLanguage) => {
    setContentLanguage(nextLang);
    const nextGenres = nextLang.startsWith('en')
      ? GENRES_BY_LANGUAGE['en-US']
      : GENRES_BY_LANGUAGE['zh-CN'];
    if (!nextGenres.includes(genre)) {
      setGenre(nextGenres[0]);
    }
  };

  const handleFileChange = async (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    if (!file) return;
    setError(null);
    try {
      const content = decodeReferenceText(await file.arrayBuffer());
      const fileEncodingIssue = referenceEncodingIssue(content);
      setManuscriptText(content);
      setUploadedFileName(file.name);
      if (!bookName.trim()) {
        setBookName(deriveTitleFromFilename(file.name));
      }
      if (fileEncodingIssue) {
        setError(fileEncodingIssue);
      }
    } catch {
      setError('读取本地文件失败，请确认文件为纯文本 .txt 或 .md 文件。');
    } finally {
      event.target.value = '';
    }
  };

  const handlePreviewSubmit = async (event: FormEvent) => {
    event.preventDefault();
    setError(null);
    const check = validateManuscriptText(manuscriptText);
    if (!check.valid) {
      setError(check.error);
      return;
    }

    setLoading(true);
    try {
      const splitResult = await api.coldStartPreview({
        full_text: manuscriptText,
        auto_promote_low_risk: autoPromoteLowRisk,
      });
      setPreview(splitResult);
      setStep('preview');
    } catch (err) {
      setError(userFacingError(err, '切章预览失败，请检查稿件格式后重试。'));
    } finally {
      setLoading(false);
    }
  };

  const handleStartImport = async () => {
    setError(null);
    const check = validateManuscriptText(manuscriptText);
    if (!check.valid) {
      setError(check.error);
      return;
    }
    setLoading(true);
    try {
      let targetProjectId = projectId;
      let targetProjectName = projectName;

      if (!targetProjectId) {
        const trimmedName = bookName.trim();
        const created = await api.createProject({
          name: trimmedName || (isEnglish ? 'Imported Manuscript' : '导入作品'),
          genre,
          content_language: contentLanguage,
          target_market: isEnglish ? 'global_english' : 'cn_web',
          publication_format: 'web_serial',
          primary_genre: genre,
        });
        targetProjectId = created.project_id;
        targetProjectName = created.name;
        setProjectId(created.project_id);
        setProjectName(created.name);
        onProjectCreated?.(created);
      }

      const startedJob = await api.coldStartImport(targetProjectId, {
        full_text: manuscriptText,
        auto_promote_low_risk: autoPromoteLowRisk,
      });
      setProjectName(targetProjectName || bookName.trim());
      setPollError(null);
      setPollPaused(false);
      setJob(startedJob);
      setStep('progress');
      if (startedJob.status === 'completed') {
        onImportCompleted?.(targetProjectId);
      }
    } catch (err) {
      setError(userFacingError(err, '启动导入任务失败，请稍后重试。'));
    } finally {
      setLoading(false);
    }
  };

  const progressPercent = job && job.chapters_total > 0
    ? Math.min(100, Math.round((job.chapters_done / job.chapters_total) * 100))
    : 0;

  return (
    <AccessibleModal
      open={open}
      onClose={onClose}
      overlayClassName="nf-import-overlay"
      contentClassName="nf-import-modal"
      ariaLabelledBy={titleId}
      ariaDescribedBy={descId}
      initialFocusRef={step === 'input' ? nameInputRef : undefined}
    >
      <header className="nf-import-head">
        <div>
          <span className="nf-import-kicker">COLD-START IMPORT · 存量稿件迁移</span>
          <AccessibleModalTitle id={titleId} asChild>
            <h2>
              {step === 'input' && '导入存量稿件'}
              {step === 'preview' && '确认切章预览'}
              {step === 'progress' && `正在导入：${projectName || '存量作品'}`}
            </h2>
          </AccessibleModalTitle>
          <AccessibleModalDescription id={descId} asChild>
            <p>
              {step === 'input' && '上传 .txt / .md 文件或直接粘贴全文，zi 会先自动切章供你确认，再后台抽取世界观设定。'}
              {step === 'preview' && '检查识别到的章节拆分与字数，确认无误后开始写入章节并抽取世界观提案。'}
              {step === 'progress' && '后台导入任务正在分章落盘并抽取世界观设定，你可以随时关闭弹窗并在书架卡片上继续查看进度。'}
            </p>
          </AccessibleModalDescription>
        </div>
        <button type="button" className="nf-import-close" onClick={onClose} aria-label="关闭导入窗口">
          ×
        </button>
      </header>

      <div className="nf-import-steps" aria-label="导入步骤">
        <span className={step === 'input' ? 'active' : 'done'}>1. 稿件与书名</span>
        <span className={step === 'preview' ? 'active' : step === 'progress' ? 'done' : ''}>2. 切章预览</span>
        <span className={step === 'progress' ? 'active' : ''}>3. 后台导入</span>
      </div>

      {error && (
        <div className="nf-import-alert error" role="alert">
          {error}
        </div>
      )}

      {step === 'input' && (
        <form className="nf-import-body" onSubmit={(e) => { void handlePreviewSubmit(e); }}>
          <div className="nf-import-meta-grid">
            <label className="nf-import-field">
              <span>作品名称</span>
              <input
                ref={nameInputRef}
                type="text"
                value={bookName}
                onChange={(e) => setBookName(e.target.value)}
                placeholder="例如：山海长歌（留空则自动取名）"
                disabled={loading}
              />
            </label>
            <label className="nf-import-field">
              <span>作品语言</span>
              <select
                value={contentLanguage}
                onChange={(e) => handleLanguageChange(e.target.value as ContentLanguage)}
                disabled={loading || Boolean(projectId)}
              >
                <option value="zh-CN">{contentLanguageLabel('zh-CN', true)}</option>
                <option value="en-US">{contentLanguageLabel('en-US', true)}</option>
              </select>
            </label>
            <label className="nf-import-field">
              <span>作品类型</span>
              <select
                value={genre}
                onChange={(e) => setGenre(e.target.value)}
                disabled={loading || Boolean(projectId)}
              >
                {genreOptions.map((g) => (
                  <option key={g} value={g}>{genreLabel(g)}</option>
                ))}
              </select>
            </label>
          </div>

          <div className="nf-import-upload-bar">
            <input
              ref={fileInputRef}
              type="file"
              accept=".txt,.md,text/plain,text/markdown"
              className="nf-import-file-hidden"
              onChange={(e) => { void handleFileChange(e); }}
              aria-label="选择本地 .txt 或 .md 稿件文件"
            />
            <button
              type="button"
              className="nf-import-upload-btn"
              onClick={() => fileInputRef.current?.click()}
              disabled={loading}
            >
              上传本地 .txt / .md 文件
            </button>
            <span className="nf-import-file-meta">
              {uploadedFileName
                ? `已载入：${uploadedFileName}`
                : '支持按「第N章 / Chapter N / Prologue」自动切章'}
            </span>
            <span className="nf-import-char-count">
              {manuscriptText.trim().length.toLocaleString('zh-CN')} 字
            </span>
          </div>

          <label className="nf-import-field">
            <span>正文内容（可直接粘贴或编辑）</span>
            <textarea
              className="nf-import-textarea"
              rows={9}
              value={manuscriptText}
              onChange={(e) => {
                setManuscriptText(e.target.value);
                if (error) setError(null);
              }}
              placeholder={'第一章 初入山门\n在这里粘贴你的存量正文，或点击上方按钮上传 .txt / .md 文件……'}
              disabled={loading}
            />
          </label>

          {validation.warning && (
            <div className="nf-import-alert warning" role="status">
              {validation.warning}
            </div>
          )}

          <footer className="nf-import-footer">
            <button type="button" className="nf-import-btn ghost" onClick={onClose} disabled={loading}>
              取消
            </button>
            <button type="submit" className="nf-import-btn primary" disabled={loading || Boolean(encodingIssue)}>
              {loading ? '正在解析章节…' : '下一步：预览切章 →'}
            </button>
          </footer>
        </form>
      )}

      {step === 'preview' && preview && (
        <div className="nf-import-body">
          <div className="nf-import-preview-summary">
            <span>共识别 <b>{preview.chapters_total}</b> 章</span>
            <span>
              总计 <b>{preview.chapters.reduce((sum, ch) => sum + ch.chars, 0).toLocaleString('zh-CN')}</b> 字
            </span>
          </div>

          <ScrollableRegion className="nf-import-preview-list" label="切章预览列表">
            <table>
              <thead>
                <tr>
                  <th>章号</th>
                  <th>识别标题</th>
                  <th>字数</th>
                </tr>
              </thead>
              <tbody>
                {preview.chapters.map((ch) => (
                  <tr key={`${ch.chapter_no}-${ch.title}`}>
                    <td>第 {ch.chapter_no} 章</td>
                    <td>{ch.title}</td>
                    <td>{ch.chars.toLocaleString('zh-CN')}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </ScrollableRegion>

          <label className="nf-import-checkbox">
            <input
              type="checkbox"
              checked={autoPromoteLowRisk}
              onChange={(e) => setAutoPromoteLowRisk(e.target.checked)}
              disabled={loading}
            />
            <span>
              <b>自动晋升低风险设定</b>
              <small>低风险事实自动写入世界观正典；中/高风险设定仍保留在人工审核队列中。</small>
            </span>
          </label>

          <footer className="nf-import-footer">
            <button
              type="button"
              className="nf-import-btn ghost"
              onClick={() => { setError(null); setStep('input'); }}
              disabled={loading}
            >
              ← 返回修改
            </button>
            <button
              type="button"
              className="nf-import-btn primary"
              onClick={() => { void handleStartImport(); }}
              disabled={loading}
            >
              {loading ? '正在启动导入…' : `确认导入全部 ${preview.chapters_total} 章`}
            </button>
          </footer>
        </div>
      )}

      {step === 'progress' && job && (
        <div className="nf-import-body">
          <ImportManuscriptProgressCard
            job={job}
            progressPercent={progressPercent}
            pollError={pollError}
            pollPaused={pollPaused}
            onRetryPolling={handleRetryPolling}
          />

          <footer className="nf-import-footer">
            <button type="button" className="nf-import-btn ghost" onClick={onClose}>
              {job.status === 'running' ? '后台运行，先关闭' : '关闭'}
            </button>
            {job.status === 'completed' && projectId && (() => {
              const latestChapter = resolveLatestImportedChapter(job, preview);
              if (latestChapter > 1) {
                return (
                  <>
                    <button
                      type="button"
                      className="nf-import-btn ghost"
                      onClick={() => {
                        onClose();
                        navigate(`/studio/${encodeURIComponent(projectId)}/write/1`);
                      }}
                    >
                      从第 1 章开始
                    </button>
                    <button
                      type="button"
                      className="nf-import-btn primary"
                      onClick={() => {
                        onClose();
                        navigate(`/studio/${encodeURIComponent(projectId)}/write/${latestChapter}`);
                      }}
                    >
                      前往最新第 {latestChapter} 章 →
                    </button>
                  </>
                );
              }
              return (
                <button
                  type="button"
                  className="nf-import-btn primary"
                  onClick={() => {
                    onClose();
                    navigate(`/studio/${encodeURIComponent(projectId)}/write/1`);
                  }}
                >
                  前往写作台 →
                </button>
              );
            })()}
          </footer>
        </div>
      )}
    </AccessibleModal>
  );
}
