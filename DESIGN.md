# Design

## Source of truth

- **状态**：Active —— 本文件首次创建，但其所描述的令牌体系、分层契约与测试硬约束均已在仓库中落地生效；实现若暴露矛盾，先更新本文件再改代码，状态必要时转 Needs refresh。
- **日期**：2026-11-08。
- **产品面**：慧眸认知 / huimou-cognition。AI 学习状态感知系统，摄像头或演示模式逐秒分析专注度，输出实时专注状态、学习报告、周报、AI 学习教练、AI 学习评价、课堂教师端、家长端简版、数据大屏、可嵌入状态挂件、模型卡片、学习小组、统计分析、设置与关于。技术形态为 Vue3 + Vite7 MPA（14 个页面入口）+ FastAPI 后端。
- **权威源（唯一）**：`static/css/pages.css` 是全站唯一令牌与通用组件来源；`backend/version.py` 的 `__version__` 是唯一版本号来源；`DESIGN.md` 是设计契约，只描述与引用，**不定义令牌、不复刻取值表、不新建并行 design-system 层**。
- **已审阅证据**：`static/css/pages.css`（634 行，头部加载约定与暗/浅主题定义）、`backend/version.py`（15 行，`__version__ = "1.16.0"`）、`frontend/pages/*/index.html`（14 个入口已逐一列出）、`DESIGN.md`（本次新建，此前缺失）、`static/css/style.css` / `frontend/src/styles/tokens.css` / `backend/report/generator.py` / `backend/report/weekly.py` 的分层职责、以及 `tests/e2e_demo.py:706-708,722-723,728-734`、`tests/test_coach_ai.py:256`、`tests/test_fixes_round2.py:396,403` 的测试硬约束。
- **证据边界**：以上为仓库观察与给定的测试约束；persona 优先级、成功信号、非目标边界属于基于产品面的**推断**，无用户访谈或埋点数据支撑。
- **明确缺失的证据**：无用户访谈记录、无已批准视觉参考稿/截图基线、无浏览器兼容矩阵、无真实使用埋点、无隐私字段白名单文档。这些缺口不阻塞本契约，已登记到 Open questions。

## Brand

- **名称**：慧眸认知（中文）/ huimou-cognition（英文标识）。Logo 为 teal 渐变方块，其渐变语义由 `--accent-grad` 表达，实现以 `static/css/pages.css` 为准。
- **个性**：克制、准确、可解释、安静。系统在学习过程中持续在场，但不抢注意力；界面像仪表而不是广告牌。
- **信任信号**：逐秒分析但「只同步数值、不同步画面」；状态同时给文字与图标而非只给颜色；报告与周报可追溯到时间窗；顶栏 `.ver-chip` 让当前构建版本可见；演示模式可脱离摄像头运行。
- **参考气质**：Linear / Vercel Geist / Radix / shadcn —— 近黑中性底色、无彩灰阶层次、单一强调色只做标点，靠表面分层与对比度建立层级。
- **禁忌**：夸张营销词与最高级形容词；霓虹发光、渐变描边、多个强调色同时抢焦点；用颜色单独编码状态；把摄像头画面当装饰或缩略图；把模型输出写成结论性诊断或惩罚依据；把专注度包装成排名/评分竞赛；在页面里另写一套颜色或圆角数值。

## Product goals

- **目标**
  1. 让学生、家长、教师在不打扰学习的前提下，获得可行动的专注度反馈：实时状态、趋势、报告与教练建议。
  2. 用单一令牌源统一 14 个页面、报告页、嵌入挂件与数据大屏的视觉与交互语言，消除各页自定义色值与圆角。
  3. 双主题首帧无闪烁、canvas 图表随主题重绘、11px 小字对比度达标、窄屏至 380px 仍可用。
  4. 前端改动经 `pnpm run build` 可复现地落到后端托管的静态产物。
- **非目标**
  - 不新建第二套设计系统、组件库或并行令牌层；不把页面专属布局升级为通用组件。
  - 不做像素还原、视觉参考比对或截图打分（归 `visual-verdict` 通道，本文件仅作支撑上下文）。
  - 不上传、存储、展示摄像头画面；只同步数值。
  - 不把专注度做成排名、评分或奖惩依据。
  - 不在本文件中定义任何令牌值。
