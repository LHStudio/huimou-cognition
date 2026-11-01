# 慧眸认知 前端工程（huimou-frontend, pnpm workspace 子工程）

Vue 3 + Vite 多页应用（MPA）。产物输出到主站 `static/app/`（**v1.12.0 起不再输出到 `static/coach/`**），
由 FastAPI 的页面路由逐页托管（同源复用 `/api` 接口）。

## 开发

```bash
cd frontend
pnpm install         # 默认源超时可改用 --registry=https://registry.npmmirror.com
pnpm run dev         # 开发服务器 http://localhost:5173，自动代理 /api → http://127.0.0.1:8012
```

开发前请先启动主站后端（`python run.py --port 8012`），否则实时数据与对话接口为空。

## 构建

```bash
pnpm run build       # 产物写入 ../static/app/pages/<key>/（每页一个 index.html + assets/*）
```

构建钩子（vite.config.mjs）自动完成：

- `<!--TOPBAR:activeKey-->` 占位 → 注入统一顶栏（frontend/src/topbar.mjs，含明暗主题切换按钮）
- 任何页面 `?v=%%VERSION%%` → 真实版本号（backend/version.py 单一来源）
- head 末尾注入主题预载脚本（localStorage `hm-theme`，防首帧闪色）；body 末尾注入主题切换脚本

## 页面工程结构

- `pages/<key>/` — 每页三件套（index.html / App.vue / main.js），现有页面与 `/route` 一一对应
- `src/store/coach.js` — Pinia 状态：messages / status / plan / threadId / sending；含流式聊天、计划增删改
- `src/api/client.js` — 仅 fetch 封装（无第三方请求库），含 NDJSON 流式解析
- `src/utils/md.js` — 受限 Markdown 渲染（先整体转义再白名单转换，无三方依赖）
- `src/components/` — ChatThread / ChatMessage / ToolChips / Composer / SuggestionChips / LiveStrip / PlanBoard
- `src/styles/tokens.css` — coach 工作台专属附加样式（辉光/打字光标/动效保护），全站令牌由 `/static/css/pages.css` 提供

主题约定：颜色一律走 `var(--*)` 令牌（pages.css 的暗色 `:root` + `html[data-theme="light"]` 浅色覆盖）；
canvas 图表读 `--cv-*` 变量并监听 `hm-theme` 事件重绘；语义状态色（绿/黄/红）保持字面，两主题均可辨。
