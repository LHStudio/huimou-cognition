# 慧眸认知（HuiMou Cognition）

**多模态学习状态感知系统** —— 只用一台普通电脑摄像头，把"学习状态"从不可见的自我感觉，
变成可量化、可回顾、可改进的数据资产。视线 / 头部姿态 / 眨眼疲劳 / 表情 / 键鼠行为六维融合，
实时评分、提前 30 秒分心预警、番茄钟干预、AI 学习教练与完整学习报告。

- **当前版本**：v1.5.6 · **Design by LHStudio**
- **开源地址**：https://github.com/LHStudio/huimou-cognition
- **隐私承诺**：全部画面仅在本机处理，只保存数值化指标，视频不出本机；支持人脸打码模式

---

## 功能总览

| 模块 | 能力 |
| --- | --- |
| 视线估计 | MediaPipe Face Mesh 478 点 + 虹膜关键点，虹膜-眼眶归一化偏移融合头部姿态 → 综合注视方向与九宫格方位 |
| 头部姿态 | 6 点 3D 人脸模型 + solvePnP 解算偏航/俯仰/侧倾，EMA 平滑；校准后锁定学习者身份（多人同框主脸不漂移） |
| 眨眼与疲劳 | EAR 眨眼状态机、眨眼频率、**PERCLOS**（60s 闭眼占比）、长时间闭眼检测、MAR 哈欠检测 |
| 六维注意力融合 | 视线 38% / 头部 20% / 姿态稳定 15% / 清醒 12% / 键鼠投入 9% / 表情 6%，×视线门控×疲劳封顶×干扰折扣；**不对称平滑**（升分 0.6s / 降分 1.2s 时间常数——进入专注更快跟手，分心回落仍防抖）；五状态机（专注/一般/分心/疲劳/离开）带滞回与最短驻留 |
| 桌面悬浮窗 | 置顶圆球实时显示分数（颜色随状态），单击展开竖排详情，双击回主界面，可拖动、右键退出（零依赖 tkinter，每秒轮询 `/api/live` 数值快照） |
| 分心预测 | **双模型选型**：自研逻辑回归（基线）+ 自研时序模型（1D-CNN 949 参数 / LSTM 1617 参数，`config` 一键切换，纯 NumPy BPTT），同一时间切分回测对比自动选型，**提前 30 秒**预警；时序模型经 Platt 概率校准 |
| 表情识别 | Blendshapes → 困惑/无聊/微笑强度 + **自训练分类头**（规则蒸馏冷启动 + 在线采样 + 人工标注增量训练）双路融合 |
| 番茄钟与目标 | 25/5 专注-休息循环，**自适应模式**（疲劳趋势自动缩短专注、延长休息）；目标时长×目标分数进度环，达成触发祝贺 |
| AI 学习评价 | 会话结束自动生成六维评分 + 亮点/待改进/下一步动作；规则引擎（离线可复现）先出、大模型智能体补总评，支持追问 |
| AI 学习教练 | 智能体模式：9 个工具主动取数（含**本地课程资料/错题本检索** search_notes）+ 动作执行 + 多轮记忆；接国产大模型（DeepSeek 等 OpenAI 兼容端点），未配置自动回退离线规则引擎 |
| 桌面活动监控 | 前台窗口分类（学习/娱乐/其他/挂机，仅本机、不截屏），娱乐停留过久提醒；键鼠仅统计频次不记录内容 |
| 环境与同伴感知 | 光线不足提醒、第二张人脸检测（他人干扰，计分 0.72 折扣）、**疑似使用手机启发式**（深度低头+无键鼠+非学习应用，自律参考） |
| 学习小组 | 同 WiFi 自动发现（UDP 广播，免输 IP），数值上报（无画面），实时排行 + 本周专注榜/打卡/连续天数 |
| 课堂模式 | 单摄像头最多 9 席逐人注意力、班级分布、需关注名单；演示模式生成 6 人虚拟课堂 |
| 报告与画像 | 单文件 HTML 报告（注意力曲线/状态分布/雷达/逐分钟/疲劳/桌面/表情/章节低谷定位）；学习画像、注意力周报（本周 vs 上周） |
| 数据大屏 / 家长端 | `/screen` 投影大屏（10Hz WS）；`/m` 手机家长端（只读数值）；`/widget` 一行 iframe 嵌入网课平台，`/embed` 演示"分心自动暂停、疲劳自动降速" |
| 成就与日报 | 10 枚徽章 + 连续学习天数 + 周目标；每日定时日报（SMTP 邮件 / 企业微信·钉钉·飞书 Webhook） |
| 隐私打码 | 一键人脸高斯模糊 / 骨架化，打码在分析之后执行，指标照常计算 |
| 演示模式 | 无摄像头跑完整链路（模拟行为信号走真实评分链路）；**答辩演示面板由设置页开关控制**（v1.5.6），快捷键 1/2/3/4/0 联动剧本跳转 |