- **成功信号**
  - 14 个页面均含字面量 `class="topnav"` 与 `/static/css/pages.css` 链接，且该链接排在页面 `<style>` 之前。
  - 所有静态资源 URL 带 `?v=<Config().version>`，版本号只来自 `backend/version.py`。
  - 暗/浅两主题下，承载在 `--card-2` 上的 `--dim` 小字达到 WCAG AA 4.5:1。
  - 主题切换首帧无闪烁，`hm-theme` 广播后 canvas 图表重绘正确。
  - `tests/e2e_demo.py`、`tests/test_coach_ai.py`、`tests/test_fixes_round2.py` 中的硬约束全绿。
  - 量化业务指标（专注时长、周报打开率等）尚未定义，见 Open questions。

## Personas and jobs

| Persona | 核心任务 | 典型场景 | 最在意 |
| --- | --- | --- | --- |
| 学生 | 看实时专注状态、番茄钟与目标、与 AI 学习教练对话、查看 AI 学习评价、学习报告与周报 | 书桌前，摄像头或演示模式，长时间连续使用 | 不被打扰；状态解释清楚；隐私边界明确 |
| 家长 | 看家长端简版状态、周报、可嵌入状态挂件 | 手机、碎片时间、窄屏 | 一眼看懂；不夸大；「只同步数值、不同步画面」写清楚 |
| 教师 | 看课堂教师端聚合状态、统计分析、学习小组、数据大屏 | 教室投屏、多学生并列、强光环境 | 密度与可读性；状态可区分且不靠单一颜色 |
| 集成/运维方 | 配置演示模式、查看模型卡片与版本、嵌入挂件、设置与关于 | 部署、第三方页面嵌入、升级后验收 | 版本号一致；主题不闪烁；嵌入不污染宿主样式 |
| 前端维护者 | 改页面与组件、跑构建、回归测试 | 改 `frontend/` 源码后 `pnpm run build` | 单一权威源；分层不漂移；可回滚 |

- **使用场景主线**：逐秒采集 → 实时状态与 KPI → 分区卡片与趋势 → 报告/周报 → AI 教练与评价 → 角色视图（课堂/家长/大屏）→ 嵌入挂件对外输出。
- **注明**：上表优先级与「最在意」列是基于产品面的推断，缺少访谈证据；确认顺序见 Open questions。

## Information architecture

- **全局壳**：`.topbar` 承载 `.brand` + `.logo` + 字面量 `.topnav` + `.top-right` + `.theme-btn[data-theme-toggle]` + `.ver-chip`；页面体为 `.page`（`.narrow` / `.wide`）→ `.page-head` → `.section-title` / `.divider` → `.grid.cols-2/3/4` → `.card`，卡内为 KPI、表格、图表、chip、横幅与 toast。
- **托管链路**：`frontend/pages/<key>/index.html` → `pnpm run build` → `static/app/pages/<key>/index.html` → FastAPI `FileResponse`；`/static` 由 `StaticFiles` 挂载。改源码不构建则不生效。
- **14 个页面入口分组**
  - 实时与学习：`dashboard`（须含 `kpi-strip`、`plan-card prominent`、`deskText`）、`coach`、`evaluation`、`reports`，以及 `backend/report/generator.py` / `weekly.py` 生成的报告与周报页。
  - 角色视图：`classroom`（教师端）、`mobile`（家长简版）、`screen`（数据大屏）。
  - 分析与协作：`analytics`、`group`、`model`。
  - 嵌入与配置：`widget`、`embed`、`settings`、`about`。
