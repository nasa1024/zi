# NovelForge Web

## Overview

NovelForge 的前端：营销官网（Landing）+ 创作工作台（Studio）。它是一个独立的 npm 包（`zi-web`），
只通过 REST/SSE 与后端 `novelforge.app.main:app` 通信，不共享任何后端代码。

### 技术栈

- **Vite 8** — 开发服务器与构建工具
- **React 19** + **TypeScript 6** — 全部为函数组件（`.tsx`）
- **React Router 7**（data router）— URL 是当前项目、章节和工作区视图的唯一定位来源
- **全局 CSS**（`src/styles/`）— 营销组件直接复用设计稿中的 class，不使用 CSS-in-JS
- **Vitest** 单元测试 + **Playwright** E2E 测试 + **ESLint** flat config

营销页的设计真相源为 `design-reference.html`，组件复用其 markup、class、SVG 与文案。
创作工作台在原有奶油色、墨黑、荧光绿、粉色设计令牌之上采用
**Editorial Neo-Brutalist Writing Desk**：硬边框、实体阴影、编辑部式排版和高密度证据面板，
核心写作页由 Story Spine、正文稿纸和章节契约/偏航检查三栏组成。

## Interface

- [`src/`](./src/README.md) — 应用源码：路由入口、API 客户端、组件、页面和工具函数
- `src/styles/` — 全局与各工作区 CSS（无代码契约）
- `e2e/` — Playwright 规格（`*.spec.ts`，仅测试，无代码契约）
- `package.json` scripts：`dev`、`typecheck`、`lint`、`test`、`test:e2e`、`build`、`preview`、`check`
- `vite.config.ts` — dev server `:5173` 与 `vite preview` `:4173` 共用同一份 proxy：`/v1`、`/health` → `http://127.0.0.1:8787`（`changeOrigin: true`，不改写路径）
- `vitest.config.ts` — `environment: 'node'`，只收集 `src/**/*.test.ts`，`restoreMocks: true`
- `playwright.config.ts` — `testDir: ./e2e`，`baseURL: http://127.0.0.1:4173`，`workers: 1`，仅 Chromium；本地 `webServer` 启动 `npm run dev -- --host 127.0.0.1 --port 4173` 并 `reuseExistingServer: true`，CI 下（`process.env.CI` 为真）启动 `npm run preview -- --host 127.0.0.1 --port 4173 --strictPort` 且关闭 `reuseExistingServer`
- `eslint.config.js` — `typescript-eslint` recommended + `react-hooks/rules-of-hooks`；忽略 `dist/`、`test-results/`、`playwright-report/`、`**/*.d.ts`
- 环境变量 `VITE_API_BASE`（见下文）

## Invariants

- Node 版本必须满足 `^22.13.0 || >=24`（`package.json` `engines`）。
- 前端只用相对路径或 `VITE_API_BASE` 前缀访问后端；新增后端路由前缀时必须同步 `vite.config.ts` 的 proxy，否则 dev/preview 下请求不会转发。
- 项目 ID、章节号和工作区视图只存在于 URL（以及 `?session=` 查询与 hash），不得改为依赖 localStorage 恢复业务位置。
- 必须保持 data router（`createBrowserRouter`），写作页依赖 `useBlocker` 拦截未保存的离开。
- 单元测试运行在 Node 环境，没有 DOM；需要浏览器行为的验证放到 `e2e/`。
- 本地运行 Playwright 时会复用 `:4173` 上已在运行的服务器（如果该端口已有 `vite preview` 进程，E2E 会测到构建产物而不是 dev server）；CI 下会关闭 `reuseExistingServer` 并通过 `vite preview --strictPort` 验证 `dist/` 构建产物。
- `tsc -b` 生成的 `vite.config.d.ts`、`*.tsbuildinfo` 已被 `.gitignore` 忽略，不要提交。

## Side Effects

- `npm run dev` / `npm run preview` 监听 `:5173` / `:4173`，并把 `/v1`、`/health` 代理到 `127.0.0.1:8787`。
- `npm run build` 写入 `dist/`；`tsc -b` 写入 `vite.config.d.ts` 与 tsbuildinfo。
- `npm run test:e2e` 本地会自动启动 Vite dev server，CI 下会自动启动 `vite preview`，失败时写入 `test-results/`（截图与 trace）。
- 运行时：浏览器向后端发起 HTTP/SSE 请求，并读写 localStorage 键 `nf_api_key`（见 [`src/`](./src/README.md)）。

## URL 驱动的创作工作台

`/studio` 是项目书架与项目选择入口。进入项目后，项目 ID 和当前章节都保存在 URL 中，
因此刷新、复制深链或同时打开多个项目标签页不会串书，也不依赖 localStorage 恢复业务位置。

| 路径 | 用途 |
| --- | --- |
| `/studio/:projectId/write/:chapter` | 章节写作、候选稿、契约与偏航证据 |
| `/studio/:projectId/plan` | 全书/卷规划与未来章节窗口 |
| `/studio/:projectId/world` | 世界设定、Canon 与章节时点状态 |
| `/studio/:projectId/review` | 待审事实与人工晋升队列 |
| `/studio/:projectId/settings` | 项目记忆和运行设置 |

访问 `/studio/:projectId` 会重定向到该项目的 `plan` 页面；切换项目则返回 `/studio` 书架。

## 本地开发

前端通过 Vite proxy 把 `/v1` 与 `/health` 转发到后端，因此需要先把后端跑起来。

1. **启动后端**（FastAPI，监听 `127.0.0.1:8787`，在仓库根目录执行）：

   ```bash
   uv run uvicorn novelforge.app.main:app --host 127.0.0.1 --port 8787 --reload
   ```

2. **安装依赖并启动前端**：

   ```bash
   cd web
   npm ci
   npm run dev
   ```

   打开 http://localhost:5173 ——
   开发模式下 `/v1/*` 与 `/health` 请求会被 Vite proxy 转发到 `http://127.0.0.1:8787`，
   因此前端无需关心跨域，直接用相对路径调用 API。

## 构建与预览

在 `web/` 目录执行：

```bash
npm run build     # tsc -b 类型检查 + vite build，产物在 dist/
npm run preview   # 本地预览 dist/ 产物（默认端口 4173）
```

质量检查与测试命令：

```bash
npm run typecheck # TypeScript：应用、配置和 E2E 测试
npm run lint      # ESLint flat config，包含 TypeScript 与 Hooks 规则
npm test          # Vitest 单元测试（单次运行）
npm run test:e2e  # Playwright Chromium 路由测试；自动启动 Vite
npm run check     # typecheck + lint + test + build
```

首次运行 E2E 前安装 Chromium：

```bash
npx playwright install chromium
```

## 环境变量

- **`VITE_API_BASE`** — API 基础地址。
  - 留空（默认）：使用相对路径，开发期由 Vite proxy 转发到后端；
    生产部署时若前端与后端同源，同样留空即可。
  - 跨域部署时设为后端地址，例如 `VITE_API_BASE=https://api.example.com`，
    所有 API 请求会拼到该前缀之上。

## Verification

- Run: `cd web && npm run check`
- E2E（需先安装 Chromium）：`cd web && npm run test:e2e`
