# 21. 选择式创作 Agent 与框架选型

## 21.1 产品目标

NovelForge 的主要交互不再要求作者先填写一整套背景、人物和故事线表单，而是：

1. Agent 根据已有设定或零输入生成 3 个可比较的全书方向；
2. 作者选择一个方案，或点击“让 AI 决定”；
3. Agent 继续生成卷方案与未来 3–10 章滚动路线（长输出模型最多 30 章，见 21.4）；
4. 选择后的章节路线成为锁定创作契约；
5. 正文生成同时读取历史 canon 与未来计划，但二者物理分离；
6. 每个决策点都可暂停、恢复、在提交前换一批方案，并可审计。已提交的历史决策不就地改写；后续调整通过新的 replan 决策留痕完成。

这是一条**阶段明确、状态有限、必须可恢复的人机协作工作流**，而不是一个可以自由调用大量工具、自己拆解任意任务的通用自治 Agent。

---

## 21.2 LangGraph 与 Deep Agents 对比

> 本节表格与“结论”记录 2026-07 的选型过程，保留作历史依据。运行时已于 2026-10-29 改为自有状态机，见本节末“2026-10-29 决策更新”。

Deep Agents 建立在 LangGraph 之上，重点提供 todo 规划、文件系统、子 Agent、长任务上下文管理和工具调用审批等通用自治能力。两者不是同一层级的完全替代品。

| 维度 | LangGraph | Deep Agents | NovelForge 需要 |
|---|---|---|---|
| 核心抽象 | 显式状态图、节点、边、interrupt/resume | 开放式任务规划、todo、工具与子 Agent | 显式创作阶段 |
| 人机协作 | 可在任意业务节点 `interrupt()`，用 `Command(resume=...)` 恢复 | 更偏工具调用前审批和通用 HITL | 每一步展示业务选项 |
| 可恢复性 | `thread_id` + checkpointer 精确恢复图状态 | 继承 LangGraph 的持久化能力 | 必须支持页面关闭后恢复 |
| 业务状态 | 可只保存控制流，把领域数据留在现有数据库 | 倾向把更多工作上下文交给 Agent runtime | NovelForge SQLite 必须是权威 |
| 自主规划 | 由产品显式定义阶段，行为可预测 | Agent 自己拆任务、写 todo、调用工具 | 主流程不需要自由拆解 |
| 多 Agent | 可按需组合，但不强制 | 子 Agent 是核心能力之一 | 当前会增加成本和调试复杂度 |
| 典型用途 | 审批流、客服流、创作向导、确定性工作流 | 研究、编码、资料整理、开放式长任务 | 前者为主，后者为可选扩展 |

### 结论（2026-07-11）

**核心运行时选择 LangGraph。**

原因不是 Deep Agents 能力不足，而是它的默认能力集合大于当前产品问题。NovelForge 的关键价值是“作者始终知道现在在决定什么、选择会影响哪里、之后能否恢复”，显式状态图比开放式 todo/子 Agent 更容易保证：

- 决策点稳定；
- 成本上限明确；
- 不会在后台无限循环；
- 每一步都可审计；
- 未来计划不会误写成已发生事实；
- 前端能直接渲染业务状态，而不必解释自由文本执行轨迹。

**Deep Agents 保留为后续可选模块，不作为主创作循环。** 适合的扩展位置包括：

- 为历史/科幻题材做资料研究并返回引用包；
- 并行探索若干完全不同的长线分支；
- 从资料目录整理世界观候选；
- 让独立“研究员”或“分支策划”子 Agent 产出候选，再交回主运行时的决策节点。

这些模块只能产出提案或选项，不能绕过 NovelForge 的决策表、Canon Gate 或 World State。

### 2026-10-29 决策更新：移除 LangGraph，AGY 作为 LLM provider 接入

本次评估的问题是：能否用 Google Antigravity SDK（`google-antigravity`，下称 AGY）替换 LangGraph。核对 AGY 0.1.23 源码后的结论是**不能直接替换，二者不在同一层**：

