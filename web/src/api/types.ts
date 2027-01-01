// zi API types — mirror of backend Pydantic models.
// Keep field names/shapes in sync with the backend; see SHARED CONTRACT.

export interface HealthResponse {
  status: string;
  version: string;
}

export type ContentLanguage = 'zh-CN' | 'en-US' | 'en-GB';
export type TargetMarket = 'cn_web' | 'global_english' | 'us' | 'uk';
export type PublicationFormat = 'web_serial' | 'novel';

export interface GenreCatalogItem {
  id: string;
  label: string;
  description?: string | null;
  language?: string | null;
  market?: string | null;
  story_tags?: string[];
}

export interface WritingProfilePromptRules {
  pov?: string;
  tense?: string;
  pace?: string;
  prose_density?: string;
  dialogue_density?: string;
  [key: string]: unknown;
}

export interface WritingProfileQualityRules {
  chapter_word_range?: [number, number] | number[];
  [key: string]: unknown;
}

export interface WritingProfileCatalogItem {
  id: string;
  version: string;
  name: string;
  description?: string | null;
  preview?: string | null;
  language: string;
  market: string;
  format: string;
  primary_genre?: string | null;
  compatible_genres?: string[];
  story_tags?: string[];
  default_story_tags?: string[];
  audience_rating?: string | null;
  prompt_rules: WritingProfilePromptRules;
  quality_rules: WritingProfileQualityRules;
  prompt_version?: string | null;
}

export interface WritingProfileSummary {
  id?: string;
  display_name?: string;
  version?: number;
  content_language?: string;
}

export interface WritingProfileSelection {
  content_language: ContentLanguage | string;
  target_market: TargetMarket | string;
  publication_format: PublicationFormat | string;
  primary_genre?: string | null;
  story_tags: string[];
  audience_rating?: string | null;
  content_warnings: string[];
  writing_profile_id: string;
  writing_profile_version: number;
  writing_profile_overrides: Record<string, unknown>;
  writing_profile_effective_from_chapter?: number | null;
}

export interface WritingProfileVersion extends WritingProfileSelection {
  created_at?: string | null;
  changed_by?: string | null;
  change_reason?: string | null;
  prompt_version?: string | null;
}

export interface ProjectWritingProfileResponse extends WritingProfileSelection {
  project_id?: string;
  profile?: WritingProfileCatalogItem | null;
  history: WritingProfileVersion[];
}

export interface ProjectWritingProfilePatch {
  content_language?: ContentLanguage | string;
  target_market?: TargetMarket | string;
  publication_format?: PublicationFormat | string;
  primary_genre?: string | null;
  story_tags?: string[];
  audience_rating?: string | null;
  content_warnings?: string[];
  writing_profile_id?: string;
  writing_profile_overrides?: Record<string, unknown>;
  effective_from_chapter?: number | null;
  confirm_high_risk?: boolean;
  change_reason?: string | null;
  changed_by?: string;
}

// 情节设定（手填或生成的候选）；与后端 PlotSetting 逐字段镜像。
export interface PlotSetting {
  genre: string;
  premise?: string | null;
  world_setting?: string | null;
  power_system?: string | null;
  power_ranks: string[];
  protagonist?: string | null;
  main_conflict?: string | null;
  opening_hook?: string | null;
  target_audience?: string | null;
  tone?: string | null;
}

export interface SettingSuggestRequest {
  name?: string | null;
  genre?: string | null;
  hints?: string | null;
  n?: number;
  locked?: PlotSetting | null;
  locked_fields?: string[];
  field?: string | null;
  avoid?: string[];
  content_language?: ContentLanguage | string;
  target_market?: TargetMarket | string;
  publication_format?: PublicationFormat | string;
  primary_genre?: string | null;
  story_tags?: string[];
  audience_rating?: string | null;
  content_warnings?: string[];
  writing_profile_id?: string | null;
  writing_profile_overrides?: Record<string, unknown> | null;
}

export interface SettingSuggestResponse {
  candidates: PlotSetting[];
  degraded: boolean;
  tier_used?: string | null;
}

export interface ProjectCreateRequest {
  name?: string;
  genre?: string;
  power_system?: string | null;
  config_overrides?: Record<string, unknown> | null;
  setting?: PlotSetting | null;
  content_language?: ContentLanguage | string;
  target_market?: TargetMarket | string;
  publication_format?: PublicationFormat | string;
  primary_genre?: string | null;
  story_tags?: string[];
  audience_rating?: string | null;
  content_warnings?: string[];
  writing_profile_id?: string | null;
  writing_profile_overrides?: Record<string, unknown> | null;
}