## 页面导览

| 路由 | 页面 | 说明 |
| --- | --- | --- |
| `/` | 仪表盘 | 实时视频 + KPI + 曲线/雷达/时间轴 + 学习计划 + AI 评价 |
| `/evaluation` | AI 评价 | 评价详情与历史 |
| `/analytics` | 学习画像 | 今日/累计/最佳时段 + 成就徽章墙 |
| `/reports` | 历史报告 | 会话列表，CSV 导出 / 删除（隐私清理） |
| `/model` | 模型卡片 | 特征权重、双模型回测对比、表情分类头混淆矩阵 |
| `/group` | 学习小组 | 创建/加入/排行榜/周榜打卡 |
| `/classroom` | 课堂模式 | 教师端逐人注意力看板：**座位布局视图**（讲台+按排就座）+ **考勤签到表**（签到时间/累计在场/到课率） |
| `/weekly` | 周报 | 近 7 天 vs 上一周 |
| `/screen` | 数据大屏 | 投影/展台实时视图 |
| `/m` | 家长端 | 手机只读视图 |
| `/embed` | 嵌入示例 | 网课平台接入演示 + 章节打点 |
| `/settings` | **设置**（v1.5.6） | 演示面板开关、桌面悬浮窗开关等运行时偏好（持久化到 `data/settings.json`） |
| `/about` | **关于**（v1.5.6） | 项目名、版本号、Design by LHStudio、技术栈与隐私声明 |

> 演示面板默认隐藏：在 **设置页** 打开「在仪表盘显示答辩演示面板」后，仪表盘右栏才会出现
> 演示快捷按钮，快捷键 `1/2/3/4/0` 同步生效；关闭后隐藏并停用，日常学习不受干扰。

### 桌面悬浮窗（v1.5.8，v1.5.9 起支持即时开关）

在设置页开启「桌面悬浮窗」（或 `run_app.py --floating`，或直接点仪表盘顶栏的
**「悬浮窗」按钮**——启动器监视线程几秒内生效、无需重启），即可得到一个
**置顶悬浮球**：圆形小窗实时显示当前注意力分数（颜色随状态变化），看网课/写作业时始终可见。

- **单击圆球** → 展开竖排详情（分数/状态/专注时长/番茄钟/目标/表情/键鼠/分心风险）
- **双击详情面板** → 回到完整主界面；面板右上「—」单击收起
- 圆球可按住拖动换位置；**右键**菜单：回主界面 / 展开收起 / 退出悬浮窗
- 每秒轮询 `/api/live` 只取数值快照（零额外依赖，tkinter 标准库实现）

---

## 快速开始

### 1. 安装

```powershell
# 方式一：桌面应用（推荐 · 原生独立窗口，非浏览器；关窗即退出）
双击项目里的「慧眸认知.pyw」  # 无任何 CMD 窗口；也可右键它"发送到 → 桌面快捷方式"
双击桌面「慧眸认知」快捷方式  # 安装过的话；或双击 安装桌面快捷方式.bat 重建
双击 start_app.bat           # 等效入口；可带参数：start_app.bat --demo --floating

# 方式二：一键脚本（Windows，自动创建虚拟环境，浏览器打开）
双击 start.bat
```

```bash
# 方式三：手动
python -m venv .venv
.venv\Scripts\activate        # Windows
pip install -r requirements.txt
```

依赖：Python 3.9–3.12 · FastAPI · uvicorn · OpenCV · MediaPipe · NumPy
（演示模式与报告渲染仅需 FastAPI/uvicorn，无 GPU 要求）

### 2. 运行

```bash
python run_app.py             # 桌面应用：pywebview 原生窗口（WebView2 渲染，独立进程与任务栏图标，
                              # 非 Edge 浏览器；pywebview 不可用时自动回退 Edge/Chrome App 模式）
python run_app.py --demo      # 桌面应用 · 演示模式；--floating 同时打开置顶悬浮球
python run_app.py --browser   # 强制使用 Edge/Chrome App 窗口（心跳看护，关窗即退出）
python run_app.py --no-window # 仅起服务不开窗口（调试用）
python run.py                 # 摄像头模式，自动打开浏览器 http://127.0.0.1:8012
python run.py --demo          # 演示模式（无摄像头，1 倍速模拟）
python run.py --demo --demo-speed 5   # 演示 5 倍速（快捷方式：start_demo.bat）
python run.py --camera 1 --port 8080  # 指定摄像头与端口
python run.py --host 0.0.0.0  # 局域网模式：手机/平板通过 http://<本机IP>:8012 访问
python run.py --restart       # 端口被旧实例占用时，自动停止旧实例后重启
python stop.py                # 清理本机残留的慧眸实例（也可双击 stop.bat）
```