- LangGraph 在 NovelForge 里从不调用模型，只负责控制流：生成选项后暂停等作者选择，恢复后执行，每一步进度写入 SQLite，服务重启后从原处继续。
- AGY 解决的是另一件事：让 Gemini 在一个工具循环里反复思考、调用工具（内置文件/命令工具、MCP、策略）。它的人机交互是工具调用前的审批回调（`policy.ask_user` 的 handler 在进程内等待），`conversation_id` + `save_dir` 能恢复对话历史；但它没有“在任意业务节点暂停、进程重启后按业务状态继续”的持久化人机流程。

因此决策为：

1. **运行时去掉 LangGraph，暂停与恢复由 NovelForge 自己实现**：一个 `prepare → choose → apply` 三节点持久化状态机加 `agent_checkpoints` 表（见 21.3）。产品形态不变——显式阶段、决策点稳定、可恢复、可审计，上面的“结论”中这些理由依然成立，变化的只是实现。
2. **AGY 以 LLM provider 身份接入**：`NOVELFORGE_PROVIDER=agy`，与 Gemini REST provider 并列，可在同一套流程上对比两条路径的生成效果（见 21.4）。状态机不依赖 AGY。
3. Deep Agents 的扩展位定位不变，产出交回自有状态机的决策节点。

代价：AGY 每个平台的 wheel 都自带编译好的 `localharness` 二进制（本机 macOS 安装后约 118MB），SDK 仍处 0.1.x，依赖锁在 `>=0.1.23,<0.2`。

---

## 21.3 当前运行时结构

主流程的业务阶段不变：

```mermaid
flowchart LR
  A[story_plan 全书路线] --> B[volume_plan 卷路线]
  B --> C[chapter_route 未来章节窗口]
  C --> D[chapter_action 生成或重排]
  D --> E[draft_choice 候选正文]
  E --> F[post_chapter 继续或重排]
  F --> C
  F --> G[finished 保存退出]
```

驱动这些阶段的是 `novelforge/app/agent_runtime.py` 里的三节点状态机，每个阶段走一轮：

```mermaid
flowchart LR
  P[prepare 推断阶段并生成 decision_set] --> C{choose}
  C -- 作者选择 / AI 代选 / 换一批 --> A[apply 写业务表并推进阶段]
  C -- 等待作者 --> W[暂停：next_node=choose]
  A --> P
  A --> X[finished：next_node=NULL]
```

实现要点：

- `prepare` 推断当前阶段并创建结构化 `decision_set` 返回前端；`choose` 在 guided/copilot 下没有答案时暂停，autonomous 下自动代选（安全出口仍按确定性规则），只有 `post_chapter` 报 `recommended_plan_action=pause`（严重偏航或提前揭底）时才把控制权交还作者；`apply` 执行选择、写入业务表并决定下一阶段，`reroll` 则作废当前决策、回到 `prepare` 换一批；
- 控制流状态存在项目库的 `agent_checkpoints` 表：

  ```sql
  CREATE TABLE IF NOT EXISTS agent_checkpoints (
      session_id  TEXT PRIMARY KEY,
      state_json  TEXT NOT NULL CHECK(json_valid(state_json)),
      next_node   TEXT,          -- 'prepare' | 'choose'；会话结束为 NULL
      updated_at  TEXT NOT NULL DEFAULT (datetime('now'))
  )
  ```

  该表在首次使用时惰性创建，不进迁移，`SCHEMA_VERSION` 仍为 22。早期建出的表可能多两列已废弃的 AGY 列，读写只用上面这几列，无需迁移。
  原计划给每个会话绑定一个 AGY 对话（`<project_dir>/agy_sessions/<session_id>` 存档加 `conversation_id`），这里有意没有实现：状态机是确定性的，不消费 AGY 的对话历史；而如果规划、评委、正文共用同一段对话，F4 正反两序评委就会看到彼此的输出，失去独立性，每次调用也要重放越来越长的历史。`AgyProvider` 每次调用都是独立对话；