export interface ProjectResponse {
  project_id: string;
  name: string;
  genre: string;
  db_path: string;
  created_at: string;
  chapter_count: number;
  canon_fact_count: number;
  archived: boolean;
  power_system?: string | null;
  premise?: string | null;
  content_language?: ContentLanguage | string;
  target_market?: TargetMarket | string;
  publication_format?: PublicationFormat | string;
  primary_genre?: string | null;
  story_tags?: string[];
  audience_rating?: string | null;
  content_warnings?: string[];
  writing_profile_id?: string | null;
  writing_profile_version?: number | null;
  writing_profile_effective_from_chapter?: number | null;
  writing_profile_name?: string | null;
  writing_profile_summary?: WritingProfileSummary | string | null;
  latest_session?: AgentSessionSummary | null;
  active_import_job?: ColdStartJobInfo | null;
}

export interface BibleRenderResponse {
  content: string;
  rendered_from: Record<string, unknown>;
  is_readonly: true;
}

export interface FactHit {
  id: string;
  snippet: string;
  chapter: number;
}

export interface SearchFactsResponse {
  hits: FactHit[];
  mode: string;
}

export interface StateQueryRequest {
  as_of_chapter: number;
  entity_filter?: string[] | null;
}

export interface WorldStateSnapshot {
  as_of_chapter: number;
  power_ranks: Record<string, string>;
  knowledge_edges: unknown[];
  timeline_events: unknown[];
  item_ownership: Record<string, unknown>;
  gimmick_rules: unknown[];
  numeric_facts: Record<string, unknown>;
}

export interface PipelineRunRequest {
  chapter_no: number;
  chapter_goal?: string;
  entity_ids?: string[] | null;
  keyword_query?: string | null;
  mode?: 'human_gate' | 'auto_promote' | 'hybrid' | null;
  budget_max_tokens?: number | null;
  budget_max_usd?: number | null;
  n_candidates?: number | null;
  quality_check?: boolean | null;
}

export interface PipelineRunRecord {
  run_id: string;
  chapter: number;
  status: 'running' | 'completed' | 'crashed' | string;
  started_at: string;
  finished_at?: string | null;
  word_count?: number | null;
  quality_score?: number | null;
  tokens_spent?: number | null;   // 逐章成本（v11）
  usd_spent?: number | null;
  batch_id?: string | null;       // v22/F6: 多章连写批次；单章流程为 null
}

// M7: 补丁式修订统计（kind: revise | polish）
export interface PatchStatsEntry {
  rounds: number;
  patches: number;
  applied: number;
  failed: number;
}
export type PatchStats = Record<string, PatchStatsEntry>;

export interface PipelineRunDetail extends PipelineRunRecord {
  draft_text: string;
  draft_id?: string | null;
  draft_sha256?: string | null;
  draft_matches_current?: boolean | null;
  candidates_truncated?: boolean;
  candidates: CandidateInfo[];
  winner_index?: number | null;
  selected_by?: 'auto' | 'human' | string | null;
  patch_stats?: PatchStats | null;
  quality_dimensions?: Record<string, number> | null;  // {hook,pacing,character,prose}
  state_degraded?: boolean;            // P1#11: 结算降级（正文已落袋，世界状态待修复）
  foreshadow_settle?: {                // P1#6: 伏笔结算报告
    mentions?: number; advances?: number; payoffs?: number;
    new_created?: string[]; rejected?: string[];
  } | null;
  plan_reconcile?: {                   // v16: 未来计划对账
    completed: string[];
    deferred: string[];
    divergence_score: number;
    needs_replan: boolean;
  } | null;
  alignment_report?: AlignmentReport | null;
  recommended_plan_action?: PlanAction | null;
  quality_gate?: {                     // v22/F4: 质量门结论（含当时阈值）
    low: boolean;
    reasons: string[];                 // 未过线项，如 "hook 4<5"
    mode: string;
    gate_mode?: string;
    min_score?: number;
    dimension_min?: Record<string, number>;
  } | null;
  judge_disagreement?: boolean | null; // v22/F4: 评委正反两序胜者不一致（null=未做两序校验）
}