- **内容层级**：全局导航 → 页面头 → 分区 → 卡片 → 数据单元（KPI / 表格行 / 图表 / chip）→ 反馈层（banner / toast）。层级由 `--z-sticky/dropdown/overlay/modal/toast` 约束，不靠随意堆叠 z-index。
- **例外与边界**：报告页与周报页是独立内联版式，不复用 `.topbar`，但品牌、语义色口径与术语保持一致；`widget` / `embed` 只输出状态挂件，不引入全局导航。
- **窄屏导航**：≤560px 时 `.topnav` 横向滚动，`hmNavCenter` 把 active 项滚入视口，`.ver-chip` 与品牌副标题隐藏。

## Design principles

1. **单一权威源优先于局部便利**。所有颜色、圆角、间距、字阶、影深、动效、层级都走 `static/css/pages.css`；因为并行令牌层在 14 页 + 报告 + 挂件的规模下必然漂移。
2. **靠表面分层与对比度建立层级，而不是边框发光**。因为近黑底上的发光会破坏长时间注视的舒适度，也不利于投屏。
3. **单一强调色只做标点**。状态色已承担语义，再增加强调色会稀释可扫描性；teal 只用于焦点、激活、主按钮与 Logo。
4. **语义状态双通道编码**。颜色必须伴随文字或图标；因为色觉差异、投屏强光与灰度打印都会让纯颜色失效。
5. **首帧正确性优先于入场动效**。`THEME_BOOT` 必须在首帧前设 `data-theme`，宁可无动画也不要白屏闪烁。
6. **通用层厚、页面专属层薄**。14 页共享组件带来一致性收益；页面内联 `<style>` 只解决布局，不解决配色。
7. **可访问性是不可协商的底线，不是上线后补项**。大量信息承载在 11px 小字上，对比度与 focus ring 必须与功能同期交付。
8. **改前端即改构建产物**。后端只托管 `static/app` 产物，源码变更必须 `pnpm run build`；因为运行时不读 `frontend/`。
9. **权衡记录**：保留报告页局部版式令牌（`--panel` 等）是为了不破坏既有报告输出，代价是存在一处受控例外；该例外是否长期保留见 Open questions。

## Visual language

以下均为 `static/css/pages.css` 已定义令牌的**语义描述与关键锚点**，完整取值以该文件为准；本小节不构成令牌表，也不复刻定义。

- **色彩与双主题**：默认暗色，`html[data-theme="light"]` 浅色覆盖。近黑中性底 + 无彩灰阶层次，表面由 `--bg` / `--card` / `--card-2` / `--card-hover` / `--line` / `--line-soft` 分层，文本为 `--text` / `--muted` / `--dim`。关键锚点：暗色 `--bg #09090b`、`--card #111114`、`--card-2 #0d0d10`、`--text #f4f4f5`、`--muted #a1a1aa`、`--dim #8b8b94`；浅色 `--bg #f5f6f8`、`--card #fff`、`--text #1b1c1f`、`--dim #6b6e76`。
- **强调与语义**：单一 teal 强调 `--accent`（暗 `#2dd4bf` / 浅 `#0f766e`），配套 `--accent-2` / `--accent-grad` / `--on-accent`。语义色 `--ok` / `--info` / `--warn` / `--alert` / `--away` / `--fatigued`（疲劳态紫）；`--grad-ok` / `--grad-warn` / `--grad-alert` / `--grad-info` 用于数据条、进度条与状态药丸；`--chip-{info,ok,warn,alert}-{bg,brd,txt}`、`--fatigued-{bg,brd,txt}`、`--medal-1` / `--medal-3` 收编原先散落在各页的状态与奖牌色。
- **辅助面**：`--scrim` / `--glass` / `--plate` / `--hover-line` / `--row-hover` / `--code-bg` / `--scroll-th` / `--sel-bg` / `--ver-*` / `--danger-*` 负责遮罩、玻璃面、悬停线、代码底、滚动条、选中态、版本 chip 与危险操作；`--cv-*` 专供 canvas 图表调色，主题切换时随 `hm-theme` 重绘。
- **排版**：`--font-sans` 含 Inter / SF Pro / Segoe UI / PingFang SC / Microsoft YaHei / Noto Sans SC，等宽走 `--mono`；字阶 `--fs-xs 11px` 至 `--fs-3xl 26px`，字重走 `--fw-*`。数字、表格数值与时间戳用 `.num` / `.mono` 右对齐。报告页局部版式令牌 `--panel` / `--panel-2` / `--text-2` / `--dim2` 仅用于报告输出。
- **间距**：4pt 基准 `--sp-1` 至 `--sp-12`，视觉节奏按 8pt 组织；栅格间隙、卡片内距、控件高度都取令牌，不写魔法数字。
- **形状与层级**：圆角尺度 `--r-xs 6px` / `--radius-sm 9px` / `--r-md 12px` / `--radius 14px` / `--radius-lg 20px` / `--r-pill 999px`；影深 `--shadow` / `-1` / `-2` / `-3`；层级 `--z-sticky/dropdown/overlay/modal/toast`。Logo 为 teal 渐变方块。
- **动效**：`--ease` / `--ease-out` 配 `--dur-1 120ms` / `--dur-2 180ms` / `--dur-3 260ms`；`@keyframes hm-spin` 与 `@keyframes hm-shimmer` 只服务加载态；`prefers-reduced-motion` 下全部降级。
- **图像与图标**：不用位图装饰；状态由 `.chip` / `.badge` / `.dot.on|.off` 加文字表达，图标与状态文字成对出现；图表以 canvas 绘制并使用 `--cv-*`，不嵌入固定色值图片。