> **端口冲突**：启动时会打印占用进程的 PID/命令行/启动时间与现成的停止命令；
> `--restart` 自动清理旧实例，`stop.py` 一次性清掉本机所有残留进程。

### 3. 使用流程

1. 打开仪表盘，允许摄像头（桌面端由 OpenCV 直接打开）。
2. 点击 **校准**：正视屏幕约 3 秒采集个人基线（首次启动会自动校准）；校准完成即
   **锁定学习者身份**——多人同框、短暂遮挡后回来，主脸都稳定锁定在学习者本人。
3. 在「学习计划」中设定 **目标时长 / 目标分数**，可选开启 **番茄钟**，点击 **开始会话**。
4. 学习过程中：光线不足、他人入镜、低头过久、久坐、娱乐应用停留过久、困惑表情、
   分心预警等都会触发提醒（可开启 TTS 语音播报）；答辩演示需先在设置页开启演示面板。
5. 点击 **结束并生成报告**，查看完整 HTML 报告；历史 `/reports`、趋势 `/analytics`、
   多人排名 `/group`。

---

## 技术架构

```
┌───────────────────────────── 浏览器仪表盘 (static/) ─────────────────────────────┐
│  WebSocket 实时指标(10Hz)   注意力曲线/雷达/时间轴/事件流 (原生 Canvas，零依赖)      │
└──────────────▲──────────────────────────────────────────────────────────────────┘
               │ WebSocket / MJPEG / REST
┌──────────────┴──────────────── FastAPI 后端 (backend/app.py) ────────────────────┐
│  会话管理 SessionManager ── 采样(2Hz) ── 事件检测 ── 快照推送                       │
│        ▼                                                                          │
│  注意力融合 AttentionScorer ← 分心预测 Predictor ← Timeseries 时序分析 ── 报告生成   │
│        ▲                                                                          │
│  处理流水线 Pipeline (thread)                                                      │
│   摄像头模式: OpenCV 采集 → Face Mesh(478点) → 头姿/视线/眨眼/行为 → 画面叠加        │
│              （自适应跳帧：CPU 吃紧自动增大跳帧步长，恢复后回落）                     │
│   桌面监控 (thread): 前台窗口 → 学习/娱乐分类 ── 数值并入会话 ──┐                    │
│   演示模式: DemoSource 模拟信号 ──────────────────────────┴───┘                    │
│                                                                                   │
│  学习小组: 成员上报线程 → 组长汇总 → /group 排行榜 + 周榜/打卡（局域网，只传数值）     │
│  课堂模式: 单摄像头多脸(≤9 席) → 逐人评分/轨迹 → /classroom 看板                    │
│  教练/评价: /api/coach（LLM⇄离线回退）· 六维规则评分 + 智能体文案                    │
│  存储: SQLite (sessions/records/events/chapters/evaluations) · 校准基线 · settings  │
└───────────────────────────────────────────────────────────────────────────────────┘
```

---

## 算法说明（要点）

1. **视线估计**：虹膜中心相对眼眶中心的归一化偏移，左右眼按"外眼角朝向"统一符号后平均
   （避免两眼抵消），经校准基线消除个体差异，映射为眼球偏转角；`combined = 头部偏航 + 眼球偏转`。
2. **头部姿态**：6 点 3D 模型 + `solvePnP`（ITERATIVE）+ RQ 分解欧拉角，符号约定集中
   在 `config.py`（`yaw_sign/pitch_sign/roll_sign`）。
3. **眨眼与疲劳**：EAR 低于开眼基线×0.62 判闭眼，40–800ms 计一次眨眼；PERCLOS 60s 滑窗
   闭眼占比 ≥0.30 进入疲劳（解除阈值 0.16 滞回）；>1.5s 长闭眼单独告警。
4. **六维融合**：加权求和 ×100，幂曲线偏离惩罚（小偏差宽容、远距重罚）、视线门控
   （视线严重偏离时其他维度无法独立撑起高分）、疲劳封顶、他人干扰折扣。