// v16: Choice-driven Author Agent
export type AgentInteractionMode = 'guided' | 'copilot' | 'autonomous';
export type AgentStage =
  | 'bootstrap'
  | 'story_plan'
  | 'volume_plan'
  | 'chapter_route'
  | 'chapter_action'
  | 'draft_choice'
  | 'post_chapter'
  | 'finished'
  | string;

export interface AgentStartRequest {
  interaction_mode?: AgentInteractionMode;
  actor?: string;
  governance_mode?: 'human_gate' | 'auto_promote' | 'hybrid';
  hints?: string | null;
  planning_horizon?: number;
  auto_chapters?: number;
  background?: boolean;   // 后台线程连续推进；接口立即返回，前端轮询会话
}

export interface AgentChoiceRequest {
  action: 'select' | 'auto' | 'reroll';
  option_id?: string | null;
  hints?: string | null;
}

export interface AgentDecisionOption {
  id: string;
  decision_id: string;
  option_index: number;
  title: string;
  summary: string;
  payload: Record<string, unknown>;
  rationale?: string | null;
  impact: Record<string, unknown>;
  score?: number | null;
  selected: boolean;
  created_at?: string;
}

export interface AgentDecision {
  decision_id: string;
  stage: AgentStage;
  scope_type: string;
  scope_id?: string | null;
  question: string;
  status: string;
  recommended_option_id?: string | null;
  selected_option_id?: string | null;
  context: Record<string, unknown>;
  options: AgentDecisionOption[];
}

export interface StoryMilestone {
  id: string;
  arc_id: string;
  title: string;
  summary: string;
  due_start_chapter?: number | null;
  due_end_chapter?: number | null;
  not_before_chapter?: number | null;
  status: string;
  completed_chapter?: number | null;
  target_state?: Record<string, unknown>;
}

export interface StoryArc {
  id: string;
  arc_type: string;
  title: string;
  summary: string;
  objective?: string | null;
  start_chapter: number;
  end_chapter?: number | null;
  priority: number;
  status: string;
  milestones: StoryMilestone[];
}

export interface StoryMapChapter {
  chapter: number;
  title?: string | null;
  goal?: string | null;
  hook_text?: string | null;
  status: string;
  plan_version: number;
  locked: number | boolean;
  source_decision_id?: string | null;
}

export interface StoryMap {
  plan?: {
    id: string;
    version: number;
    title: string;
    premise?: string | null;
    ending_direction?: string | null;
    phase_summary?: string | null;
    status: string;
  } | null;
  arcs: StoryArc[];
  volumes: VolumeInfo[];
  chapters: StoryMapChapter[];
}

export type AgentSessionListView = 'full' | 'summary';

export interface AgentSessionSummary {
  session_id: string;
  project_id: string;
  interaction_mode: AgentInteractionMode;
  stage: AgentStage;
  status: 'running' | 'awaiting_choice' | 'finished' | string;
  state: Record<string, unknown> & {
    current_chapter?: number | null;
    chapters_generated?: number;
    auto_chapters?: number;
    last_run_id?: string | null;
    last_error?: string | null;
  };
  error?: string | null;
  running_in_background?: boolean;
}

// 参考书拆解 + 换皮改写（Reference Blueprint）；字段与后端 data_json 一一对应。
export type ReferenceBookRole = 'all' | 'structure' | 'style' | 'setting';
export type ReferenceBlueprintStatus = 'analyzing' | 'analyzed' | 'failed' | 'applied';
export type ReferencePolarity = '+' | '-' | '±';
export type ReferenceTurningPoint = 'action' | 'revelation';

export interface ReferenceBookInput {
  title: string;
  text: string;
  role?: ReferenceBookRole;
}

export interface ReferenceAnalyzeRequest {
  books: ReferenceBookInput[];
  blueprint_chapters?: number;   // 5–30，默认 20
}

export interface ReferenceBookInfo {
  index: number;
  title: string;
  role: ReferenceBookRole;
  chars: number;
  chapters_total: number;
}

export interface ReferenceProgress {
  stage: string;                 // structure | style | archetype | done
  done: number;
  total: number;
}

export interface ReferenceMetrics {
  avg_chapter_chars: number | null;
  avg_sentence_chars: number | null;
  dialogue_ratio: number | null;
  avg_paragraph_chars: number | null;
}