- `prepare` 和 `apply` 完成后各自同步提交一次 checkpoint，再进入下一节点（对应原 `durability="sync"`）；
- 选择本身不单独落盘：它只和消费它的 `apply` 一起成为持久状态。被拒绝的选择（例如不安全的备选正文）不会推进会话，会话仍停在同一个决策上；
- `prepare` 失败时 checkpoint 仍指向 `prepare`，下一次 resume 会重试；此时附带的答案针对的是旧决策，会被丢弃；
- 单会话最多 2000 个节点步，防止失控循环；
- `sessions` / `turns` / `turn_events` 保存交互审计；
- `decision_sets` / `decision_options` 保存选择与推荐；
- `story_plans` / `story_arcs` / `arc_milestones` 保存长期计划；
- `chapter_cards` / `beats` 保存已选择的滚动章节契约。

**LangGraph 时代的旧会话**由 `decision_sets` 与该会话的 `agent_start` 审计 turn 重建：已结束（有 `ended_at`）的会话按结束状态展示；未结束的会话只有在它最新的一条决策仍待选时才能接着选择，更早的孤立待选决策不会被采用；已生成章节数不计被 reroll 作废的决策。执行中途中断的旧会话无法恢复。章节生成失败后的错误提示不在决策行里，重建后不再显示。旧 LangGraph 的 `checkpoints` / `writes` 表原样保留，不再读写。

checkpoint 不会自动让外部数据库写入幂等：`apply` 写完业务表、checkpoint 落盘前崩溃时，恢复后会重放 `apply`。v17 因此给卷计划增加 `source_decision_id`，并在决策、全书计划、卷计划和章节路线写入前复用同一来源的既有记录；AI 代选重放时沿用决策行上已提交的选项，不会再问一次模型。旧 v16 项目在首次打开时自动迁移。

`agent_checkpoints` 不是领域真相源。即使更换 Agent runtime，NovelForge 的选择、计划、正文和 canon 仍可从项目 SQLite 独立读取。

---

## 21.4 AGY provider 与规划窗口

`NOVELFORGE_PROVIDER=agy` 时，`factory.build_provider` 构造 `AgyProvider`（`novelforge/control_plane/llm/agy_provider.py`），仍挂在同一个 `LLMGateway` 下。因此选中它后，所有 LLM 调用都经 AGY：故事/卷/路线候选生成与 AI 代选裁判（`planning/generation.py`）、F4 正反两序候选评委（`craft/candidate_judge.py`）、正文起草。

harness 默认会在调用方看不到的地方自己重试：429/503 带退避重试 8 次（单次调用约 10 分钟），输出截断后把半截正文和续写拼在一起；候选为空或被安全过滤时，它会无限重发请求直到超时。为了让 gateway 的重试、记账和熔断仍然准确，`AgyProvider` 把每次 `generate()` 限定为一次模型请求：

- 关闭 harness 的 API 重试和输出重试，设 `max_model_calls=1`。429/5xx 以带状态码的 `AntigravityExecutionError` 抛出，由 gateway 按原规则重试；
- 输出截断时返回已生成的部分正文，`stop_reason="max_tokens"`；
- 模型没有给出正文（安全过滤、RECITATION、只有思考）时抛不可重试的 `AgyAPIError`。AGY 不能设置安全阈值，被拦截的请求因此直接失败，不会把拒答说明当成正文；
- 每次调用的 `save_dir`、`app_data_dir` 和 workspace 都放在临时目录，调用结束即删除。harness 的 `HOME` 指向 `~/.cache/novelforge/agy_home`，所以它不会读写 Antigravity IDE 的 `~/.gemini/antigravity`（会话记录、`bin/webm_encoder`）；
- 图像模型也显式配置，并与文本模型共用同一个 endpoint，因此 `GEMINI_BASE_URL` 对 harness 拿到的全部端点都生效。

运行环境方面有三点要注意：