## Components

- **归属**：全部通用组件由 `static/css/pages.css` 提供；页面专属层只放专属部件与布局。新增组件先判断能否复用现有变体，确需新增才进 `pages.css`，禁止各页内联复制或另起组件层。
- **壳与导航**：`.topbar` / `.brand` / `.logo` / `.topnav`（字面量，测试依赖）/ `.top-right` / `.theme-btn[data-theme-toggle]` / `.ver-chip`。
- **版式**：`.page`(.`narrow` / .`wide`) / `.page-head` / `.section-title` / `.divider` / `.grid.cols-2/3/4` / `.card`（等价 `.panel`）/ `.card.tight` / `.card-head` / `.card-title` / `.clickable`。
- **数据展示**：`.kpi` 及子选择器别名 `.label` / `.l` / `.kpi-label` / `.v` / `.kpi-value` / `.kpi-main` / `.s` / `.kpi-sub` / `.foot` / `.kpi-main.small` / `.good` / `.warn` / `.alert`；`table` / `table.data` / `.table-wrap` / `th` / `td` / `.num` / `.empty`。别名存在是为了兼容既有页面，不是新增组件。
- **控件**：`.btn`(.`primary` / .`ghost` / .`ghost.primary` / .`danger` / .`sm` / .`tiny`) / `button.del` / `:where(button)`；`:where(input,select,textarea)` 以低特指度兜底，便于页面覆盖而不抬升选择器权重。
- **状态与进度**：`.chip`(.`ok` / .`warn` / .`alert` / .`normal` / .`focused` / .`fatigued` / .`muted` / .`away` / .`off`) / `.badge` / `.dot`(.`on` / .`off`)；`.bar > i` 及别名 `.green` / `.amber` / `.red` / `.mid` / `.low` / `.warn` / `.alert` / `.ok`；`.banner`(.`ok` / .`warn`)。
- **反馈**：`.toasts` / `.toast`(.`ok` / .`warn` / .`alert`) / `.toast.pill` / `.spinner` / `.skeleton` / `.empty-box`。
- **工具类**：`ul.plain` / `code` / `kbd` / `.mono` / `.muted` / `.dim` / `.small` / `.right` / `.num` / `.flex` / `.spacer` / `.hidden`。
- **页面专属层（分层契约）**：`static/css/style.css` 仅保留 dashboard 专属部件（连接状态、番茄钟/目标芯片、视频区、状态药丸、AI 评价、事件日志、快捷键浮层）；`frontend/src/styles/tokens.css` 仅保留 coach 附加件（打字光标、Vue toast transition）；各页内联 `<style>` 仅页面专属布局；`backend/report/generator.py` 与 `backend/report/weekly.py` 的内联 `<style>` 仅报告专属版式及局部令牌。
- **变体与状态矩阵**：hover / active / focus-visible / disabled / loading / empty / error / success 的具体表现见 Interaction states，所有变体共用 `--dur-*` + `--ease`。
- **新增组件准入条件**：能复用则不新增；新增须同时给出暗/浅两主题表现、`:focus-visible` 描边、reduced-motion 降级、以及文字/图标双通道语义；不得引入新令牌定义表。报告页局部版式令牌是受控例外，不构成第二套全站组件/令牌层。