export interface ReferenceStyleProfile {
  narrative_pov: string;
  sentence_rhythm: string;
  dialogue_style: string;
  chapter_end_habit: string;
  payoff_pattern: string;
  techniques: string[];
  avoid: string[];
}

export interface ReferenceStyleAnchor {
  key: string;
  book_index: number;
  chapter_no: number | null;
  emotion: string;
  title: string;
  content: string;               // 已脱敏摘录
  chars: number;
}

export interface ReferenceCharacterSlot {
  slot: string;                  // protagonist | rival | ally | mentor | love_interest | antagonist | other
  function: string;
  lie: string;
  want: string;
  need: string;
  tension: string;
}

export interface ReferenceSettingArchetype {
  world_type: string;
  power_ladder: string[];
  conflict_engine: string;
  opening_situation: string;
  growth_loop: string;
}

export interface ReferenceChapterBeat {
  index: number;
  function: string;
  polarity: ReferencePolarity | null;
  turning_point: ReferenceTurningPoint | null;
  opening_hook_type: string;
  hook_type: string;
  target_emotion: string;
  beats: string[];
  summary: string;
}

export interface ReferenceAdaptationSetting {
  premise: string;
  world_setting: string;
  power_system: string;
  protagonist: string;
  main_conflict: string;
  opening_hook: string;
  target_audience: string;
  tone: string;
  power_ranks: string[];
}

export interface ReferenceAdaptationCharacter {
  slot: string;
  name: string;                  // 新名字；为空时应用不建人物
  identity: string;
  lie: string;
  want: string;
  need: string;
  relation: string;
}

export interface ReferenceChapterGoal {
  index: number;
  goal: string;
}

export interface ReferenceAdaptation {
  title: string;
  summary: string;
  setting: ReferenceAdaptationSetting;
  characters: ReferenceAdaptationCharacter[];
  chapter_goals: ReferenceChapterGoal[];
}

export interface ReferenceApplyReport {
  setting_keys: string[];
  power_ranks: number;
  entities_created: number;
  entities_reused: number;
  character_cards: number;
  style_anchors: number;
  skipped: string[];
  start_chapter: number;
}

export interface ReferenceAppliedInfo {
  adaptation_index: number | null;
  start_chapter: number;
  applied_at: string | null;
  report: ReferenceApplyReport | null;
}

export interface ReferenceDegraded {
  structure: boolean;
  style: boolean;
  archetype: boolean;
  adaptation: boolean;
  reasons: Record<string, string | null>;
}

export interface ReferenceBlueprint {
  id: string;
  status: ReferenceBlueprintStatus;
  error: string | null;
  created_at: string | null;
  updated_at: string | null;
  content_language: string;
  blueprint_chapters: number;
  progress: ReferenceProgress | null;
  books: ReferenceBookInfo[];
  metrics: ReferenceMetrics;
  style_profile: ReferenceStyleProfile;
  style_anchors: ReferenceStyleAnchor[];
  character_slots: ReferenceCharacterSlot[];
  setting_archetype: ReferenceSettingArchetype;
  chapters: ReferenceChapterBeat[];
  adaptations: ReferenceAdaptation[];
  rewrite_hints: string | null;
  applied: ReferenceAppliedInfo | null;
  degraded: ReferenceDegraded;
}

export interface ReferenceAdaptRequest {
  rewrite_hints?: string | null;   // ≤2000
}

export interface ReferenceApplyRequest {
  adaptation_index?: number | null;
  adaptation?: ReferenceAdaptation | null;   // 编辑后的完整方案；与 index 同传时替换该套
  rights_confirmed?: boolean;
}

export interface ReferenceApplyResponse {
  blueprint: ReferenceBlueprint;
  report: ReferenceApplyReport;
}

// meta_kv["reference_blueprint_json"]：已应用蓝图（后端规划/起草的读取入口，前端只作类型参考）。
export interface AppliedReferenceBlueprint {
  id: string;
  applied_at: string;
  content_language: string;
  start_chapter: number;
  style_profile: ReferenceStyleProfile;
  metrics: ReferenceMetrics;
  setting_archetype: ReferenceSettingArchetype;
  characters: ReferenceAdaptationCharacter[];
  chapters: Array<{
    index: number;
    chapter: number;               // = start_chapter + index - 1
    goal: string;
    function: string;
    polarity: ReferencePolarity | null;
    turning_point: ReferenceTurningPoint | null;
    opening_hook_type: string;
    hook_type: string;
    target_emotion: string;
    beats: string[];
  }>;
}

