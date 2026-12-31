// 参考书开局工作台：上传 1–3 本 .txt → 后台拆解（轮询）→ 预览蓝图 →
// 生成 3 套换皮改写方案 → 应用并以逐步引导 / 后台一键连写启动创作助手。
// 所有进度都在服务端（蓝图记录 + 会话），onChanged 引起的整页重挂载后可原样恢复。

import { useCallback, useEffect, useRef, useState } from 'react';
import type { ChangeEvent, JSX } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import {
  ApiError,
  REFERENCE_LIMITS,
  api,
  decodeReferenceText,
  referenceEncodingIssue,
  referenceTextLength,
} from '../../api/client';
import type {
  AgentStartRequest,
  ReferenceAdaptation,
  ReferenceAdaptationSetting,
  ReferenceBlueprint,
  ReferenceBookRole,
} from '../../api/types';
import {
  blueprintStageLabel,
  blueprintStatusLabel,
  characterSlotLabel,
  endingHookLabel,
  openingHookLabel,
  polarityLabel,
  referenceRoleLabel,
  turningPointLabel,
  userFacingError,
} from '../../utils/uiText';
import ConfirmDialog from '../ui/ConfirmDialog';
import '../../styles/reference-workbench.css';

interface ReferenceWorkbenchProps {
  projectId: string;
  contentLanguage?: string;
  onChanged: () => void;
}

interface BookSlot {
  title: string;
  role: ReferenceBookRole;
  text: string;
  chars: number;
  reading: boolean;
  issue: string | null;
}

type SettingKey = Exclude<keyof ReferenceAdaptationSetting, 'power_ranks'>;
type LaunchKind = 'guided' | 'autonomous';
type BusyKind = 'analyze' | 'adapt' | LaunchKind;
type PendingConfirm = { kind: 'adapt' } | { kind: 'pick'; index: number };

const POLL_MS = 2500;
const BACKGROUND_RUN_HINT = '后台连写进行中，完成后可再次应用。';
const MAX_HINTS = 2000;
const MAX_AUTO_CHAPTERS = 50;
const MAX_PLANNING_HORIZON = 30;
const ROLE_OPTIONS: ReferenceBookRole[] = ['all', 'structure', 'style', 'setting'];
const EMPTY_SLOTS: Array<BookSlot | null> = Array.from({ length: REFERENCE_LIMITS.maxBooks }, () => null);

const SETTING_FIELDS: Array<{ key: SettingKey; label: string; multiline?: boolean }> = [
  { key: 'premise', label: '一句话设定' },
  { key: 'main_conflict', label: '主线冲突' },
  { key: 'protagonist', label: '主角设定', multiline: true },
  { key: 'world_setting', label: '世界观', multiline: true },
  { key: 'power_system', label: '力量体系' },
  { key: 'tone', label: '基调' },
  { key: 'opening_hook', label: '开篇钩子', multiline: true },
  { key: 'target_audience', label: '目标读者' },
];

const STYLE_FIELDS: Array<{ key: 'narrative_pov' | 'sentence_rhythm' | 'dialogue_style' | 'chapter_end_habit' | 'payoff_pattern'; label: string }> = [
  { key: 'narrative_pov', label: '叙事视角' },
  { key: 'sentence_rhythm', label: '句子节奏' },
  { key: 'dialogue_style', label: '对话方式' },
  { key: 'chapter_end_habit', label: '章末习惯' },
  { key: 'payoff_pattern', label: '爽点兑现' },
];

function clampInt(value: number, min: number, max: number, fallback: number): number {
  if (!Number.isFinite(value)) return fallback;
  return Math.min(max, Math.max(min, Math.round(value)));
}

function titleFromFileName(name: string): string {
  return name.replace(/\.[^.]+$/, '').trim().slice(0, 100) || '未命名参考书';
}

function bookIssue(chars: number): string | null {
  if (chars < REFERENCE_LIMITS.minBookChars) {
    return `正文只有 ${chars.toLocaleString()} 字，至少需要 2,000 字才能拆解。`;
  }
  if (chars > REFERENCE_LIMITS.maxBookChars) {
    return `正文约 ${chars.toLocaleString()} 字，超过 300 万字上限，请截取前面部分后再上传。`;
  }
  return null;
}

function isConflict(err: unknown): boolean {
  return err instanceof ApiError && err.status === 409;
}

function containsChinese(value: string): boolean {
  return /[㐀-鿿]/u.test(value);
}

// 后端错误/跳过原因：只有纯中文才原样展示，避免把异常类名或内部键名露给作者。
function chineseOr(value: string | null | undefined, fallback: string): string {
  const text = value?.trim() ?? '';
  return text && containsChinese(text) && !/[A-Za-z]/.test(text) ? text : fallback;
}