## Accessibility

- **目标标准**：正文与小字达到 WCAG AA 4.5:1；键盘可达、焦点可见、状态可辨、动效可降级。
- **对比度**：暗色 `--dim` 提到 `#8b8b94`、浅色 `#6b6e76`，专门解决「大量 11px 小字承载在 `--card-2` 上」的可读性问题；不得在页面内联把小字调回更低对比度。
- **键盘与焦点**：全局 `:focus-visible` 使用 `--accent` 2px 描边；表单控件有 focus ring；`.topnav`、`.theme-btn`、`.btn`、表头与表格横向滚动容器均可聚焦；激活态不吞掉焦点轮廓。
- **语义状态**：状态不只靠颜色，必须同时带文字或图标 —— `.chip` 带状态文本、`.dot.on|.off` 配文字标签、状态药丸带标签、`--fatigued` 疲劳态有独立文字。表格与 canvas 图表提供等价文字摘要或数值。
- **减弱动效**：`prefers-reduced-motion` 下降级全部动画与过渡，含 `hm-spin` / `hm-shimmer` / hover 位移；逐秒数据更新不闪烁、不自动播放声音。
- **主题与感官**：构建期注入的 `THEME_BOOT` 在首帧前设 `data-theme` 防闪烁；顶栏 `[data-theme-toggle]` 切换，`localStorage` 键 `hm-theme` 持久化，切换广播 `document` 事件 `hm-theme`，canvas 图表据此重绘以避免暗底浅图。toast 与横幅按 ok/warn/alert 语义上色并附文字，不堆叠轰炸。
- **窄屏**：表格在 `.table-wrap` 内横向滚动，内容不被裁切；≤560px 时导航可横向滚动且 active 项自动滚入视口，主题切换按钮仍可达。
- **未覆盖项**：屏幕阅读器逐页走查、投屏强光下的对比度、色觉模拟验证均缺证据，见 Open questions。

## Responsive behavior

- **断点**：1080 / 980 / 900 / 820 / 760 / 640 / 560 / 380px。
- **顶栏（≤560px）**：flex-nowrap 不换行；`.topnav` 横向滚动，由 `hmNavCenter` 把 active 项滚入视口；隐藏 `.ver-chip` 与品牌副标题，保留 Logo、导航与主题按钮。
- **栅格**：`.grid.cols-2/3/4` 在 980px 与 640px 逐级降为单列；KPI 条、卡片内距、按钮密度随 `--sp-*` 收敛。
- **数据大屏**：`screen` 页 ≤1100px 降为单列，避免投屏降级时信息挤压。
- **表格**：`.table-wrap` 横向滚动，`.num` 右对齐保持数值可比；`.empty` 行在窄屏不塌陷。
- **页面宽度**：`.page.narrow` 用于设置、关于、表单类；`.page.wide` 用于数据大屏、统计分析、课堂教师端。
- **触屏与悬停差异**：hover 只做增强（`border-color` 提到 `--hover-line`、背景 `--card-hover`），任何关键信息都不得依赖 hover 才可见；active 用 `translateY(1px)` 或 `scale(.985)` 给触屏即时反馈；点击目标随 `--sp-*` 与 `.btn.sm/.tiny` 保持可点尺寸。
- **嵌入场景**：`widget` / `embed` 在宿主窄容器内保持单列、不撑破宿主布局，不引入全局导航与全局滚动条。

## Interaction states