export interface AgentSessionResponse extends AgentSessionSummary {
  decision?: AgentDecision | null;
  last_decision?: AgentDecision | null;
  story_map: StoryMap;
}

export interface CandidateInfo {
  index: number;
  draft_text: string;
  length: number;
  score?: number | null;
  hard_blocks: number;
  is_winner: boolean;
  proposal_count: number;
  continuity_blocks?: number;
  plan_blocks?: number;
  contract_score?: number | null;
  arc_progress_score?: number | null;
  quality_score?: number | null;
}

// P2#13 卷级 Objective/KR
export interface KeyResult {
  id: string;
  text: string;
  status: 'pending' | 'met' | 'partial' | 'missed' | string;
  evidence: string;
}

export interface VolumeInfo {
  id: string;
  volume_no: number;
  title: string;
  synopsis?: string | null;
  start_chapter?: number | null;
  end_chapter?: number | null;
  status: string;
  created_at: string;
  objective?: string | null;
  key_results: KeyResult[];
}

export interface VolumeCreateRequest {
  volume_no: number;
  title: string;
  synopsis?: string | null;
  start_chapter?: number | null;
  end_chapter?: number | null;
  objective?: string | null;
  key_results?: (string | Partial<KeyResult>)[] | null;
}

export interface VolumeUpdateRequest {
  title?: string | null;
  synopsis?: string | null;
  start_chapter?: number | null;
  end_chapter?: number | null;
  status?: 'writing' | 'completed' | 'archived' | null;
  objective?: string | null;
  key_results?: (string | Partial<KeyResult>)[] | null;
}

export interface SettleKrResponse {
  settled: boolean;
  reason?: string;
  objective?: string;
  met?: number;
  partial?: number;
  missed?: number;
  results?: KeyResult[];
}

// POST-v15 P2#6 设定→卷向导
export interface VolumeWizardRequest {
  volume_span?: number;
  plan_chapters?: number;
  hints?: string | null;
}

export interface VolumeWizardResponse {
  volume: VolumeInfo;
  plan?: VolumePlanResponse | null;
  tier_used?: string | null;
  degraded: boolean;
}

// 项目级记忆管线设置。env_overrides 中的字段由服务端环境变量接管，
// Studio 只展示其最终生效值，不允许误以为项目设置可以覆盖运维配置。
export interface MemorySettings {
  enable_l2: boolean;
  enable_vector: boolean;
  enable_l3: boolean;
  enable_summaries: boolean;
  l2_every_n_chapters: number;
  l2_max_scenes_per_chapter: number;
  vector_top_k: number;
  summary_window_chapters: number;
  embedding_provider: string;
  embedding_model: string;
  env_overrides: string[];
}

export interface MemorySettingsPatch {
  enable_l2?: boolean;
  enable_vector?: boolean;
  enable_l3?: boolean;
  enable_summaries?: boolean;
  l2_every_n_chapters?: number;
  l2_max_scenes_per_chapter?: number;
  vector_top_k?: number;
  summary_window_chapters?: number;
}

export interface MemoryLayerHealth {
  rows: number;
  chapters: number;
  completed_chapters: number;
  coverage_pct: number;
  details: Record<string, number | string | boolean | null>;
}

export interface MemoryHealth {
  latest_chapter: number;
  settings: Record<string, unknown>;
  layers: {
    l0: MemoryLayerHealth;
    l1: MemoryLayerHealth;
    l2: MemoryLayerHealth;
    summaries: MemoryLayerHealth;
    [key: string]: MemoryLayerHealth;
  };
  warnings: string[];
}

export interface MemoryRebuildRequest {
  rebuild_l0?: boolean;
  rebuild_l1?: boolean;
  rebuild_l2?: boolean;
  rebuild_vectors?: boolean;
  force?: boolean;
}

export interface MemoryRebuildResult {
  l0?: Record<string, unknown>;
  l1?: Record<string, unknown>;
  l2?: Record<string, unknown>;
  vectors?: Record<string, unknown>;
  health?: MemoryHealth;
  [key: string]: unknown;
}

export interface MemoryRebuildResponse {
  result: MemoryRebuildResult;
}

export interface PlannedBeat {
  seq: number;
  beat_type: string;
  summary: string;
  value_axis?: string | null;
  arc_id?: string | null;
  constraint_level?: 'soft' | 'hard' | string | null;
  source_decision_id?: string | null;
}