5. **状态机**：候选状态需持续满足条件（专注 2s / 分心 2.5s / 疲劳 4s），最短驻留 1.2s 防抖。
6. **分心预测**：最近 30s 十维窗口统计 → 未来 30s 是否分心；样本 ≥120 后时序卷积与逻辑
   回归按"F1 不低于基线 0.02 且虚警率 ≤ 基线×1.5"自动选型，Platt 校准统一概率尺度；
   会话结束自动增量重训。
7. **阅读姿态**：低头 ≤12° 免罚区（看资料/记笔记不误报分心）。
8. **自适应跳帧**（v1.5.7）：以"分析占用的 CPU 份额"（单次耗时 × 实际分析频率）为判据，
   >60% 自动增大跳帧步长（上限 4）、<30% 回落（滞回设计，不抖动）；跳帧帧复用上次
   分析结果重绘叠加层，画面与隐私打码稳定不闪烁。分析器全部按时间戳计时，跳帧不影响指标正确性。

全部阈值与权重集中在 `config.py`，便于调参与二次开发。

---

## 项目结构

```
huimou-cognition/
├── run.py                     # 启动入口（argparse + uvicorn + 端口占用诊断）
├── 慧眸认知.pyw               # 双击启动（无控制台）；可右键"发送到桌面快捷方式"
├── run_app.py                 # 桌面应用启动器（pywebview 原生窗口优先 + 悬浮窗 + Edge 回退 + 心跳看护）
├── stop.py                    # 残留进程清理
├── config.py                  # 全部阈值/权重/符号约定集中配置
├── backend/
│   ├── app.py                 # FastAPI：REST + WebSocket + MJPEG + 全部子页面
│   ├── app_settings.py        # 运行时用户设置（演示面板/悬浮窗开关，持久化 data/settings.json）
│   ├── pages.py               # 全站统一顶栏/导航（子页面共用）
│   ├── floating.py            # 桌面悬浮窗（置顶圆球 + 详情面板，零依赖 tkinter）
│   ├── pipeline.py            # 采集/分析/编码线程（自适应跳帧、断线重连、隐私打码）
│   ├── session_manager.py     # 会话编排：六维评分、采样、事件、预测、目标/番茄钟
│   ├── demo.py                # 演示模式行为模拟器（9 阶段剧本 + 快捷键跳转）
│   ├── desktop.py             # 桌面活动监控（窗口分类 + 键鼠频次）
│   ├── group.py / classroom.py / achievements.py / analytics.py
│   ├── coach.py / evaluation.py / notify.py / pomodoro.py
│   ├── notes.py               # 本地课程资料/错题本检索（教练 search_notes 工具，轻量 RAG）
│   ├── vision/                # face_mesh / head_pose / gaze / blink / behavior /
│   │                          # expression / expression_head / analyzer / overlay
│   ├── attention/             # scorer / predictor / temporal / timeseries
│   ├── storage/session_store.py  # SQLite 持久化（含旧库自动迁移）
│   └── report/                # svg_charts / weekly / generator（报告页生成）
├── static/                    # 浏览器仪表盘（原生 JS，零依赖）
│   ├── index.html · css/ · js/
├── tests/                     # e2e + 回归 + 模型单元测试（见下）
├── docs/                      # AI 模型与声明 / 评价指标对照 / 赛事合规对照
├── models/                    # MediaPipe Tasks 模型缓存（.task 不进库）
└── data/                      # SQLite / 校准基线 / 报告 / 预测模型 / settings.json
```

---