| 状态 | 表现 | 承载 |
| --- | --- | --- |
| hover | `border-color` 提到 `--hover-line`，背景 `--card-hover`；过渡统一 `--dur-*` + `--ease` | `.card` / `.btn` / 表格行 `--row-hover` |
| active | `translateY(1px)` 或 `scale(.985)` | `.btn` / `.clickable` |
| focus-visible | `--accent` 2px 描边 | 全局 `:focus-visible`、表单 focus ring |
| disabled | `opacity .45`，保留原语义色，不改变形状 | `.btn` / `:where(button)` / 表单控件 |
| loading | `.spinner`（`hm-spin`）用于操作等待，`.skeleton`（`hm-shimmer`）用于逐秒数据/卡片未就绪；不用空白代替加载 | `.spinner` / `.skeleton` / dashboard 连接状态部件 |
| empty | `.empty-box` / `.empty` / `td.empty`，并给可操作下一步文案 | 列表、表格、图表无数据 |
| error | `.toast.alert` / `.banner.warn|alert`，附可操作下一步，不暴露堆栈 | 采集失败、构建产物未更新、接口异常 |
| success | `.toast.ok` / `.banner.ok` / `.chip.ok` / `.bar.ok`，带文字不只用绿色 | 保存成功、目标达成、报告生成完成 |
| 语义色扩展 | ok / warn / alert 之外，info / away / fatigued 同样贯穿 toast、banner、chip、bar | `--chip-*` / `--fatigued-*` / `--grad-*` |
| offline / 弱网 | 演示模式可脱离摄像头运行；dashboard 连接状态部件显示断开；恢复后重新拉取；canvas 无数据走 `.empty-box`；toast 不堆叠 | dashboard 专属部件 / `.toasts` |
| 主题切换 | `document` 事件 `hm-theme` 广播，canvas 图表重绘；不整页刷新 | `[data-theme-toggle]` / `--cv-*` |

- **状态优先级**：error > loading > empty > content；同一区域只呈现一个主状态，避免叠加闪烁。
- **语义一致性**：ok / warn / alert 三态在 toast、banner、chip、bar 上保持同一含义，不跨页面改义。

## Content voice

- **总调性**：简体中文、克制、数据导向、不夸张。陈述观察到的状态与数值，不替用户下判断。
- **术语**：统一使用「专注 / 离开 / 疲劳 / 离线 / 演示模式 / 逐秒 / 近 10 分钟 / 本周」等词；不写「AI 判定你没认真」「状态极佳」等主观结论。
- **数字表达**：数值带单位与时间窗，避免「显著提升」「大幅改善」等无基准形容词；趋势用方向与区间描述。
- **错误提示**：必须给可操作下一步。例：「摄像头未连接，可切换到演示模式继续查看」；「前端已修改但未生效，请执行 `pnpm run build` 后刷新」。
- **隐私文案**：涉及采集与同步的位置（dashboard、设置、家长简版、嵌入挂件）必须明确写出「只同步数值、不同步画面」，不使用模糊的「保护隐私」一笔带过。
- **状态文案**：语义状态同时给文字/图标，避免「红色=差」这类纯颜色表述；疲劳态用独立文字标签。
- **版本展示**：由 `.ver-chip` 统一呈现，取自 `Config().version`，任何页面不手写版本号。
- **一致性**：报告页与周报页虽用独立版式，术语与语气与站内页面保持一致，不因换版式改措辞。
- **禁用**：感叹号堆砌、营销化最高级、把模型输出写成结论性诊断、无必要的中英混排、用「立即」「马上」制造紧迫感。

## Implementation constraints