export interface ChapterCard {
  chapter: number;
  title?: string | null;
  goal?: string | null;
  hook_text?: string | null;
  status: string;
  // P1#7 细纲契约
  target_emotion?: string | null;
  opening_hook_type?: string | null;
  hook_type?: string | null;
  expectation_score?: number | null;
  plan_version?: number;
  locked?: number | boolean;
  source_decision_id?: string | null;
  beats: PlannedBeat[];
}

// 大纲闭环：章节契约、实际结果、偏航报告和 append-only 计划版本。
export type ContractItem = string | {
  id?: string;
  text?: string;
  label?: string;
  status?: 'pending' | 'met' | 'missed' | string;
  evidence?: string | null;
};

export interface ChapterContract {
  chapter: number;
  title?: string | null;
  goal?: string | null;
  plan_version_id?: string | null;
  current_plan_version_id?: string | null;
  plan_version?: number;
  locked?: boolean | number;
  premise?: string | null;
  ending_direction?: string | null;
  volume?: {
    volume_no?: number;
    title?: string | null;
    objective?: string | null;
    key_results?: KeyResult[];
  } | null;
  arc_targets: ContractItem[];
  volume_kr_targets: ContractItem[];
  milestone_targets: ContractItem[];
  must_advance: ContractItem[];
  must_resolve: ContractItem[];
  must_include_entities: ContractItem[];
  must_not_reveal: ContractItem[];
  must_not_resolve: ContractItem[];
  forbidden_state_changes: ContractItem[];
  target_state: Record<string, unknown>;
  success_criteria: ContractItem[];
  target_emotion?: string | null;
  opening_hook_type?: string | null;
  hook_type?: string | null;
  expectation_score?: number | null;
  beats: PlannedBeat[];
}

export interface EvidenceSpan {
  label?: string | null;
  quote?: string | null;
  start?: number | null;
  end?: number | null;
  confidence?: number | null;
}

export interface ChapterActuals {
  id?: string;
  chapter: number;
  events: unknown[];
  state_changes: unknown[];
  completed_beats: unknown[];
  arc_progress: unknown[];
  revealed_information: unknown[];
  unresolved_promises: string[];
  involved_entities: string[];
  evidence_spans: EvidenceSpan[];
}

export type PlanAction = 'keep' | 'patch' | 'replan' | 'pause';
export type DivergenceLevel = 'normal' | 'minor' | 'major' | 'severe';

export interface AlignmentReport {
  id?: string;
  chapter: number;
  plan_version_id?: string | null;
  actuals_id?: string | null;
  goal_score: number;
  beat_score: number;
  arc_score: number;
  volume_score: number;
  reveal_score: number;
  divergence_score: number;
  level?: DivergenceLevel | string;
  decision?: string | null;
  recommended_plan_action?: PlanAction | null;
  hard_reveal?: boolean;
  detail?: Record<string, unknown>;
  evidence_spans?: EvidenceSpan[];
  actuals?: ChapterActuals | null;
  created_at?: string | null;
}

export interface ChapterPlanVersion {
  id: string;
  chapter: number;
  version: number;
  payload: Record<string, unknown>;
  status: 'candidate' | 'active' | 'superseded' | 'executed' | 'abandoned' | string;
  source_decision_id?: string | null;
  based_on_chapter?: number | null;
  reason?: string | null;
  divergence_score?: number | null;
  created_at: string;
}

export interface ChapterDraft {
  chapter: number;
  draft_id?: string | null;
  revision_id?: string | null;
  revision_round?: number | null;
  draft_text: string;
  word_count?: number | null;
  status?: string | null;
  sha256?: string | null;
  created_at?: string | null;
  updated_at?: string | null;
  alignment_status?: string | null;
  restored_from_revision_id?: string | null;
}

export interface ChapterDraftUpdateRequest {
  draft_text: string;
  base_revision_id: string | null;
}

export interface ChapterDraftRevisionSummary {
  revision_id: string;
  revision_round: number;
  word_count: number;
  status: string;
  sha256: string;
  created_at: string;
  is_current: boolean;
}

export interface ChapterDraftRevisionListResponse {
  chapter: number;
  total: number;
  limit: number;
  offset: number;
  revisions: ChapterDraftRevisionSummary[];
}