function cloneAdaptation(adaptation: ReferenceAdaptation): ReferenceAdaptation {
  return {
    ...adaptation,
    setting: { ...adaptation.setting, power_ranks: [...adaptation.setting.power_ranks] },
    characters: adaptation.characters.map((character) => ({ ...character })),
    chapter_goals: adaptation.chapter_goals.map((goal) => ({ ...goal })),
  };
}

function parseRanks(text: string): string[] {
  return Array.from(new Set(text.split('\n').map((rank) => rank.trim()).filter(Boolean)));
}

function formatMetric(value: number | null, digits = 0): string {
  return value == null ? '—' : value.toLocaleString(undefined, { maximumFractionDigits: digits });
}

function orDash(value: string): string {
  return value.trim() || '—';
}

export default function ReferenceWorkbench({
  projectId,
  contentLanguage,
  onChanged,
}: ReferenceWorkbenchProps): JSX.Element {
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const [blueprint, setBlueprint] = useState<ReferenceBlueprint | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [pollError, setPollError] = useState<string | null>(null);
  const [slots, setSlots] = useState<Array<BookSlot | null>>(EMPTY_SLOTS);
  const [chapterCount, setChapterCount] = useState(20);
  const [hints, setHints] = useState('');
  const [selectedIdx, setSelectedIdx] = useState<number | null>(null);
  const [draft, setDraft] = useState<ReferenceAdaptation | null>(null);
  const [ranksText, setRanksText] = useState('');
  const [edited, setEdited] = useState(false);
  const [rightsConfirmed, setRightsConfirmed] = useState(false);
  const [autoChapters, setAutoChapters] = useState(20);
  const [busy, setBusy] = useState<BusyKind | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [pendingConfirm, setPendingConfirm] = useState<PendingConfirm | null>(null);
  // 本作品是否有后台连写在跑：有则锁住"应用并启动"，避免在运行中的会话底下改设定、再起第二个会话。
  const [backgroundRunning, setBackgroundRunning] = useState(false);
  const [runCheck, setRunCheck] = useState(0);
  // 每个上传位的读取序号：换文件或移除后，迟到的旧读取结果直接丢弃。
  const readSeq = useRef<number[]>(EMPTY_SLOTS.map(() => 0));

  const selectAdaptation = useCallback((source: ReferenceBlueprint | null, index: number | null): void => {
    const picked = source && index != null ? source.adaptations[index] : undefined;
    setSelectedIdx(picked ? index : null);
    setDraft(picked ? cloneAdaptation(picked) : null);
    setRanksText(picked ? picked.setting.power_ranks.join('\n') : '');
    setEdited(false);
  }, []);

  // 换到另一份蓝图（首次加载 / 新拆解 / 拆解完成）时重置本地选择；已应用过的方案默认选中，便于重新启动。
  const acceptBlueprint = useCallback((next: ReferenceBlueprint | null): void => {
    setBlueprint(next);
    selectAdaptation(next, next?.applied?.adaptation_index ?? null);
    setPendingConfirm(null);
    setHints(next?.rewrite_hints ?? '');
    setAutoChapters(clampInt(next?.blueprint_chapters ?? 20, 1, MAX_AUTO_CHAPTERS, 20));
  }, [selectAdaptation]);

  useEffect(() => {
    let alive = true;
    setLoading(true);
    setLoadError(null);
    api.getReferenceBlueprint(projectId)
      .then((next) => {
        if (alive) acceptBlueprint(next);
      })
      .catch((err) => {
        if (alive) setLoadError(userFacingError(err, '参考书记录暂时无法读取，可以直接上传新的参考书。'));
      })
      .finally(() => {
        if (alive) setLoading(false);
      });
    return () => { alive = false; };
  }, [projectId, acceptBlueprint]);

  // 挂载时（以及启动/应用冲突后）查一次会话。后台连写结束时 AgentPanel 会整页重挂载，这里随之重新判断。
  useEffect(() => {
    let alive = true;
    api.listAgentSessions(projectId)
      .then((rows) => {
        if (alive) setBackgroundRunning(Array.isArray(rows) && rows.some((row) => row.running_in_background));
      })
      .catch(() => {
        if (alive) setBackgroundRunning(false);
      });
    return () => { alive = false; };
  }, [projectId, runCheck]);

  // 拆解中：每 2.5 秒拉一次最新蓝图，直到状态离开 analyzing。
  const pollingId = blueprint?.status === 'analyzing' ? blueprint.id : null;
  useEffect(() => {
    if (!pollingId) return undefined;
    let alive = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const schedule = (): void => {
      timer = setTimeout(() => {
        api.getReferenceBlueprint(projectId)
          .then((next) => {
            if (!alive) return;
            setPollError(null);
            if (next?.status === 'analyzing') {
              setBlueprint(next);
              schedule();
            } else {
              acceptBlueprint(next);
            }
          })
          .catch((err) => {
            if (!alive) return;
            setPollError(userFacingError(err, '拆解进度暂时无法刷新，稍后会自动重试。'));
            schedule();
          });
      }, POLL_MS);
    };
    schedule();
    return () => {
      alive = false;
      if (timer) clearTimeout(timer);
    };
  }, [projectId, pollingId, acceptBlueprint]);

  const busyAny = busy !== null;
  const status = blueprint?.status ?? null;
  const analyzing = status === 'analyzing';
  const ready = status === 'analyzed' || status === 'applied';
  const unit = contentLanguage?.startsWith('en') ? '字符' : '字';
  const books = slots.filter((slot): slot is BookSlot => slot !== null);
  const uploadBlocked = books.length === 0 || books.some((slot) => slot.reading || slot.issue !== null);
  const launchChapters = clampInt(autoChapters, 1, MAX_AUTO_CHAPTERS, 20);
  const canLaunch = ready && !busyAny && !backgroundRunning && draft !== null && selectedIdx !== null;

  const setSlot = (index: number, next: BookSlot | null): void => {
    setSlots((current) => current.map((slot, i) => (i === index ? next : slot)));
  };

  const patchSlot = (index: number, patch: Partial<BookSlot>): void => {
    setSlots((current) => current.map((slot, i) => (i === index && slot ? { ...slot, ...patch } : slot)));
  };

  const pickFile = async (index: number, event: ChangeEvent<HTMLInputElement>): Promise<void> => {
    const input = event.currentTarget;
    const file = input.files?.[0];
    input.value = '';   // 允许重新选择同一个文件
    if (!file) return;
    readSeq.current[index] += 1;
    const seq = readSeq.current[index];
    const base: BookSlot = {
      title: titleFromFileName(file.name),
      role: 'all',
      text: '',
      chars: 0,
      reading: true,
      issue: null,
    };
    if (file.size > REFERENCE_LIMITS.maxFileBytes) {
      setSlot(index, { ...base, reading: false, issue: '文件超过 300 万字上限，请截取前面部分后再上传。' });
      return;
    }
    setSlot(index, base);
    try {
      const text = decodeReferenceText(await file.arrayBuffer());
      if (readSeq.current[index] !== seq) return;
      const chars = referenceTextLength(text);
      patchSlot(index, { text, chars, reading: false, issue: referenceEncodingIssue(text) ?? bookIssue(chars) });
    } catch {
      if (readSeq.current[index] !== seq) return;
      patchSlot(index, { reading: false, issue: '文件读取失败，请确认是纯文本文件。' });
    }
  };

  const removeSlot = (index: number): void => {
    readSeq.current[index] += 1;
    setSlot(index, null);
  };

  const analyze = async (): Promise<void> => {
    if (uploadBlocked || busyAny) return;
    setBusy('analyze');
    setError(null);
    try {
      const next = await api.analyzeReferences(projectId, {
        books: books.map((slot) => ({
          title: slot.title.trim() || '未命名参考书',
          text: slot.text,
          role: slot.role,
        })),
        blueprint_chapters: clampInt(chapterCount, REFERENCE_LIMITS.minChapters, REFERENCE_LIMITS.maxChapters, 20),
      });
      acceptBlueprint(next);
    } catch (err) {
      setError(userFacingError(err, '参考书拆解没有启动；如果已有拆解在进行，请等它完成后再试。'));
    } finally {
      setBusy(null);
    }
  };

  const executeAdapt = async (): Promise<void> => {
    if (!blueprint || busyAny) return;
    setBusy('adapt');
    setError(null);
    try {
      const next = await api.adaptReferenceBlueprint(projectId, blueprint.id, {
        rewrite_hints: hints.trim() || null,
      });
      setBlueprint(next);
      selectAdaptation(next, null);
    } catch (err) {
      setError(userFacingError(err, '改写方案生成失败，请稍后重试。'));
    } finally {
      setBusy(null);
    }
  };

  const adapt = async (): Promise<void> => {
    if (!blueprint || busyAny) return;
    if (edited) {
      setPendingConfirm({ kind: 'adapt' });
      return;
    }
    await executeAdapt();
  };

  const pick = (index: number): void => {
    if (!blueprint || index === selectedIdx) return;
    if (edited) {
      setPendingConfirm({ kind: 'pick', index });
      return;
    }
    selectAdaptation(blueprint, index);
  };

  const handleConfirmDiscard = async (): Promise<void> => {
    if (!pendingConfirm) return;
    if (pendingConfirm.kind === 'adapt') {
      try {
        await executeAdapt();
      } finally {
        setPendingConfirm(null);
      }
      return;
    }
    if (blueprint) {
      selectAdaptation(blueprint, pendingConfirm.index);
    }
    setPendingConfirm(null);
  };

  const setSettingField = (key: SettingKey, value: string): void => {
    setDraft((current) => (current ? { ...current, setting: { ...current.setting, [key]: value } } : current));
    setEdited(true);
  };

  const setCharacterField = (index: number, key: 'name' | 'identity', value: string): void => {
    setDraft((current) => (current ? {
      ...current,
      characters: current.characters.map((character, i) => (
        i === index ? { ...character, [key]: value } : character
      )),
    } : current));
    setEdited(true);
  };

  const launch = async (kind: LaunchKind): Promise<void> => {
    if (!blueprint || !draft || selectedIdx === null || busyAny) return;
    // 总是连同（可能已编辑的）完整方案一起提交；chapter_goals 原样保留。
    const adaptation: ReferenceAdaptation = {
      ...draft,
      setting: { ...draft.setting, power_ranks: parseRanks(ranksText) },
      characters: draft.characters.map((character) => ({
        ...character,
        name: character.name.trim(),
        identity: character.identity.trim(),
      })),
    };
    const horizon = Math.min(launchChapters, MAX_PLANNING_HORIZON);
    setBusy(kind);
    setError(null);
    let applied = false;
    try {
      const result = await api.applyReferenceBlueprint(projectId, blueprint.id, {
        adaptation_index: selectedIdx,
        adaptation,
        rights_confirmed: rightsConfirmed,
      });
      applied = true;
      setBlueprint(result.blueprint);
      setEdited(false);
      const request: AgentStartRequest = kind === 'guided'
        ? { interaction_mode: 'guided', planning_horizon: horizon }
        : {
          interaction_mode: 'autonomous',
          background: true,
          auto_chapters: launchChapters,
          planning_horizon: horizon,
          governance_mode: 'auto_promote',
        };
      const session = await api.startAgent(projectId, request);
      // 一次 replace 导航同时写入 ?session= 与 #direction（setSearchParams 会丢掉 hash）。
      const params = new URLSearchParams(searchParams);
      params.set('session', session.session_id);
      navigate({ search: `?${params.toString()}`, hash: '#direction' }, { replace: true });
      onChanged();
    } catch (err) {
      // 不在这里调 onChanged：整页重挂载会把这条提示一起清掉；同页其他面板也不依赖 apply 写入的数据。
      if (isConflict(err)) {
        setError(applied ? '改写方案已应用，但已有创作助手在推进，请等待完成后再开始。' : BACKGROUND_RUN_HINT);
        setRunCheck((value) => value + 1);
      } else if (applied) {
        // userFacingError 对 5xx/4xx 只给通用文案，固定前缀保住"已应用、未启动"这层信息。
        const reason = userFacingError(err, '请稍后重试').replace(/[。.]$/, '');
        setError(`改写方案已应用，但创作助手没有启动（${reason}）；可以重试，或在下方定方向区直接开始。`);
      } else {
        setError(userFacingError(err, '改写方案应用失败，请检查后重试。'));
      }
    } finally {
      setBusy(null);
    }
  };

  const uploadPanel = (
    <section className="rw-section" aria-labelledby="rw-upload-title">
      <header className="rw-section-head">
        <span>第一步</span>
        <h4 id="rw-upload-title">上传参考书</h4>
        <p>纯文本文件，最多 3 本；每本 2,000 字到 300 万字，支持常见的中文编码。原书全文只在拆解时使用，不会保存。</p>
      </header>
      <div className="rw-slots">
        {slots.map((slot, index) => (
          <div className={`rw-slot${slot?.issue ? ' bad' : ''}${slot ? ' filled' : ''}`} key={index}>
            <div className="rw-slot-head">
              <b>参考书 {index + 1}</b>
              <label className="nf-btn-sm rw-file">
                <input
                  type="file"
                  accept=".txt,text/plain"
                  className="rw-file-input"
                  aria-label={`选择第 ${index + 1} 本参考书`}
                  onChange={(event) => void pickFile(index, event)}
                  disabled={busyAny}
                />
                {slot ? '换一本' : '选择文本文件'}
              </label>
              {slot && (
                <button type="button" className="nf-btn-sm" onClick={() => removeSlot(index)} disabled={busyAny}>
                  移除
                </button>
              )}
            </div>
            {slot ? (
              <>
                <label className="rw-field">
                  <span>书名</span>
                  <input
                    className="nf-input"
                    value={slot.title}
                    maxLength={100}
                    onChange={(event) => patchSlot(index, { title: event.target.value })}
                    disabled={busyAny}
                  />
                </label>
                <label className="rw-field">
                  <span>学习侧重</span>
                  <select
                    className="nf-select"
                    value={slot.role}
                    onChange={(event) => patchSlot(index, { role: event.target.value as ReferenceBookRole })}
                    disabled={busyAny}
                  >
                    {ROLE_OPTIONS.map((role) => (
                      <option key={role} value={role}>{referenceRoleLabel(role)}</option>
                    ))}
                  </select>
                </label>
                <p className="rw-slot-meta">
                  {slot.reading ? '正在读取…' : `${slot.chars.toLocaleString()} ${unit}`}
                </p>
                {slot.issue && <p className="rw-slot-issue" role="alert">{slot.issue}</p>}
              </>
            ) : (
              <p className="rw-slot-empty">{index === 0 ? '至少选择一本。' : '可选，用来补充文风或设定。'}</p>
            )}
          </div>
        ))}
      </div>
      <div className="rw-action-row">
        <label className="rw-field rw-count">
          <span>拆解参考章数</span>
          <input
            className="nf-input"
            type="number"
            min={REFERENCE_LIMITS.minChapters}
            max={REFERENCE_LIMITS.maxChapters}
            value={chapterCount}
            onChange={(event) => setChapterCount(Number(event.target.value))}
            disabled={busyAny}
          />
        </label>
        <button
          type="button"
          className="nf-btn pink"
          onClick={() => void analyze()}
          disabled={busyAny || uploadBlocked || analyzing}
        >
          {busy === 'analyze' ? <><span className="nf-spin" /> 正在上传…</> : '开始拆解'}
        </button>
        <small className="field-help">只拆解前 5–30 章的结构节拍；拆解在后台进行，可以离开本页。</small>
      </div>
    </section>
  );

  const renderProgress = (current: ReferenceBlueprint): JSX.Element => {
    const progress = current.progress;
    const total = progress?.total ?? 0;
    const percent = total > 0 ? Math.min(100, Math.round(((progress?.done ?? 0) / total) * 100)) : 6;
    return (
      <div className="rw-progress" role="status">
        <div className="rw-progress-text">
          <span className="nf-spin" />
          <span>
            正在{blueprintStageLabel(progress?.stage)}
            {total > 0 ? `（${progress?.done ?? 0}/${total}）` : ''}……
          </span>
        </div>
        <div className="rw-progress-bar" aria-hidden="true"><span style={{ width: `${percent}%` }} /></div>
        <small>通常需要几分钟；可以离开本页，回来后会自动接上进度。</small>
      </div>
    );
  };

  const renderPreview = (current: ReferenceBlueprint): JSX.Element => {
    const style = current.style_profile;
    const archetype = current.setting_archetype;
    const metrics = current.metrics;
    const degradedParts = [
      current.degraded.structure ? '结构骨架' : '',
      current.degraded.style ? '文风笔触' : '',
      current.degraded.archetype ? '人物与设定' : '',
    ].filter(Boolean);
    const bookTitles = current.books.map((book) => `《${book.title || '未命名参考书'}》`).join('、');
    return (
      <section className="rw-section" aria-labelledby="rw-preview-title">
        <header className="rw-section-head">
          <span>第二步</span>
          <h4 id="rw-preview-title">拆解结果</h4>
          <p>
            {`${bookTitles ? `来自${bookTitles}，` : ''}共拆解 ${current.chapters.length} 章；人名、地名与招式名已替换为占位符。`}
          </p>
        </header>
        {degradedParts.length > 0 && (
          <div className="nf-msg info">
            <span>ℹ</span>
            <span>模型不可用，以下为本地估算（{degradedParts.join('、')}），建议生成改写方案后再按你的想法修改。</span>
          </div>
        )}
        <div className="rw-grid">
          <article className="rw-card">
            <h5>文风画像</h5>
            <dl className="rw-dl">
              {STYLE_FIELDS.map(({ key, label }) => (
                <div key={key}><dt>{label}</dt><dd>{orDash(style[key])}</dd></div>
              ))}
            </dl>
            {style.techniques.length > 0 && (
              <div className="rw-chips" aria-label="可借鉴的技法">
                {style.techniques.map((item) => <span key={item}>{item}</span>)}
              </div>
            )}
            {style.avoid.length > 0 && <p className="rw-note">避免：{style.avoid.join('；')}</p>}
          </article>
          <article className="rw-card">
            <h5>文本指标</h5>
            <dl className="rw-dl">
              <div><dt>平均章长</dt><dd>{formatMetric(metrics.avg_chapter_chars)} {unit}</dd></div>
              <div><dt>平均句长</dt><dd>{formatMetric(metrics.avg_sentence_chars, 1)} {unit}</dd></div>
              <div><dt>平均段长</dt><dd>{formatMetric(metrics.avg_paragraph_chars, 1)} {unit}</dd></div>
              <div>
                <dt>对话占比</dt>
                <dd>{metrics.dialogue_ratio == null ? '—' : `${Math.round(metrics.dialogue_ratio * 100)}%`}</dd>
              </div>
            </dl>
          </article>
          <article className="rw-card">
            <h5>设定原型</h5>
            <dl className="rw-dl">
              <div><dt>世界类型</dt><dd>{orDash(archetype.world_type)}</dd></div>
              <div><dt>力量阶梯</dt><dd>{archetype.power_ladder.length ? archetype.power_ladder.join(' → ') : '—'}</dd></div>
              <div><dt>冲突引擎</dt><dd>{orDash(archetype.conflict_engine)}</dd></div>
              <div><dt>开局处境</dt><dd>{orDash(archetype.opening_situation)}</dd></div>
              <div><dt>成长循环</dt><dd>{orDash(archetype.growth_loop)}</dd></div>
            </dl>
          </article>
        </div>

        {current.character_slots.length > 0 && (
          <div className="rw-archetypes">
            <h5>人物原型</h5>
            <div className="rw-archetype-grid">
              {current.character_slots.map((slot, index) => (
                <article className="rw-archetype" key={`${slot.slot}-${index}`}>
                  <span className="rw-badge">{characterSlotLabel(slot.slot)}</span>
                  <p>{orDash(slot.function)}</p>
                  <dl className="rw-dl compact">
                    {slot.want && <div><dt>想要</dt><dd>{slot.want}</dd></div>}
                    {slot.need && <div><dt>真正需要</dt><dd>{slot.need}</dd></div>}
                    {slot.lie && <div><dt>自我谎言</dt><dd>{slot.lie}</dd></div>}
                    {slot.tension && <div><dt>张力</dt><dd>{slot.tension}</dd></div>}
                  </dl>
                </article>
              ))}
            </div>
          </div>
        )}

        {current.style_anchors.length > 0 && (
          <details className="rw-fold">
            <summary>脱敏范文（{current.style_anchors.length} 段）</summary>
            <div className="rw-anchors">
              {current.style_anchors.map((anchor) => (
                <details className="rw-anchor" key={anchor.key}>
                  <summary>
                    <span className="rw-badge">{anchor.emotion || '未标注情绪'}</span>
                    <span>{anchor.title || (anchor.chapter_no ? `第 ${anchor.chapter_no} 章摘录` : '摘录')}</span>
                    <small>{anchor.chars.toLocaleString()} {unit}</small>
                  </summary>
                  <p>{anchor.content}</p>
                </details>
              ))}
            </div>
          </details>
        )}

        {current.chapters.length > 0 && (
          <details className="rw-fold">
            <summary>逐章节拍（共 {current.chapters.length} 章）</summary>
            <ol className="rw-beats">
              <li className="rw-beat rw-beat-head" aria-hidden="true">
                <span>章</span>
                <span>本章功能</span>
                <span>极性 · 转折</span>
                <span>开篇 → 章末钩子</span>
                <span>情绪</span>
                <span>结构节拍</span>
              </li>
              {current.chapters.map((chapter) => (
                <li className="rw-beat" key={chapter.index}>
                  <span className="rw-beat-no">第 {chapter.index} 章</span>
                  <span><em>本章功能</em>{orDash(chapter.function)}</span>
                  <span>
                    <em>极性 · 转折</em>
                    {polarityLabel(chapter.polarity)} · {turningPointLabel(chapter.turning_point)}
                  </span>
                  <span>
                    <em>开篇 → 章末钩子</em>
                    {openingHookLabel(chapter.opening_hook_type)} → {endingHookLabel(chapter.hook_type)}
                  </span>
                  <span><em>情绪</em>{orDash(chapter.target_emotion)}</span>
                  <span>
                    <em>结构节拍</em>
                    {chapter.beats.length ? chapter.beats.join(' → ') : '—'}
                  </span>
                </li>
              ))}
            </ol>
          </details>
        )}
      </section>
    );
  };

  const renderAdaptations = (current: ReferenceBlueprint): JSX.Element => {
    const appliedIdx = current.applied?.adaptation_index ?? null;
    return (
      <section className="rw-section" aria-labelledby="rw-adapt-title">
        <header className="rw-section-head">
          <span>第三步</span>
          <h4 id="rw-adapt-title">换皮改写方案</h4>
          <p>保留参考书的节奏骨架，把人物、世界与冲突换成一个新故事。选中一套后可以逐项修改。</p>
        </header>
        <label className="rw-field">
          <span>改写要求（可选）</span>
          <textarea
            className="nf-textarea"
            rows={3}
            maxLength={MAX_HINTS}
            value={hints}
            onChange={(event) => setHints(event.target.value)}
            placeholder="例如：换成都市异能背景，主角是女法医，感情线淡一些。"
            disabled={busyAny}
          />
        </label>
        <div className="rw-action-row">
          <button type="button" className="nf-btn blue" onClick={() => void adapt()} disabled={busyAny}>
            {busy === 'adapt'
              ? <><span className="nf-spin" /> 生成中…</>
              : current.adaptations.length > 0 ? '重新生成 3 套改写方案' : '生成 3 套改写方案'}
          </button>
          <small className="field-help">{hints.length} / {MAX_HINTS}</small>
        </div>
        {current.degraded.adaptation && current.adaptations.length > 0 && (
          <div className="nf-msg info">
            <span>ℹ</span>
            <span>模型不可用，以下改写方案为本地模板；人物名字留空，建议按你的想法修改后再应用。</span>
          </div>
        )}

        {current.adaptations.length > 0 && (
          <div className="rw-plans">
            {current.adaptations.map((adaptation, index) => {
              const named = adaptation.characters.filter((character) => character.name.trim());
              return (
                <button
                  key={index}
                  type="button"
                  className={`rw-plan${selectedIdx === index ? ' selected' : ''}`}
                  aria-pressed={selectedIdx === index}
                  onClick={() => pick(index)}
                  disabled={busyAny}
                >
                  <span className="rw-plan-badge">
                    方案 {index + 1}{appliedIdx === index ? ' · 已应用' : ''}
                  </span>
                  <b>{adaptation.title || `改写方案 ${index + 1}`}</b>
                  {adaptation.summary && <span className="rw-plan-summary">{adaptation.summary}</span>}
                  <span className="rw-plan-row"><em>一句话设定</em>{orDash(adaptation.setting.premise)}</span>
                  <span className="rw-plan-row"><em>主线冲突</em>{orDash(adaptation.setting.main_conflict)}</span>
                  {adaptation.setting.power_ranks.length > 0 && (
                    <span className="rw-plan-row"><em>等级</em>{adaptation.setting.power_ranks.join(' → ')}</span>
                  )}
                  {named.length > 0 && (
                    <span className="rw-plan-row">
                      <em>人物</em>
                      {named.map((character) => `${characterSlotLabel(character.slot)}·${character.name}`).join('；')}
                    </span>
                  )}
                </button>
              );
            })}
          </div>
        )}

        {draft && selectedIdx !== null && (
          <div className="rw-editor">
            <div className="rw-editor-head">
              <b>✓ 已选方案 {selectedIdx + 1}</b>
              <span>{edited ? '已修改，应用时以这里为准。' : '可以直接修改，应用时以这里为准。'}</span>
            </div>
            <div className="rw-form">
              {SETTING_FIELDS.map(({ key, label, multiline }) => (
                <label className={`rw-field${multiline ? ' wide' : ''}`} key={key}>
                  <span>{label}</span>
                  {multiline ? (
                    <textarea
                      className="nf-textarea"
                      rows={2}
                      value={draft.setting[key]}
                      onChange={(event) => setSettingField(key, event.target.value)}
                      disabled={busyAny}
                    />
                  ) : (
                    <input
                      className="nf-input"
                      value={draft.setting[key]}
                      onChange={(event) => setSettingField(key, event.target.value)}
                      disabled={busyAny}
                    />
                  )}
                </label>
              ))}
              <label className="rw-field wide">
                <span>等级（每行一个，由弱到强）</span>
                <textarea
                  className="nf-textarea"
                  rows={4}
                  value={ranksText}
                  onChange={(event) => {
                    setRanksText(event.target.value);
                    setEdited(true);
                  }}
                  disabled={busyAny}
                />
              </label>
            </div>
            {draft.characters.length > 0 && (
              <div className="rw-people">
                <h5>人物</h5>
                {draft.characters.map((character, index) => (
                  <div className="rw-person" key={index}>
                    <span className="rw-badge">{characterSlotLabel(character.slot)}</span>
                    <label className="rw-field">
                      <span>新名字</span>
                      <input
                        className="nf-input"
                        maxLength={40}
                        value={character.name}
                        placeholder="留空则不新建人物"
                        onChange={(event) => setCharacterField(index, 'name', event.target.value)}
                        disabled={busyAny}
                      />
                    </label>
                    <label className="rw-field">
                      <span>身份</span>
                      <input
                        className="nf-input"
                        value={character.identity}
                        onChange={(event) => setCharacterField(index, 'identity', event.target.value)}
                        disabled={busyAny}
                      />
                    </label>
                  </div>
                ))}
              </div>
            )}
          </div>
        )}
      </section>
    );
  };

  const renderLaunch = (current: ReferenceBlueprint): JSX.Element => {
    const applied = current.applied;
    const report = applied?.report ?? null;
    const skipped = (report?.skipped ?? []).filter(containsChinese);
    return (
      <section className="rw-section rw-launch" aria-labelledby="rw-launch-title">
        <header className="rw-section-head">
          <span>第四步</span>
          <h4 id="rw-launch-title">应用并开始创作</h4>
          <p>应用会写入设定、等级与人物卡，并让接下来的章节对齐参考书节拍；已经写好的正文不会改动。</p>
        </header>

        {applied && (
          <div className="nf-msg ok rw-applied" role="status">
            <span>✓</span>
            <div>
              <b>
                {/* 重新生成方案后后端会把 adaptation_index 清空：此时已应用的是旧方案，不能指认成新列表里的某一套。 */}
                {`已应用改写方案${applied.adaptation_index != null ? ` · 方案 ${applied.adaptation_index + 1}` : ''}（从第 ${applied.start_chapter} 章起对齐参考书节拍）。`}
              </b>
              {report && (
                <p>
                  写入设定 {report.setting_keys.length} 项 · 等级 {report.power_ranks} 个 ·
                  人物 {report.entities_created + report.entities_reused} 个（新建 {report.entities_created}）·
                  人物卡 {report.character_cards} 张 · 文风锚点 {report.style_anchors} 条
                </p>
              )}
              {skipped.map((reason) => <p key={reason}>· {reason}</p>)}
            </div>
          </div>
        )}

        <label className="rw-rights">
          <input
            type="checkbox"
            checked={rightsConfirmed}
            onChange={(event) => setRightsConfirmed(event.target.checked)}
            disabled={busyAny}
          />
          <span>我确认拥有上传参考书摘录的使用权利，仅用作本项目文风参考</span>
        </label>
        {!rightsConfirmed && (
          <p className="field-help">未勾选时，脱敏范文不会写入文风锚点，只借鉴结构节奏与技法。</p>
        )}

        {backgroundRunning && (
          <div className="nf-msg info" role="status">
            <span>ℹ</span>
            <span>{BACKGROUND_RUN_HINT}</span>
          </div>
        )}

        <div className="rw-action-row rw-launch-row">
          <label className="rw-field rw-count">
            <span>连写章数</span>
            <input
              className="nf-input"
              type="number"
              min={1}
              max={MAX_AUTO_CHAPTERS}
              value={autoChapters}
              onChange={(event) => setAutoChapters(Number(event.target.value))}
              disabled={busyAny}
            />
          </label>
          <button type="button" className="nf-btn" onClick={() => void launch('guided')} disabled={!canLaunch}>
            {busy === 'guided' ? <><span className="nf-spin" /> 正在应用…</> : '应用并分步引导创作'}
          </button>
          <button type="button" className="nf-btn pink" onClick={() => void launch('autonomous')} disabled={!canLaunch}>
            {busy === 'autonomous'
              ? <><span className="nf-spin" /> 正在应用…</>
              : `应用并一键自动连写 ${launchChapters} 章`}
          </button>
        </div>
        <p className="field-help">
          {selectedIdx === null
            ? '先生成并选择一套改写方案。'
            : `分步引导：每个关键节点由你拍板。一键连写：后台连续写完 ${launchChapters} 章并自动确认设定，进度显示在下方定方向区。`}
        </p>
      </section>
    );
  };

  return (
    <div className="studio-panel reference-workbench">
      <div className="rw-intro">
        <p>只学参考书的结构节奏与写法，人物、地名和情节都会换成你自己的。</p>
        {blueprint && (
          <span className={`rw-status ${blueprint.status}`}>{blueprintStatusLabel(blueprint.status)}</span>
        )}
      </div>

      {loading ? (
        <div className="nf-loading"><span className="nf-spin" /> 正在读取参考书记录…</div>
      ) : (
        <>
          {loadError && (
            <div className="nf-msg info"><span>ℹ</span><span>{loadError}</span></div>
          )}
          {blueprint && analyzing && renderProgress(blueprint)}
          {pollError && analyzing && (
            <div className="nf-msg err" role="alert"><span>⚠</span><span>{pollError}</span></div>
          )}
          {blueprint && status === 'failed' && (
            <div className="nf-msg err" role="alert">
              <span>⚠</span>
              <span>拆解失败：{chineseOr(blueprint.error, '拆解没有完成，请重新上传参考书后再试。')}</span>
            </div>
          )}

          {!blueprint || status === 'failed' ? uploadPanel : !analyzing && (
            <details className="rw-fold rw-reupload">
              <summary>换一批参考书重新拆解</summary>
              {uploadPanel}
            </details>
          )}

          {blueprint && ready && (
            <>
              {renderPreview(blueprint)}
              {renderAdaptations(blueprint)}
              {renderLaunch(blueprint)}
            </>
          )}

          {error && (
            <div className="nf-msg err" role="alert"><span>⚠</span><span>{error}</span></div>
          )}
        </>
      )}

      <ConfirmDialog
        open={pendingConfirm !== null}
        kicker="参考书工作台 · 未保存修改"
        title={pendingConfirm?.kind === 'adapt' ? '重新生成改写方案？' : '切换改写方案？'}
        description={
          pendingConfirm?.kind === 'adapt'
            ? '重新生成会替换当前方案，已编辑的内容将丢失。确定吗？'
            : '切换方案会丢弃当前编辑的内容。确定吗？'
        }
        confirmLabel={pendingConfirm?.kind === 'adapt' ? '确认重新生成' : '确认切换'}
        busyLabel={pendingConfirm?.kind === 'adapt' ? '生成中…' : undefined}
        cancelLabel="取消"
        busy={busy === 'adapt'}
        onCancel={() => {
          if (busy !== 'adapt') setPendingConfirm(null);
        }}
        onConfirm={handleConfirmDiscard}
      />
    </div>
  );
}