- **框架与托管**：Vue3 + Vite7 MPA，14 个入口位于 `frontend/pages/<key>/index.html`；构建产物落在 `static/app/pages/<key>/index.html`，由 FastAPI `FileResponse` 托管；`/static` 由 `StaticFiles` 挂载。改前端**必须** `pnpm run build` 才生效，不直接手改 `static/app` 产物。
- **样式分层（唯一契约）**：所有页面 `<head>` 必须引入 `/static/css/pages.css`，且排在页面 `<style>` 之前。`static/css/pages.css` 是全站唯一令牌与通用组件来源；`static/css/style.css` 仅 dashboard 专属部件；`frontend/src/styles/tokens.css` 仅 coach 附加件；各页内联 `<style>` 仅页面专属布局；`backend/report/generator.py` 与 `backend/report/weekly.py` 内联 `<style>` 仅报告专属版式。**禁止再新建并行 design-system 层或第二套 `:root` 令牌表**；本文件不复刻令牌定义、不构成令牌表。
- **主题机制**：默认暗色，`html[data-theme="light"]` 浅色覆盖；顶栏 `[data-theme-toggle]` 切换；构建期注入 `THEME_BOOT` 在首帧前设 `data-theme` 防闪烁；`localStorage` 键 `hm-theme`；切换广播 `document` 事件 `hm-theme` 供 canvas 图表重绘。
- **版本机制**：静态资源 URL 必须带 `?v=<Config().version>`。版本号唯一来源是 `backend/version.py` 的 `__version__`（当前 `"1.16.0"`）；`config.version`、`frontend/package.json`、README、pyproject 动态版本均从此处取值，禁止多处硬编码漂移。
- **测试硬约束（字面量，不可「优化」掉）**
  - 所有页面必须含字面量 `class="topnav"` 与 `/static/css/pages.css` 链接 —— `tests/e2e_demo.py:706-708,722-723,728-734`、`tests/test_coach_ai.py:256`、`tests/test_fixes_round2.py:396,403`。
  - dashboard 必须含 `kpi-strip`、`plan-card prominent`、`deskText`。
  - 部分页须含 `type="module"`。
  - 静态资源 URL 必须带 `?v=<Config().version>`。
- **性能与动效**：过渡统一 `--dur-*` + `--ease`；`prefers-reduced-motion` 全量降级；canvas 图表仅在 `hm-theme` 与数据更新时重绘；逐秒更新不触发整页重排。
- **兼容性**：双主题、窄屏至 380px、表格横向滚动、嵌入挂件不污染宿主。浏览器最低版本矩阵缺证据，见 Open questions。
- **测试与截图预期**：上述 e2e 与单测是回归门禁；本文件不做像素还原或视觉参考比对。需要视觉裁决时走 `visual-verdict` skill 加 dsh 视觉工具，`DESIGN.md` 仅作支撑上下文；当前仓库无已批准截图基线，是否新增截图门禁见 Open questions。
- **应用方式**：做 UI 决策前引用本文件对应小节并复用已记录组件/令牌；实现暴露矛盾时更新本文件或追加 Open question；委派实现时把相关小节作为约束性上下文交给 `omd-agent-designer` 角色卡。

## Open questions

- [ ] 学生 / 家长 / 教师三类真实用户的优先级与禁用场景是什么，课堂端是否允许展示个体排名？ · owner: 产品负责人 · 影响: Personas and jobs 的优先级、Product goals 的非目标边界、classroom 与 screen 的信息密度。
- [ ] 目标浏览器与最低版本矩阵、投屏与强光设备清单是什么？ · owner: 前端维护者 · 影响: Accessibility 的对比度验收方式、Responsive behavior 是否需补充 1100px 之外的断点。
- [ ] 是否存在已批准的视觉参考稿、截图基线或 Playwright 基线？ · owner: 设计负责人 · 影响: 是否启动 visual-verdict 通道、Implementation constraints 是否新增截图门禁（当前无证据）。
- [ ] 「只同步数值、不同步画面」的字段白名单、数据留存周期与对外嵌入契约是什么？ · owner: 后端与隐私负责人 · 影响: Content voice 隐私文案、widget / embed 对外契约、报告与周报的数据层。
- [ ] 成功信号的量化阈值（专注时长、周报打开率等）与埋点 schema 是否已有？ · owner: 产品/数据 · 影响: Product goals 的成功信号从「约束达标 / 测试全绿」升级为可度量指标。
- [ ] 报告页局部版式令牌（`--panel` / `--panel-2` / `--text-2` / `--dim2`）后续是否收敛进 `pages.css`，还是永久保留为受控例外？ · owner: 前端维护者 · 影响: Implementation constraints 的分层契约、是否形成事实上的第二套令牌层。