- SDK 用 WebSocket 连接 `localhost` 上的 harness。macOS 开了系统 SOCKS 代理（例如 Clash 的“设置系统代理”）时，这条本地连接也会被送往代理，SDK 报 `ImportError` 并留下 harness 进程。`AgyProvider` 在启动 harness 前检测这种情况，直接报配置错误。解决办法是设置 `NO_PROXY=localhost,127.0.0.1`，并显式设置 `HTTPS_PROXY`（只设 `NO_PROXY` 会让进程里其他 HTTP 客户端失去系统代理；harness 访问 Gemini 时也只读 `HTTPS_PROXY`）；
- harness 子进程会继承整个进程环境，包括其他 provider 的 key。SDK 只能追加环境变量、不能删除，所以 agy 部署建议只配置 `GEMINI_API_KEY`；
- 每次调用都要冷启动一次 harness。约 118MB 的二进制放在 USB/网络盘上时，单次启动需要 26–60 秒，放在内置盘上通常不到 1 秒（首次要安装辅助二进制，约 10 秒）；`.venv` 在外置盘时可以设置 `ANTIGRAVITY_HARNESS_PATH`，指向复制到内置盘的二进制。超时只计算对话回合，不含启动时间。

| 项 | `agy` | `gemini` |
|---|---|---|
| 调用路径 | AGY SDK：每次调用新建一个无工具 Agent（本地 `localharness` 子进程），用完即关 | 标准库 REST |
| 密钥 | `GEMINI_API_KEY`（显式指定时也接受 `GOOGLE_API_KEY`） | 同左 |
| 三档默认 | 均为 `gemini-3.8-flash`（SDK 默认模型） | `gemini-4-argon@low/medium/high` |
| 覆盖方式 | `NOVELFORGE_FAST_MODEL` / `MID` / `STRONG`，支持 `@low/@medium/@high` | 同左 |
| 工具调用 | 关闭（`supports_tools=False`，传入 tools 直接报错） | 支持 |
| 单次输出 / 上下文 | 65,536 / 1,048,576，无 long decode 续接 | gemini-4-argon 可续接到 1M |
| 安全阈值 | 不支持；被拦截即报错 | `NOVELFORGE_GEMINI_SAFETY_THRESHOLD` |
| 重试 | harness 不重试，由 gateway 重试 | gateway 重试 |

不设 `NOVELFORGE_PROVIDER` 时只按 key 推断，`GEMINI_API_KEY` 仍选 `gemini`，不会自动切到 `agy`。

规划窗口由 strong 档模型的能力决定：`max_planning_horizon` 在模型报告 `long_output` 时返回 30 章，否则 10 章。卷规划与 Agent 滚动路线共用这一上限；`AgentStartRequest.planning_horizon` 接受 1–30，启动会话时再按模型夹紧。目前只有 `GeminiProvider` + `gemini-4-argon` 报告 `long_output`，所以 `agy` 下即使把 strong 设为 `gemini-4-argon@high`，窗口仍是 10 章；需要 30 章长输出时用 `NOVELFORGE_PROVIDER=gemini`。

---

## 21.5 “看前文”与“看未来”的双通道

章节 N 的生成上下文必须同时包含两类信息，但不能混在一起：

| 通道 | 时间语义 | 来源 | 用途 |
|---|---|---|---|
| Historical Context | `as_of=N-1`，已经发生 | canon、World State、历史摘要与召回 | 防止人物、力量、知情关系等前后矛盾 |
| Plan Context | N 章及以后，作者意图 | 全书路线、情节弧、里程碑、未来章节卡 | 铺垫、控制节奏、防止提前揭底 |

硬规则：

- Future Plan 永远不能进入 canon 或 World State；
- 当前章存在锁定 beats 时，Planner 不得静默重新规划；
- Draft 只接收压缩后的未来护栏，不把未来事件描述成已经发生；
- `not_before_chapter` 之前命中明确里程碑关键词，产生 `PREMATURE_PLAN_REVEAL` block；
- 章末对里程碑做完成、延期和偏航对账，必要时提示 replan。
- 重新规划未来路线时，同时注入严格截至 `N-1` 的 canon、全书/卷摘要和近期章节摘要；模型不能用未来计划覆盖已经发生的正文。

这解决了旧流程“只看前边，不看之后故事发展”的问题，同时不破坏原有严格 `as_of` 语义。

---

## 21.6 两组模式必须分开

交互自主程度与 canon 治理不是同一个开关：

