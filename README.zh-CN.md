# zi 中文说明

[English README](README.md) · [Build Week 证据](BUILD_WEEK.md) · [评委测试指南](docs/submission/JUDGE_TESTING.md)

zi 是面向网文与长篇连载的本地优先 AI 创作引擎，把**分层记忆、确定性一致性、叙事工艺**放进同一条可审计的写作流水线。

> 项目和参赛名称统一为 **zi**。现有 Python 包名 `novelforge`、`NOVELFORGE_*` 环境变量和历史架构文档目录仅为兼容性保留。

![zi 产品首页](docs/assets/zi-home.png)

## 核心思路

- 软记忆走检索，角色境界、物品、知情关系等硬状态进入关系表和确定性校验器。
- Canon 是只追加账本；模型只能提交提案，不能直接改写世界设定。
- 未来大纲是可版本化的假设，不是既成事实；正文完成后提取 actuals、计算偏航并重规划未来章节。
- 爽点、钩子、节奏、伏笔和文风由独立工艺层评估。
- SQLite + 本地文件系统即可运行确定性核心，只有正文生成需要外部模型。

## Build Week 新增能力

项目在 OpenAI Build Week 前已经具备 Canon、记忆、一致性和基础生成能力。7 月 15–16 日使用 Codex `gpt-5.6-sol` 完成了大纲驱动闭环：

- 统一全书、卷、章节规划服务；
- 完整章节契约及 append-only 版本；
- 成稿 actuals 与证据提取；
- 加权偏航评分和未来窗口重规划；
- 合同、候选稿、偏航证据和计划版本的完整 Studio 界面；
- 新增规划、API、运行时和前端测试。

对应提交为 `f8761e6`，核心 Codex Session ID 为 `019f664f-c328-7453-8550-f664e6eead64`。完整边界和证据见 [BUILD_WEEK.md](BUILD_WEEK.md)。

## 快速开始

需要 [uv](https://docs.astral.sh/uv/)（用它安装 Python 3.13）和 Node.js 22.13+ 或 24+。

### 1. 首次安装

```bash
git clone https://github.com/nasa1024/zi.git
cd zi
uv python install 3.13
uv venv --managed-python --python 3.13
uv sync --all-groups
cd web && npm ci && cd ..
```

请使用 uv 管理的 Python。Miniconda/Anaconda 的 CPython 3.13.12（SQLite 3.51.1）在多个线程同时开关同一个数据库时会死锁，并发请求或后台连写时后端会卡死；`tests/test_sqlite_runtime.py` 在这类解释器上会失败。

### 2. 启动后端（端口 8787）

不接模型，只体验确定性功能：

```bash
uv run uvicorn novelforge.app.main:app --host 127.0.0.1 --port 8787 --reload
```

接入模型：先把模板复制成 `.env` 并填入 key（见下方“接入模型”），再让 uv 读取它启动。后端本身不会自动读取 `.env`。

```bash
cp .env.example .env
uv run --env-file .env uvicorn novelforge.app.main:app --host 127.0.0.1 --port 8787 --reload
```

Windows PowerShell 可以用仓库自带脚本，它会把 `.env` 注入进程环境后再启动：

```powershell
.venv\Scripts\Activate.ps1
.\run-backend.ps1
```

启动后可以用 `curl http://127.0.0.1:8787/health` 检查，接口文档在 <http://127.0.0.1:8787/docs>。

`--reload` 会在代码改动时重启进程，正在进行的后台连写和参考书拆解会被中断。长时间连写时建议去掉 `--reload`。

### 3. 启动前端（另开终端）

```bash
cd web
npm run dev        # 开发模式：http://127.0.0.1:5173
```

或者先构建再预览：

```bash
cd web
npm run build
npm run preview    # http://127.0.0.1:4173
```

两种方式都会把 `/v1` 和 `/health` 代理到 `127.0.0.1:8787`，所以要先启动后端。无需模型 key 即可体验项目、世界圣经、状态投影、检索、审核、记忆健康和规划界面。

### 4. 常用启动变量

| 变量 | 作用 |
|---|---|
| `NOVELFORGE_DATA` | 项目数据目录，默认 `./data`（每个项目一个 SQLite 库和草稿目录） |
| `NOVELFORGE_PROVIDER` | 模型提供方：`gemini`、`agy`、`deepseek`、`anthropic`、`openai_compat`；`fake` 只回显占位文本，用于联调界面 |
| `GEMINI_API_KEY` 等 | 对应提供方的 key，见 [.env.example](.env.example) |
| `NOVELFORGE_API_KEY` | 保护本服务 REST 接口的密钥，不是模型 key。设置后，前端需要在浏览器控制台执行 `localStorage.setItem('nf_api_key', '你的密钥')` 再刷新页面 |

用 `NOVELFORGE_PROVIDER=agy`（Google Antigravity SDK）时还要注意：macOS 开了系统 SOCKS 代理（例如 Clash 的“设置系统代理”）时，要设置 `NO_PROXY=localhost,127.0.0.1` 并显式设置 `HTTPS_PROXY`；`.venv` 放在 USB 或网络盘上时，可以把 harness 二进制复制到内置盘，再用 `ANTIGRAVITY_HARNESS_PATH` 指向它，以减少每次调用的冷启动时间。详见 [.env.example](.env.example) 的 AGY 小节。

## 接入模型（默认 Gemini 4）

```bash
export NOVELFORGE_PROVIDER=gemini
export GEMINI_API_KEY=你的key   # Google AI Studio 付费层
```

- 底层模型为 `gemini-4-argon`：输入输出共享 1,048,576 token，单次请求超过 64K 输出时自动续接（long decode）。
- 三档（fast/mid/strong）同为 Gemini 4，以思考强度 low/medium/high 区分；可用 `NOVELFORGE_STRONG_MODEL=gemini-4-argon@medium` 等覆盖。
- 长输出能力用于卷规划：单次由 ≤10 章放宽到 ≤30 章。
- 仍支持 DeepSeek / Anthropic / OpenAI 兼容端点，详见 [.env.example](.env.example) 与 [Gemini 4 接入说明](docs/NovelForge/22-Gemini4接入与长输出改造.md)。

**多章连写**：长输出模型一次调用连续起草多章（默认每次 ≤10 章），每章在提示中各自携带完整契约与节拍；输出按章节标记切分后，逐章照常走校验 → 修订 → 质量门控 → 落库 → 结算，某章未通过即丢弃其后依赖章、从该章重写（次数有上限），未提交的正文不会推进章节进度。入口为 Studio「生成章节」中的「📚 多章连写」、`POST /v1/{project_id}/pipeline/batch`（及 `/stream`）和挂机连写的「每批章数」；非长输出模型自动退化为逐章顺序写。详见 [F6 设计说明](docs/NovelForge/v22/F6-batch-drafting.md)。

## 验证

```bash
uv run pytest -q
cd web && npm run check
```

完整英文产品、架构、API、配置与安全说明请阅读 [README.md](README.md)。项目采用 [MIT License](LICENSE)。
