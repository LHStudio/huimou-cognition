# AI 学习教练工作台（huimou-coach）

慧眸认知 v1.11.0 的「AI 学习教练工作台」前端：Vue 3 + Vite + Pinia 构建的单页应用，
产物输出到主站 `static/coach/`，由后端 `/coach` 路由托管（同源复用 `/api` 接口）。

## 开发

```bash
cd frontend
npm install          # 默认源超时可改用 --registry=https://registry.npmmirror.com
npm run dev          # 开发服务器 http://localhost:5173，自动代理 /api → http://127.0.0.1:8012
```

开发前请先启动主站后端（`python run.py --port 8012`），否则实时数据与对话接口为空。

## 构建

```bash
npm run build        # 产物写入 ../static/coach/（含 index.html + assets/*）
```

构建后无需额外启动：`/coach` 路由托管该目录即可。

## 结构

- `src/store/coach.js` — Pinia 状态：messages / status / plan / threadId / sending；含流式聊天、计划增删改
- `src/api/client.js` — 仅 fetch 封装（无第三方请求库），含 NDJSON 流式解析
- `src/utils/md.js` — 受限 Markdown 渲染（先整体转义再白名单转换，无三方依赖）
- `src/components/` — ChatThread / ChatMessage / ToolChips / Composer / SuggestionChips / LiveStrip / PlanBoard