### 交互模式 `interaction_mode`

- `guided`：每个决策节点等待作者选择；
- `copilot`：仍等待作者，但突出模型推荐和“一键让 AI 决定”；
- `autonomous`：模型自动选项，达到 `auto_chapters` 上限后保存退出。

### Canon 治理 `governance_mode`

- `human_gate`；
- `hybrid`；
- `auto_promote`。

例如，作者可以选择 `autonomous + human_gate`：Agent 自动规划和写章，但新 canon 事实仍进入人工审核队列。不能因为交互自动化而隐式放宽 canon 权限。

---

## 21.7 API 与前端

Agent API：

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/{project_id}/agent/start` | 创建会话并运行到第一个选择点；`background: true` 时立即返回，交给后台线程推进；本作品已有驱动时 409 |
| GET | `/{project_id}/agent/sessions` | 列出可恢复会话 |
| GET | `/{project_id}/agent/{session_id}` | 从 checkpoint 读取当前状态 |
| POST | `/{project_id}/agent/{session_id}/choose` | select / auto / reroll；该会话或本作品正在推进时 409 |
| GET | `/{project_id}/story-map` | 读取全书路线、情节弧、里程碑和未来章节卡 |

**后台运行。** 同步的 `start` 要等会话暂停或结束才返回，autonomous 连写多章时一次请求可能持续很久，容易被反向代理超时切断。`background: true` 时，会话行、`agent_start` 审计 turn 和初始 checkpoint（`next_node='prepare'`）仍在请求内同步写入，随后状态机交给一个守护线程执行，接口立即返回 `status="running"`、`running_in_background=true`。前端按会话 id 轮询 `GET /agent/{session_id}`，直到 `running_in_background` 变为 `false`，再按 `status` 和 `decision` 展示结果。实现约束如下：

- 后台线程里的每个节点、checkpoint 读写和审计写入都各自打开 SQLite 连接，不和发起请求的线程共享连接；
- 会话 state 多三个键：`background` 记启动方式；`background_active` 在线程接手时置 `true`，线程结束时（正常或异常）在 `finally` 里清回 `false`；`background_error` 见下文；
- 正在后台推进的会话登记在进程内的集合里，由锁保护，线程结束时注销。登记期间，`GET` 一律返回 `status="running"` 且不带 `decision`（中途的决策由线程自己代选），`choose` 返回 409“会话正在后台推进，请稍候”，不写审计 turn；
- 后台启动的会话，恢复时也在后台执行。`choose` 写好 `agent_choice` turn 后，把剩余流程交给新的守护线程，作者的答案照常传入，接口立即返回 `running_in_background=true`，前端继续轮询。安全暂停（`post_chapter` 报 `pause`）后点“继续”，剩下的章节因此不会挤在一个请求里。同步启动的会话，恢复仍在请求内执行；
- 线程里抛出的异常会把这一轮的 turn 关成 `error`，并把“异常类型: 消息”（截断到 400 字符）写进最新 checkpoint 的 `background_error`，`next_node` 保持不变。`GET` 的 `error` 取 `last_error`，为空时取 `background_error`。下一次 `choose`（例如 `action=auto`）先清空 `background_error`，再从失败的节点重试。这里不复用 `last_error`，因为在 `chapter_action` 阶段它表示“本章生成失败”，autonomous 会据此走安全的“结束”出口；复用的话，一次可重试的锁库或 IO 故障会让会话以 0 章收尾；
- autonomous 因章节生成失败走安全“结束”时，`last_error` 会保留到会话结束。`GET` 的 `error` 和该轮 turn 的 `result_json.error` 都能看到少写章数的原因。guided 作者看到错误后手动选“结束”时，不保留这个错误。

**项目互斥。** 同一作品同一时刻只允许一个驱动，同步和后台都算。两个驱动并行时，会交替改写全书方案、卷和路线，并重复起草同一章，所以第二个直接拒绝：

- `start` 在插入会话行之前、`choose` 在写审计 turn 之前，都要先在进程内的项目表（`project_id → session_id`）里登记，查重和登记在同一次加锁内完成；
- 已有驱动时返回 409：作品被别的会话占用时为“本作品已有创作助手在推进，请等待完成后再开始”，同一会话正在推进时为“会话正在（后台）推进，请稍候”。被拒绝的请求不留下会话行或 turn；
- 同步路径在请求结束时释放，后台路径在线程的 `finally` 里释放；
- `project_has_active_run(project_id)` 供其他入口查询。参考书 `apply` 用它在本作品有驱动时返回 409（见 [24 号文档](24-参考书拆解与换皮改写.md)）。

**服务重启。** 后台集合和项目表都只存在于当前进程。服务重启会直接杀掉守护线程，checkpoint 里的 `background_active` 仍为 `true`。`GET` 发现它为真、但本进程没有线程在推进这个会话时，返回 `error="后台运行被中断（服务重启），可点继续推进"` 和 `running_in_background=false`。作者点“继续推进”（`choose action=auto`）后，会话在后台从中断的节点重试。

已知限制：

- 互斥和中断判断都只在单进程内有效。多 worker 部署时，不同进程可以对同一作品各起一个驱动，别的进程正在跑的会话也会被误报为“被中断”；
- 被重启杀掉的那一轮 turn 不会再关闭，审计里一直停在 `running`；
- `autopilot_manager` 和手动 pipeline 不经过这张项目表，和 Agent 之间仍没有互斥（既有问题）。

Studio 的首个标签为“创作 Agent”，提供：

- 逐步选择 / 协作 / 模型决定三种模式；
- 三张业务选项卡及推荐理由、影响范围；
- “让 AI 决定”和“换一批方案”；AI 代选由 FAST-tier 结构化裁判真正比较候选，并展示选择理由；无模型或输出无效时按评分确定性降级；
- checkpoint 会话恢复；
- 全书路线、卷、情节弧、里程碑和未来章节时间线；
- 传统设定表单、审核队列和手动 pipeline 作为高级模式继续保留。

新建项目允许完全零输入。书名留空时后端生成题材相关工作名，创建后直接进入 Agent 路线选择。

---

## 21.8 依赖与验证

```bash
pip install -r requirements.txt