## API 一览（常用）

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/video_feed` · `/api/snapshot` | MJPEG 实时流 / 单帧快照降级 |
| WS | `/ws` | 实时指标（10Hz）+ 事件推送（`?quiet=1` 为页面在场心跳） |
| POST | `/api/session/start` \| `/stop` | 开始（可带 `goal_minutes`/`goal_score`）/ 结束会话 |
| POST | `/api/pomodoro/start` \| `/stop` | 番茄钟控制 |
| GET | `/api/session/{id}/export.csv` | 指标 CSV 导出（Excel 中文兼容） |
| POST | `/api/camera/restart` | 摄像头热重启 |
| GET | `/api/analytics/overview` · `/api/weekly` | 画像 / 周报数据 |
| GET | `/api/model/card` | 模型卡片（双模型对比 + 表情分类头） |
| GET/POST | `/api/evaluation/*` · `/api/coach/*` | AI 评价与学习教练 |
| POST | `/api/classroom/start` \| `/stop` · GET `/api/classroom/board` | 课堂模式 |
| POST | `/api/calibration/start` \| `/reset` | 校准 |
| GET/POST | `/api/privacy` | 隐私打码（`enabled`, `style=blur\|skeleton`） |
| GET/POST | `/api/settings` | **运行时设置**（v1.5.6：`demo_panel` 等） |
| POST | `/api/demo/trigger` | 演示触发（`kind=distracted\|fatigued\|extra_face\|away\|focused`） |
| GET/POST | `/api/group/*` | 学习小组（发现/创建/加入/上报/排行榜） |
| GET | `/api/health` · `/api/live` | 完整诊断 / 轻量实时快照 |
| GET | `/report/{id}` · `/reports` · `/analytics` · `/evaluation` · `/group` · `/model` · `/classroom` · `/weekly` · `/screen` · `/m` · `/widget` · `/embed` · `/settings` · `/about` | 全部页面 |

---

## 测试

```bash
.venv\Scripts\python tests\e2e_demo.py              # 端到端冒烟（230 项断言，演示模式）
.venv\Scripts\python tests\test_regressions.py      # 针对性回归（41 项）
.venv\Scripts\python tests\test_fixes_round2.py     # 第二轮修复回归（36 项）
.venv\Scripts\python tests\test_temporal.py         # 时序卷积模型（29 项，纯 numpy）
.venv\Scripts\python tests\test_expression_head.py  # 表情分类头（39 项，纯 numpy）
.venv\Scripts\python tests\test_evaluation.py       # AI 学习评价（37 项）
```

e2e 覆盖：健康检查/校准/会话全流程/番茄钟/WS 指标与事件/报告与章节低谷定位/教练/模型卡片/
小组周榜打卡/课堂模式/周报/大屏/CSV/隐私打码/演示触发/小组自动发现/快照降级/端口占用提示/
**设置页与关于页/演示面板开关与设置 API 往返**（v1.5.6）。测试默认 `HM_NO_DOTENV=1` 强制离线。

## 可选配置

**每日学习日报**（默认关闭）：

```powershell
$env:HM_DAILY_ENABLED = "1"; $env:HM_DAILY_HOUR = "21"
$env:HM_SMTP_HOST = "smtp.qq.com"; $env:HM_SMTP_PORT = "465"
$env:HM_SMTP_USER = "you@qq.com"; $env:HM_SMTP_PASS = "授权码"; $env:HM_SMTP_TO = "parent@example.com"
# 或 Webhook（企业微信/钉钉/飞书机器人）
$env:HM_WEBHOOK = "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=***"
```

**AI 学习教练 / 评价智能体**（可选，未配置走离线规则引擎；推荐项目根目录 `.env`，
参考 `.env.example`；只发送数值摘要，不含画面）：

```
HM_LLM_BASE_URL=https://api.deepseek.com/v1
HM_LLM_API_KEY=sk-***
HM_LLM_MODEL=deepseek-chat
HM_LLM_TIMEOUT=30
HM_LLM_AGENT=1        # 智能体（工具调用）开关
HM_LLM_AGENT_ROUNDS=4
```

## 常见问题

- **端口被占用**：启动时已打印占用进程与停止命令；`--restart` 自动清理，`stop.py` 全清。
- **摄像头打不开**：确认未被占用；`--camera 1` 换设备；或先 `--demo` 体验。运行中掉线
  自动降级快照模式，点「重新连接摄像头」恢复。
- **mediapipe 安装失败**：使用 Python 3.9–3.12（3.13 暂无官方 wheel）。
- **首次启动慢**：MediaPipe Tasks 模型（约 3.7MB）首次自动下载；中文路径自动缓存到
  `%LOCALAPPDATA%\huimou-cognition\`；离线可手动放入 `models/`。
- **画面卡顿**：v1.5.7 起自适应跳帧自动兜底；也可手动调大 `config.py` 的 `process_every_n`。
- **方向反了**：调整 `config.py` 的 `yaw_sign / pitch_sign / roll_sign`。
- **重置个人基线**：删除 `data/calibration.json` 或 `POST /api/calibration/reset`。
- **答辩怎么一键演示**：先到 **设置页** 打开演示面板，回仪表盘按 `1/2/3/4/0`
  （分心/疲劳/他人干扰/离开/恢复），`?`/F1 查看全部快捷键，`S` 开始/结束会话。
- **画面被模糊**：隐私打码模式开启了（PRIVACY 徽标），点「打码 关」关闭；指标不受影响。
- **小组扫不到**：确认同一 WiFi、组长已创建、防火墙放行（TCP+UDP）；小组页「高级」可手填加入。

## 隐私与数据安全

- 画面**仅在本机内存中处理**，不落盘、不上传；数据库只存数值化指标。
- 桌面活动监控仅读取前台窗口标题/进程名分类，不截屏、不记录按键内容。
- 小组排名只在局域网内同步数值（分数/状态/时长），不同步任何画面。
- 一键隐私打码（模糊/骨架化）在分析之后执行，指标照常计算。
- 历史会话可在 `/reports` 逐条删除（记录/事件/评价一并清除）。
- 云端 LLM 仅在显式配置后启用，且只发送聚合数值摘要。

## 应用场景

| 场景 | 价值 |
| --- | --- |
| 中学生 / 大学生自学 | 实时状态感知 + 番茄钟 + 学习报告，用数据建立正反馈循环 |
| 在线学习 / 网课平台 | 一行 iframe 嵌入，定位课程"劝退分钟"，分心自动暂停 |
| 家庭教育 / 托管机构 | 全本地推理、只存数值，无原始视频外传风险；日报推送 |
| 特殊教育 / 康复训练 | 低成本摄像头输出 PERCLOS、专注时长等客观量化指标 |

## 更新日志

### v1.5.9（2026-10-24）

- **修复图表高度失控（重要）**：画布 CSS 为 `width:100% + height:auto` 且没有 width
  属性时，浏览器按"默认宽 300"的宽高比放大显示高度（宽卡片下放大 2.5 倍）；且旧版
  每帧把 `rect.height × dpr` 写回 `canvas.height`，在 Windows 125%/150% 显示缩放
  （devicePixelRatio ≠ 1）下形成 ×dpr 正反馈——**画布逐帧膨胀直至失控**，这就是
  "曲线/雷达卡片高度太大"的真正根因。现在设计高度只从 HTML height 属性读取一次
  并缓存，画布高度精确等于设计值（注意力曲线/雷达减半至 115px）。
- **均值线**：注意力实时曲线中间的固定阈值虚线改为**动态平均值**（可见窗口内
  实时计算，带数值标注），随数据自动调整。
- **悬浮窗即时开关**：仪表盘顶栏新增「悬浮窗」按钮（显示当前开/关状态，点击即切换）；
  启动器新增设置监视线程（每 3 秒），设置页或顶栏按钮修改后**秒级生效**，无需重启。
- **疑似使用手机提醒（启发式）**：深度低头（>28°）+ 键鼠无输入 + 前台非学习应用
  持续 8 秒时触发 `phone_suspect` 事件（180s 节流）。说明：FaceMesh 只有人脸，
  无法直接检测手/手机，这是基于既有信号的自律参考，看纸质材料也会命中；
  真正的手部/物体检测需引入 MediaPipe Pose/Holistic（列入二次开发方向）。
- **桌面启动去 CMD 化**：新增项目内启动程序 **`慧眸认知.pyw`**——双击即开（无任何
  控制台窗口），也可以右键它「发送到 → 桌面快捷方式」自建图标；桌面快捷方式
  重建为指向该程序。修复 pythonw 下 powershell/taskkill/netstat 等子进程闪现
  CMD 黑框的问题（全部子进程显式加 CREATE_NO_WINDOW）。

### v1.5.8（2026-10-24）

- **评分响应优化**：注意力分数改为**不对称平滑**——上升侧时间常数 1.2s → 0.6s（回到
  屏幕/专注时分数更快跟手），下降侧保持 1.2s（分心回落仍防抖）；专注状态驻留
  3s → 2s（更快进入专注）；键鼠投入满分阈值 120 次/分 → **60 次/分**（正常打字/操作
  节奏即可拉满投入分，旧值几乎达不到导致该维度拉分不明显）。
- **桌面悬浮窗**（设置页开关 / `--floating`）：置顶圆形悬浮球实时显示当前分数
  （颜色随专注/分心/疲劳等状态变化），看网课时始终可见；单击展开竖排详情
  （分数/状态/专注时长/番茄钟/目标/表情/键鼠/分心风险），双击详情回完整主界面，
  圆球可拖动、右键退出。零额外依赖（tkinter 标准库），每秒轮询 `/api/live` 数值快照。
- **摆脱浏览器窗口**：桌面应用默认改用 **pywebview（WebView2）原生窗口**——独立
  python 进程与任务栏图标（自动设置应用 ICO），与 DeepSeek 等桌面版同类架构
  （底层同样是系统 WebView 渲染 Web 页面）；窗口关闭即停服务（不再需要心跳看护）。
  pywebview 未安装或初始化失败时自动回退 Edge/Chrome App 模式，`--browser` 可强制回退。
- 新增依赖：`pywebview>=5.0`（requirements.txt；仅桌面原生窗口用，服务本身零新增依赖）。

### v1.5.7（2026-10-24）

- **修复摄像头模式人脸"一闪一闪"**：v1.5.6 自适应跳帧在低配机上触发后，跳过的帧会
  画出"未检测到人脸"的空 HUD，画面在「人脸网格+已检测 ↔ 空面板+未检测」之间高频
  闪烁。现在跳帧帧**复用最近一次分析结果重绘叠加层**（网格/指标/隐私打码全部稳定）；
  跳帧判据从"单次分析耗时"改为"分析占用的 CPU 份额"（耗时×实际分析频率，>60% 升档、
  <30% 回落，天然滞回不抖动）——正常机器不会再触发跳帧。
- **桌面应用启动提速**（~3s）：mediapipe（导入需 1-3s）改为**惰性加载**——`available()`
  用 find_spec 只查元数据，真正 import 推迟到摄像头线程构造分析器时，服务启动关键路径
  不再被阻塞（`import backend.app` 3.10s → 1.45s；演示模式完全不再导入 mediapipe）；
  启动时的僵尸窗口 CIM 扫描（1-3s）改为与后台服务启动**并行执行**；健康检查轮询
  0.3s → 0.12s。实测 `run_app.py` 拉起到服务就绪 ≈ 3.2s。
- **桌面应用关闭提速**（10s+ → ~3s）：看护轮询 2s → 1s、宽限期 8s → 4s；窗口进程已
  退出且心跳已停 2.5 秒即立刻收尾；常规退出不再做全量 CIM 扫描（改为直接结束自己
  拉起的窗口进程），仅检测到"窗口被残留进程转交托管"时才做全量清理；首次心跳出现
  前用 12s 宽限期，避免冷启动慢加载被误杀。

### v1.5.6（2026-10-24）

- **设置页**（`/settings`）：新增运行时设置中心，演示面板开关（`data/settings.json`
  持久化 + 内存覆盖层），开关即时保存；仪表盘演示卡片与 `1/2/3/4/0` 快捷键改为
  **默认隐藏、开关控制**（跨标签页 `visibilitychange` 自动同步）。
- **关于页**（`/about`）：项目名 / 版本号 / Design by LHStudio / 技术栈 / 隐私声明 /
  运行环境；导航与页脚新增「设置」「关于」入口。
- **性能**：摄像头模式**自适应跳帧**（分析耗时超帧预算 60% 自动增大步长，空闲回落）；
  前端画布尺寸缓存（消除 10Hz×5 画布的常态重分配与强制回流）；注意力曲线 2.5Hz
  降采样 + 空闲时不再堆积 t=0 死点（旧版页面闲置会持续累积 6000 个同坐标点）。
- **修复**：仪表盘 Gauge 底部弧端与 0/100 刻度被裁剪、低分指针圆点不可见（半径/圆心
  按画布自适应）；快照降级定时器泄漏与 `mjpegRetries` 不复位；WS 重连重入保护；
  校准按钮进行中可重复触发；开始会话按钮连点保护；评价/追问 LLM 请求 60s 超时
  （不再永久卡死按钮）；演示触发状态显示英文原值改中文；全黑环境亮度 KPI 不更新；
  演示模式下残留「重连摄像头」按钮；帮助浮层演示快捷键文案与实际开关行为不一致。
- **UI 一致性**：清除全站残留海军蓝表面色（顶栏 chips / toast / 视频区 / 图表底弧 /
  小组·课堂·大屏·嵌入等子页面按钮边框），统一为 Linear/Geist 式中性令牌；
  图例色与图表实际用色对齐；版本号缓存参数统一（修复 `style.css` 仍挂 v1.5.3 的漏更）。

### v1.5.5（2026-10-24）

- 修复摄像头模式每帧 `analysis error: deque index out of range`：YawnDetector 频率
  公式在空窗口时未保护 `self.times[0]`，首帧起每帧抛 IndexError。

### v1.5.4（2026-10-24）

- 修复桌面应用「打开即已断开/子页拒绝连接」：改为**在场心跳看护**（每页一条静默 WS
  + 3 秒 sendBeacon 兜底，两者消失超宽限期才停服务）；启动前清理僵尸应用窗口；
  服务启动默认携带 `--restart`。

### v1.5.0 – v1.5.3（2026-10-24）

- v1.5.0 全站设计系统升级（Linear/Geist 式中性暗色）+ 历史报告 CSV 导出/删除 + `/api/live`；
- v1.5.1 主脸身份锁定 + 视觉重调；v1.5.2 桌面应用窗口模式（`run_app.py`）；
- v1.5.3 修复 pythonw 闪退（stdout 重定向）+ 桌面快捷方式安装脚本。

更早版本记录见 Git 历史。

---

## 二次开发方向

### 已实现（v1.6.0 / v1.6.1 起内置）

- **课堂考勤签到 + 座位布局视图**：`/classroom` 按教室方位渲染座位图（讲台 + 每排 3 席），
  自动记录每人首次出现时刻（签到）、累计在场时长，看板给出到课人数与到课率；
  数据在 `GET /api/classroom/board` 的 `attendance` 与逐行 `first_seen/present_s` 字段。
- **教练本地资料检索（轻量 RAG）**：把课程笔记/错题整理放入 `data/notes/`（.md/.txt，
  支持子目录，已自动生成示例错题本），智能体模式下的 `search_notes` 工具会按关键词
  检索最相关段落作为讲题依据——"哪里不懂问哪里"。检索零依赖：段落切块 + 中英文
  2-gram 关键词命中打分（`backend/notes.py`，30s 缓存自动感知文件增改）。
- **时序模型升级（LSTM 后端）**：`backend/attention/temporal_lstm.py` 提供与 1D-CNN
  完全同接口的 LSTM（纯 NumPy BPTT，1617 参数），`config.predict_temporal_model`
  （或环境变量 `HM_TEMPORAL_MODEL=lstm`）一键切换；选型回测、Platt 校准、阈值标定、
  模型卡片展示对两种后端通用，权重落盘协议按 arch 元信息自动分发载入。

### 待办与实现指引

- **头姿/视线 CNN 化（大角度二档）**：`pip install onnxruntime`，用 6DRepNet 的
  deploy/ONNX 权重，在 `vision/head_pose.py` 增加 `CnnHeadPose`（接口与 solvePnP 版
  一致：`estimate(pts, w, h) → (yaw, pitch, roll)`），`config.py` 加开关，建议仅在
  `|yaw| > 25°` 时启用 CNN 输出做融合，避免常速场景额外开销。
- **课堂身体姿态特征（举手/转身/趴桌）**：引入 MediaPipe Pose（upper_body_only），
  在 `pipeline` 的分析帧上补跑上半身关键点，特征 = 手腕相对肩/耳高度、躯干倾角，
  逐人接入 `classroom.ClassroomTracker`（干扰脸已有逐人槽位机制 `_extra_slot` 可复用）；
  跟踪增强可基于 `analyzer._match_tracks` 的质心贪心框架扩展特征维度。
- **多摄像头/多源**：把 `Pipeline` 的摄像头源抽象为 Source 接口（camera/demo 已是
  两个实现），每源一条采集线程 + 独立 seat 映射，`/classroom` 看板按源分列。

## 更新日志

### v1.6.1（2026-10-24）

- **时序模型升级：LSTM 后端**（二次开发路线图第一项落地）：新增
  `backend/attention/temporal_lstm.py`——纯 NumPy LSTM（hidden=16，1617 参数，
  手工 BPTT 反向传播），与 1D-CNN **完全同接口**（predict_proba/fit/序列化），
  经有限差分梯度校验（相对误差 < 1e-5）。`config.predict_temporal_model = "cnn" | "lstm"`
  （或环境变量 `HM_TEMPORAL_MODEL`）一键切换；选型回测对比、Platt 概率校准、
  虚警率阈值标定、在线推理分发（按落盘权重的 arch 元信息）与模型卡片展示对两种
  后端通用。新增 16 项单元测试（tests/test_temporal_lstm.py，含梯度校验、
  序列化往返、后端开关端到端）。
- 模型卡片页时序模型名称/架构随实际后端动态显示（不再硬编码 1D-CNN）。

### v1.6.0（2026-10-24）

- **课堂考勤签到 + 座位布局视图**：教师端 `/classroom` 改为座位布局视图
  （讲台 + 每排 3 席，与教室方位一致），自动记录每名学生首次被检测到的时间
  （签到）与累计在场时长，新增「考勤签到」表与到课人数/到课率 KPI；
  `/api/classroom/board` 新增 `attendance` 汇总与逐行 `first_seen/present_s`。
- **教练本地资料检索（轻量 RAG）**：新增 `data/notes/` 本地资料库（.md/.txt，
  首次启动自动生成示例错题本），AI 学习教练新增第 9 个工具 `search_notes`——
  涉及具体知识点/题目的问题自动检索最相关段落作为讲题依据；零外部依赖
  （段落切块 + 中英文 2-gram 关键词打分，`backend/notes.py`）。
- `/api/coach/status` 的 `tools` 字段改为始终列出注册工具全集（离线模式下亦可见）。

## 作者

**Design by LHStudio** · 慧眸认知 HuiMou Cognition
开源地址：https://github.com/LHStudio/huimou-cognition
本项目仅供参考与研究使用，不构成医疗或健康建议。