export interface ChapterDraftRevisionDetail extends ChapterDraftRevisionSummary {
  chapter: number;
  draft_text: string;
}

export interface ChapterDraftRestoreRequest {
  base_revision_id: string | null;
}

export interface DraftSearchMatch {
  line_no: number;
  column: number;
  start_offset: number;
  end_offset: number;
  match_text: string;
  snippet: string;
  snippet_match_start: number;
  snippet_match_end: number;
}

export interface DraftSearchChapterGroup {
  chapter: number;
  title?: string | null;
  revision_id: string;
  revision_round: number;
  match_count: number;
  matches: DraftSearchMatch[];
}

export interface DraftSearchOptions {
  case_sensitive?: boolean;
  whole_word?: boolean;
  chapter_from?: number | null;
  chapter_to?: number | null;
  limit?: number;
  offset?: number;
}

export interface DraftSearchResponse {
  query: string;
  case_sensitive: boolean;
  whole_word: boolean;
  chapter_from: number | null;
  chapter_to: number | null;
  search_mode: 'fts_narrowed' | 'l0_scan';
  total_matches: number;
  total_chapters: number;
  returned_matches: number;
  truncated: boolean;
  limit: number;
  offset: number;
  chapters: DraftSearchChapterGroup[];
}

export interface DraftReplaceSnippet {
  line_no: number;
  before: string;
  after: string;
}

export interface DraftReplaceChapterResult {
  chapter: number;
  title?: string | null;
  base_revision_id: string;
  base_revision_round: number;
  new_revision_id: string | null;
  new_revision_round: number | null;
  replacement_count: number;
  snippets: DraftReplaceSnippet[];
}

export interface DraftReplaceRequest {
  query: string;
  replacement: string;
  case_sensitive?: boolean;
  whole_word?: boolean;
  chapter_from?: number | null;
  chapter_to?: number | null;
  chapters?: number[];
  exclude_chapters?: number[];
  dry_run: boolean;
  expected_base_revisions?: Record<string, string>;
  max_snippets_per_chapter?: number;
  max_total_snippets?: number;
}

export interface DraftReplaceResponse {
  dry_run: boolean;
  query: string;
  replacement: string;
  case_sensitive: boolean;
  whole_word: boolean;
  total_replacements: number;
  affected_chapters: number;
  snippets_truncated: boolean;
  chapters: DraftReplaceChapterResult[];
}

export interface PlanningWindowGenerateRequest {
  start_chapter: number;
  horizon: number;
  hints?: string | null;
  candidate_count?: number;
}

export interface PlanningWindowCandidate {
  id?: string;
  title?: string | null;
  summary?: string | null;
  chapters: ChapterCard[];
  score?: number | null;
}

export interface GeneratedPlanWindow {
  decision_id: string;
  start_chapter: number;
  horizon: number;
  candidates: PlanningWindowCandidate[];
  recommended_option_id?: string | null;
}

export interface AppliedPlanWindow {
  decision_id: string;
  selected_option_id?: string | null;
  planned: number[];
  skipped?: number[];
  version_ids?: Record<string, string>;
}

export interface ChapterReplanRequest {
  mode: 'patch' | 'replan';
  horizon: number;
  preserve_locked: boolean;
  reason?: string | null;
  apply?: boolean;
}

export interface ChapterReplanResponse {
  action?: PlanAction;
  decision_id?: string | null;
  window?: GeneratedPlanWindow | null;
  alignment_report?: AlignmentReport | null;
  applied?: AppliedPlanWindow | null;
}

export interface VolumePlanResponse {
  volume_no: number;
  from_chapter: number;
  to_chapter: number;
  planned: ChapterCard[];
  skipped: number[];
  error?: string | null;
}

// SSE 事件类型
export interface SSEStageEvent {
  event: 'stage';
  stage: string;
  status: string;
  detail: Record<string, unknown>;
}

export interface SSEDoneEvent {
  event: 'done';
  run_id: string;
  chapter_no: number;
  draft_text: string;
  final_gate: string;
  tokens: number;
  usd: number;
  cache_read_tokens?: number;
  quality_score?: number | null;
  quality_dimensions?: Record<string, number> | null;
  alignment_report?: AlignmentReport | null;
  recommended_plan_action?: PlanAction | null;
  error?: string | null;
}

export interface SSEErrorEvent {
  event: 'error';
  message: string;
  type?: string;
}