# 离线验证，不需要模型 key
NOVELFORGE_PROVIDER=fake .venv/bin/python -m pytest -q tests/test_agent_v16.py

# 全量后端与前端
.venv/bin/python -m pytest -q
cd web && npm run build
```

关键依赖：

- `google-antigravity>=0.1.23,<0.2`：仅 `NOVELFORGE_PROVIDER=agy` 时由工厂导入 `AgyProvider` 使用；Agent 状态机本身不需要额外依赖。
- 原 `langgraph==1.0.8` / `langgraph-checkpoint-sqlite==3.1.0` 已于 2026-10-29 移除。

生产环境仍应给每次自主运行设置章节上限、token/USD 预算、超时和错误熔断。Deep Agents 若后续接入，也必须遵守同一组限制。

---

## 21.9 2026-07-11 Context7 文档核对

- LangGraph 官方包 `/langchain-ai/langgraph/1.0.8`：确认 `thread_id` 是 checkpointer 必需配置，`StateGraph` 支持条件边、持久化、`interrupt()` 人机暂停以及 `Command(resume=...)` 恢复；当前安装版本的 `invoke/stream` 均支持 `durability` 参数。
- Deep Agents 官方包 `/langchain-ai/deepagents`：定位仍是通用复杂任务架构，核心能力为 planning tools、上下文文件系统、子 Agent 和详细提示模板。

因此“使用流行 Agent 框架优化”在本项目中的落地方式是：用 LangGraph 承担唯一主运行时，并吸收 Deep Agents 的任务分解/子 Agent 思路作为未来可插拔研究能力；不在同一条创作主链中叠加多个 runtime，避免重复 checkpoint、状态所有权冲突和难以审计的嵌套循环。

> 2026-10-29 补充：主运行时已由 LangGraph 换成自有状态机（21.2 决策更新、21.3）。“不叠加多个 runtime”的原则不变：AGY 只作为 LLM provider，不持有 Agent 控制流状态。