export type SSEPipelineEvent = SSEStageEvent | SSEDoneEvent | SSEErrorEvent;

export interface PipelineStreamHandlers {
  onStage?: (e: SSEStageEvent) => void;
  onDone?: (e: SSEDoneEvent) => void;
  onError?: (e: SSEErrorEvent) => void;
}

export type PassageAction = 'rewrite' | 'expand' | 'shorten' | 'continue';

export interface PassageReviseRequest {
  action: PassageAction;
  selected_text: string;
  prefix_context: string;
  suffix_context: string;
  instruction?: string | null;
  base_revision_id: string | null;
}

export interface SSEPassageStageEvent {
  event: 'stage';
  stage: string;
  status: string;
  detail: Record<string, unknown>;
}

export interface SSEPassageResultEvent {
  event: 'result';
  action: PassageAction;
  chapter: number;
  proposed_text: string;
  base_revision_id?: string | null;
  tokens?: number;
  usd?: number;
  model?: string;
}

export interface SSEPassageDoneEvent {
  event: 'done';
  action: PassageAction;
  chapter: number;
  proposed_text: string;
  base_revision_id?: string | null;
  tokens: number;
  usd: number;
  cache_read_tokens?: number;
  model?: string;
}

export type SSEPassageEvent =
  | SSEPassageStageEvent
  | SSEPassageResultEvent
  | SSEPassageDoneEvent
  | SSEErrorEvent;

export interface PassageStreamHandlers {
  onStage?: (e: SSEPassageStageEvent) => void;
  onResult?: (e: SSEPassageResultEvent) => void;
  onDone?: (e: SSEPassageDoneEvent) => void;
  onError?: (e: SSEErrorEvent) => void;
}

export interface ReviewQueueItem {
  candidate_id: string;
  fact_type: string;
  risk_tier: string;
  status: string;
  reason?: string | null;
  proposal_json: string;
  source_chapter: number;
  created_at?: string | null;
}

export interface ApproveRequest {
  actor: string;
  note?: string | null;
  valid_from_chapter_override?: number | null;
}

export interface ApproveResponse {
  candidate_id: string;
  fact_id: string;
  new_status: 'canon';
}

export interface RejectRequest {
  actor: string;
  reason?: string;
}

export interface BatchApproveRequest {
  candidate_ids: string[];
  actor: string;
  require_no_conflict?: boolean;
}

export interface BatchApproveSkippedItem {
  candidate_id: string;
  reason: string;
}

export interface BatchApproveResponse {
  approved: ApproveResponse[];
  skipped: BatchApproveSkippedItem[];
}

export interface RevertRequest {
  actor: string;
  reason: string;
  revert_to_revision_id?: string | null;
}

export interface RevertResponse {
  fact_id: string;
  reverted_to: string;
  promotion_log_id: string;
}

// ── Cold-Start Manuscript Import (novelforge/app/models.py) ───────────────────

export interface ColdStartChapterInput {
  chapter_no: number;
  text: string;
}

export interface ColdStartImportRequest {
  full_text?: string | null;
  chapters?: ColdStartChapterInput[] | null;
  auto_promote_low_risk?: boolean;
  max_concurrency?: number;
  dry_run?: boolean;
  actor?: string;
}

export interface ColdStartSplitChapter {
  chapter_no: number;
  title: string;
  chars: number;
}

export interface ColdStartSplitPreview {
  chapters_total: number;
  chapters: ColdStartSplitChapter[];
}

export interface ColdStartJobInfo {
  job_id: string;
  project_id: string;
  status: 'running' | 'completed' | 'error' | string;
  chapters_total: number;
  chapters_done: number;
  proposals_extracted: number;
  dedup_dropped: number;
  candidates_created: number;
  auto_promoted: number;
  staged_low: number;
  queued_review: number;
  error?: string | null;
  started_at: string;
  finished_at?: string | null;
}

// ── Manuscript Export (Markdown / TXT / DOCX / EPUB) ──────────────────────────

export type ExportFormat = 'md' | 'txt' | 'docx' | 'epub';
export type ExportScope = 'book' | 'chapter' | 'bible';

export interface ExportProjectParams {
  format: ExportFormat;
  scope: ExportScope;
  chapter_no?: number;
  include_bible?: boolean;
}

export interface ExportDownloadResult {
  blob: Blob;
  filename: string;
  contentType: string;
}
