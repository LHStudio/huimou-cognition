/* 慧眸认知 - 仪表盘逻辑：WebSocket 实时数据 + Canvas 图表更新 + 视频流管理 */
// charts.js 作为副作用模块导入：挂载全局 HMCharts（与原生 <script> 行为一致）。
import './charts.js';

(function () {
  "use strict";

  const $ = (id) => document.getElementById(id);

  const els = {
    connDot: $("connDot"), connText: $("connText"),
    modeBadge: $("modeBadge"), sessionTimer: $("sessionTimer"),
    pomoChip: $("pomoChip"), pomoPhase: $("pomoPhase"), pomoTime: $("pomoTime"),
    goalChip: $("goalChip"), goalRingFg: $("goalRingFg"), goalPct: $("goalPct"),
    btnSound: $("btnSound"), btnPrivacy: $("btnPrivacy"),
    btnCalibrate: $("btnCalibrate"), btnStart: $("btnStart"), btnStop: $("btnStop"),
    btnFloating: $("btnFloating"),
    banner: $("banner"), reportBanner: $("reportBanner"),
    reportLink: $("reportLink"), reportSummary: $("reportSummary"),
    videoFeed: $("videoFeed"), videoPlaceholder: $("videoPlaceholder"),
    placeholderTitle: $("placeholderTitle"), placeholderSub: $("placeholderSub"),
    liveBadge: $("liveBadge"), calibOverlay: $("calibOverlay"), calibCount: $("calibCount"),
    fpsText: $("fpsText"), recordsText: $("recordsText"), presentText: $("presentText"),
    deskText: $("deskText"),
    camInfo: $("camInfo"), btnRetryCam: $("btnRetryCam"), aiChain: $("aiChain"),
    statePill: $("statePill"),
    gazeDot: $("gazeDot"), gazeZone: $("gazeZone"), gazeAngles: $("gazeAngles"),
    headYaw: $("headYaw"), headAngles: $("headAngles"),
    blinkRate: $("blinkRate"), blinkExtra: $("blinkExtra"),
    perclosVal: $("perclosVal"), perclosBar: $("perclosBar"),
    alertnessVal: $("alertnessVal"), alertnessBar: $("alertnessBar"), eyeState: $("eyeState"),
    closenessVal: $("closenessVal"), closenessHint: $("closenessHint"),
    fidgetVal: $("fidgetVal"), fidgetBar: $("fidgetBar"), fidgetHint: $("fidgetHint"),
    marVal: $("marVal"), yawnExtra: $("yawnExtra"),
    todayFocus: $("todayFocus"), todaySessions: $("todaySessions"),
    streakVal: $("streakVal"), streakHint: $("streakHint"),
    brightVal: $("brightVal"), brightBar: $("brightBar"), brightHint: $("brightHint"),
    extraVal: $("extraVal"), extraHint: $("extraHint"),
    exprVal: $("exprVal"), exprHint: $("exprHint"),
    riskVal: $("riskVal"), riskBar: $("riskBar"), riskHint: $("riskHint"),
    inputVal: $("inputVal"), inputHint: $("inputHint"),
    forecastBox: $("forecastBox"), forecastBar: $("forecastBar"), forecastText: $("forecastText"),
    eventLog: $("eventLog"), eventCount: $("eventCount"),
    toasts: $("toasts"),
    goalMinutes: $("goalMinutes"), goalScore: $("goalScore"),
    pomoEnable: $("pomoEnable"), pomoFocus: $("pomoFocus"), pomoBreak: $("pomoBreak"),
    btnStartPlan: $("btnStartPlan"), planHint: $("planHint"),
    evalEmpty: $("evalEmpty"), evalBody: $("evalBody"), evalEngine: $("evalEngine"),
    evalRing: $("evalRing"), evalTotal: $("evalTotal"), evalGrade: $("evalGrade"),
    evalHeadline: $("evalHeadline"), evalSummary: $("evalSummary"), evalMeta: $("evalMeta"),
    evalDims: $("evalDims"), evalHighlights: $("evalHighlights"),
    evalIssues: $("evalIssues"), evalActions: $("evalActions"),
    evalAskInput: $("evalAskInput"), evalAskOut: $("evalAskOut"),
    btnEvalRegen: $("btnEvalRegen"), btnEvalAsk: $("btnEvalAsk"),
  };

  const gauge = new HMCharts.Gauge($("gaugeCanvas"));
  const radar = new HMCharts.RadarChart($("radarCanvas"));
  const attChart = new HMCharts.AttentionChart($("attChart"), 600);
  const timeline = new HMCharts.TimelineChart($("timelineCanvas"), 600);
  const weekly = new HMCharts.MiniBars($("weeklyCanvas"));

  let ws = null;
  let wsRetry = 0;
  let sessionActive = false;
  let startInFlight = false;   // 会话启动请求在途标志（防连点）
  let lastCalibActive = false;
  let lastT = 0;
  let chartSessionId = null;
  let chartHydrating = false;
  let eventTotal = 0;
  let extraTotal = 0;
  let bannerTimer = null;
  let soundOn = localStorage.getItem("hm_sound") === "1";
  let lastSpeak = 0;
  let lastEarnedBadgeIds = new Set();
  let badgePollBusy = false;
  const EXPR_CN = { neutral: "中性", thinking: "思考", confused: "困惑",
                    bored: "无聊", happy: "愉悦" };

  /* ---------------- 视频流管理（轮询 + 重试 + 快照降级） ---------------- */
  let videoMode = "none";        // none | mjpeg | snapshot
  let camPollTimer = null;
  let mjpegRetries = 0;
  let snapshotTimer = null;

  function setPlaceholder(title, sub) {
    els.videoPlaceholder.style.display = "flex";
    els.placeholderTitle.textContent = title;
    if (sub) els.placeholderSub.textContent = sub;
  }

  function showRetry() { els.btnRetryCam.classList.remove("hidden"); }
  function hideRetry() { els.btnRetryCam.classList.add("hidden"); }

  function schedulePoll(ms) {
    if (camPollTimer || videoMode === "mjpeg") return;
    camPollTimer = setTimeout(() => { camPollTimer = null; refreshCameraStatus(); }, ms);
  }

  function refreshCameraStatus() {
    fetch("/api/health").then((r) => r.json()).then((h) => {
      if (h.demo) {
        els.modeBadge.textContent = "演示模式";
        els.camInfo.textContent = "";
        hideRetry();
        if (videoMode === "none") {
          setPlaceholder("演示模式 · 模拟数据流", "无需摄像头，所有指标由内置行为模型实时生成");
        }
        // 演示模式下展示 AI 处理链（感知 → 评分 → 预测 → 干预）
        if (els.aiChain) els.aiChain.classList.remove("hidden");
        return;
      }
      if (els.aiChain) els.aiChain.classList.add("hidden");
      els.modeBadge.textContent = "摄像头模式";
      const parts = [];
      if (h.frame_size) parts.push(h.frame_size[0] + "×" + h.frame_size[1]);
      if (h.video_available) parts.push("摄像头 #" + (h.camera_index ?? 0));
      els.camInfo.textContent = parts.join(" · ");
      if (h.video_available) {
        hideRetry();
        startVideo();
      } else if (h.error) {
        if (videoMode === "none") setPlaceholder("视频流不可用", h.error);
        showRetry();
        schedulePoll(4000);
      } else {
        if (videoMode === "none") {
          setPlaceholder("正在初始化摄像头…", "首次启动需加载 AI 模型，通常需要 3-8 秒");
        }
        schedulePoll(1500);
      }
    }).catch(() => schedulePoll(3000));
  }

  function startVideo() {
    if (videoMode === "mjpeg") return;
    videoMode = "mjpeg";
    // 快照降级期间摄像头可能已自行恢复：切回 MJPEG 前清掉快照定时器与重试计数，
    // 否则定时器永久残留（空转）且下次断流会跳过重试直接降级
    if (snapshotTimer) { clearInterval(snapshotTimer); snapshotTimer = null; }
    mjpegRetries = 0;
    els.videoFeed.onerror = () => {
      if (videoMode !== "mjpeg") return;
      videoMode = "none";
      if (mjpegRetries < 2) {
        mjpegRetries += 1;
        setTimeout(() => { if (videoMode === "none") startVideo(); }, 2000);
      } else {
        switchToSnapshot();
      }
    };
    els.videoFeed.onload = () => {
      els.videoFeed.style.display = "block";
      els.videoPlaceholder.style.display = "none";
      els.liveBadge.textContent = "LIVE";
      els.liveBadge.classList.remove("hidden");
      hideRetry();
    };
    els.videoFeed.src = "/video_feed?r=" + Date.now();
  }

  function switchToSnapshot() {
    videoMode = "snapshot";
    els.videoFeed.style.display = "block";
    els.videoPlaceholder.style.display = "none";
    els.liveBadge.textContent = "LIVE · 快照";
    els.liveBadge.classList.remove("hidden");
    if (snapshotTimer) clearInterval(snapshotTimer);
    let fails = 0;
    const tick = () => {
      if (videoMode !== "snapshot") return;
      const probe = new Image();
      probe.onload = () => {
        fails = 0;
        els.videoFeed.src = probe.src;
      };
      probe.onerror = () => {
        fails += 1;
        if (fails >= 8) {
          videoMode = "none";
          if (snapshotTimer) { clearInterval(snapshotTimer); snapshotTimer = null; }
          setPlaceholder("视频流中断", "请检查摄像头连接后点击下方按钮重新连接");
          showRetry();
          schedulePoll(3000);
        }
      };
      probe.src = "/api/snapshot?t=" + Date.now();
    };
    snapshotTimer = setInterval(tick, 250);
    tick();
  }

  els.btnRetryCam.addEventListener("click", async () => {
    showBanner("正在尝试重新连接摄像头…", false, 5000);
    if (snapshotTimer) { clearInterval(snapshotTimer); snapshotTimer = null; }
    videoMode = "none";
    mjpegRetries = 0;
    try { await fetch("/api/camera/restart", { method: "POST" }); } catch (e) { /* ignore */ }
    schedulePoll(800);
  });

  /* ---------------- 通用 UI ---------------- */
  function showBanner(text, ok, timeoutMs) {
    els.banner.textContent = text;
    els.banner.classList.toggle("ok", !!ok);
    els.banner.classList.remove("hidden");
    if (bannerTimer) clearTimeout(bannerTimer);
    if (timeoutMs) {
      bannerTimer = setTimeout(() => els.banner.classList.add("hidden"), timeoutMs);
    }
  }

  function toast(msg, level, t) {
    const box = document.createElement("div");
    box.className = "toast " + (level || "info");
    const time = document.createElement("span");
    time.className = "t-time";
    time.textContent = fmtClock(t || 0);
    box.appendChild(time);
    box.appendChild(document.createTextNode(msg));
    els.toasts.appendChild(box);
    while (els.toasts.children.length > 4) els.toasts.removeChild(els.toasts.firstChild);
    setTimeout(() => { if (box.parentNode) box.parentNode.removeChild(box); }, 6500);
  }

  async function pollAchievementBadges() {
    if (badgePollBusy) return;
    badgePollBusy = true;
    try {
      const r = await fetch("/api/achievements");
      if (!r.ok) return;
      const data = await r.json();
      const earned = (data.badges || []).filter((b) => b.earned);
      const ids = new Set(earned.map((b) => b.id));
      for (const badge of earned) {
        if (lastEarnedBadgeIds.has(badge.id)) continue;
        if (lastEarnedBadgeIds.size) toast("🏅 成就解锁：「" + badge.name + "」 · " + badge.desc, "ok");
      }
      lastEarnedBadgeIds = ids;
    } catch (_) { /* 徽章接口不可用时不影响仪表盘 */ }
    finally { badgePollBusy = false; }
  }
  pollAchievementBadges();
  setInterval(pollAchievementBadges, 30000);

  /* ---------------- 声音提醒（WebAudio，无外部资源） ---------------- */
  let audioCtx = null;
  const BEEP_ETYPES = ["extra_face", "low_light", "head_down", "tilt",
                       "sedentary", "too_close", "goal_reached",
                       "pomodoro_break", "pomodoro_focus",
                       "confused", "bored", "distraction_risk"];
  const SPEAK_LEVELS = { warn: 1, alert: 1 };

  function speak(msg) {
    if (!soundOn || !msg || !("speechSynthesis" in window)) return;
    const now = Date.now();
    if (now - lastSpeak < 8000) return;   // 语音节流，避免连续轰炸
    // 播报中/有待播内容时直接跳过本条：cancel+重启会把上一句拦腰截断，
    // 是"播报卡顿、切字"的根源；宁可不播也不打断
    if (window.speechSynthesis.speaking || window.speechSynthesis.pending) return;
    lastSpeak = now;
    try {
      const u = new SpeechSynthesisUtterance(msg);
      u.lang = "zh-CN";
      u.rate = 1.05;
      u.pitch = 1.0;
      window.speechSynthesis.speak(u);
    } catch (e) { /* 忽略语音错误 */ }
  }

  let lastBeep = 0;
  function beep(kind) {
    if (!soundOn) return;
    const wall = Date.now();
    if (wall - lastBeep < 6000) return;   // 蜂鸣节流：事件密集时不再"滴滴"连响
    lastBeep = wall;
    try {
      audioCtx = audioCtx || new (window.AudioContext || window.webkitAudioContext)();
      const now = audioCtx.currentTime;
      const freq = kind === "alert" ? 880 : (kind === "ok" ? 660 : 520);
      const play = (start, f) => {
        const o = audioCtx.createOscillator();
        const g = audioCtx.createGain();
        o.type = "sine";
        o.frequency.value = f;
        g.gain.setValueAtTime(0.001, start);
        g.gain.exponentialRampToValueAtTime(0.10, start + 0.02);
        g.gain.exponentialRampToValueAtTime(0.001, start + 0.26);
        o.connect(g);
        g.connect(audioCtx.destination);
        o.start(start);
        o.stop(start + 0.30);
      };
      play(now, freq);
      if (kind === "alert") play(now + 0.34, freq);
    } catch (e) { /* 忽略音频错误 */ }
  }

  function fmtClock(sec) {
    sec = Math.max(0, Math.round(sec));
    const m = Math.floor(sec / 60), s = sec % 60;
    return String(m).padStart(2, "0") + ":" + String(s).padStart(2, "0");
  }

  function clamp(v, lo, hi) { return Math.min(hi, Math.max(lo, v)); }

  /* ---------------- WebSocket ---------------- */
  let reconnectTimer = null;
  function connect() {
    // 重入保护：已有连接在建立/可用中则跳过，并取消挂起的重连定时器，
    // 防止异常路径下并发 connect() 造成多条并存连接（事件重复、曲线双倍 push）
    if (ws && ws.readyState <= 1) return;
    if (reconnectTimer) { clearTimeout(reconnectTimer); reconnectTimer = null; }
    const proto = location.protocol === "https:" ? "wss" : "ws";
    ws = new WebSocket(proto + "://" + location.host + "/ws");
    const sock = ws;   // 捕获本次连接：陈旧 socket 的迟到 error 不应误关新建连接

    ws.onopen = () => {
      wsRetry = 0;
      els.connDot.className = "dot on";
      els.connText.textContent = "已连接";
    };

    ws.onmessage = (ev) => {
      let msg;
      try { msg = JSON.parse(ev.data); } catch (e) { return; }
      if (msg.type === "hello") handleHello(msg);
      else if (msg.type === "metrics") handleMetrics(msg);
      else if (msg.type === "event") handleEvent(msg);
    };

    ws.onclose = () => {
      els.connDot.className = "dot off";
      els.connText.textContent = "已断开，重连中…";
      wsRetry = Math.min(wsRetry + 1, 6);
      reconnectTimer = setTimeout(connect, 1000 * wsRetry);
    };

    ws.onerror = () => { try { sock.close(); } catch (e) { /* 已关闭 */ } };
  }

  function handleHello(msg) {
    els.modeBadge.textContent = msg.demo ? "演示模式" : "摄像头模式";
    if (msg.error && msg.face_mesh_ready === false && !msg.demo) {
      showBanner("提示：" + msg.error, false, 10000);
    }
    refreshCameraStatus();
  }

  /* ---------------- 指标更新 ---------------- */
  function handleMetrics(m) {
    const prevActive = sessionActive;
    sessionActive = !!m.session_active;
    if (sessionActive && m.session_id && m.session_id !== chartSessionId) {
      resetCharts();
      chartSessionId = m.session_id;
      hydrateLiveCharts(m.session_id);
    }
    // 会话可能由其他端（手机/另一标签页）发起或结束：按钮状态必须跟随 WS 广播同步，
    // 否则本页按钮会卡死在错误的可用态
    if (sessionActive !== prevActive) {
      els.btnStart.disabled = sessionActive;
      els.btnStartPlan.disabled = sessionActive;
      els.btnStop.disabled = !sessionActive;
    }
    if (m.video_available && videoMode === "none") schedulePoll(300);
    els.sessionTimer.textContent = fmtClock(m.t || 0);
    els.fpsText.textContent = (m.fps || 0).toFixed(1) + " FPS";
    els.recordsText.textContent = (m.records || 0) + " 条采样";
    els.presentText.textContent = m.present ? "已检测到人脸" : (m.demo ? "模拟行为流" : "未检测到人脸");

    // 状态
    els.statePill.textContent = m.state_label || "--";
    els.statePill.className = "state-pill " + (m.state || "normal");
    document.body.dataset.state = m.state || "normal";
    gauge.set(m.score || 0, m.state || "normal");
    gauge.draw();

    // 番茄钟
    const pom = m.pomodoro || {};
    if (pom.active || (sessionActive && (pom.cycle || 0) > 0)) {
      els.pomoChip.classList.remove("hidden");
      els.pomoPhase.textContent = pom.active
        ? (pom.phase === "break" ? "休息" : "专注")
        : "完成";
      els.pomoTime.textContent = pom.active ? fmtClock(pom.remaining || 0) : (pom.cycle || 0) + " 个";
      els.pomoChip.title = "番茄钟：专注 " + (pom.focus_min || 25) + " 分钟 / 休息 " + (pom.break_min || 5) + " 分钟，已完成 " + (pom.cycle || 0) + " 个周期";
    } else {
      els.pomoChip.classList.add("hidden");
    }

    // 学习目标进度环
    const goal = m.goal;
    if (goal) {
      els.goalChip.classList.remove("hidden");
      const prog = clamp(goal.progress || 0, 0, 1);
      els.goalRingFg.style.strokeDashoffset = String(94.25 * (1 - prog));
      els.goalRingFg.style.stroke = goal.reached ? "#22c55e" : "#5eead4";
      els.goalPct.textContent = goal.reached ? "达成" : Math.round(prog * 100) + "%";
      els.goalChip.title = "学习目标：已完成 " + Math.round(goal.study_time / 60) +
        " / " + Math.round(goal.target_s / 60) + " 分钟";
    } else {
      els.goalChip.classList.add("hidden");
    }

    // 连续专注
    els.streakVal.textContent = fmtClock(m.focus_streak || 0);
    els.streakHint.textContent = m.state === "focused" ? "专注计时中…" : "保持专注将开始计时";

    // 视线
    const g = m.gaze || {};
    els.gazeZone.textContent = g.zone_label || "--";
    if (typeof g.combined_h === "number") {
      els.gazeAngles.textContent = "水平 " + fmtSigned(g.combined_h) + "° · 垂直 " + fmtSigned(g.combined_v) + "°";
      const x = 50 + clamp((g.combined_h || 0) / 45, -1, 1) * 42;
      const y = 50 - clamp((g.combined_v || 0) / 40, -1, 1) * 42;
      els.gazeDot.style.left = x + "%";
      els.gazeDot.style.top = y + "%";
    }

    // 头部
    const hd = m.head || {};
    if (typeof hd.yaw === "number") {
      els.headYaw.textContent = fmtSigned(hd.yaw) + "°";
      els.headAngles.textContent = "偏航 " + fmtSigned(hd.yaw) + "° · 俯仰 " + fmtSigned(hd.pitch) + "° · 侧倾 " + fmtSigned(hd.roll) + "°";
    }

    // 眼部
    const e = m.eye || {};
    if (typeof e.blink_rate === "number") {
      els.blinkRate.textContent = e.blink_rate.toFixed(1);
      els.blinkExtra.textContent = "次/分 · 累计 " + (e.blink_total || 0) + " 次";
    }
    if (typeof e.perclos === "number") {
      const pct = Math.round(e.perclos * 100);
      els.perclosVal.textContent = pct + "%";
      els.perclosBar.style.width = clamp(e.perclos / 0.4 * 100, 0, 100) + "%";
      els.perclosBar.style.background = pct >= 30
        ? "linear-gradient(90deg,#dc2626,#f87171)"
        : (pct >= 15 ? "linear-gradient(90deg,#d97706,#fbbf24)" : "");
    }
    els.eyeState.textContent = e.closed ? "眼睛：闭眼" : "眼睛：睁开";

    // 维度
    const c = m.components || {};
    if (typeof c.alertness === "number") {
      els.alertnessVal.textContent = Math.round(c.alertness * 100);
      els.alertnessBar.style.width = Math.round(c.alertness * 100) + "%";
      els.alertnessBar.className = c.alertness < 0.5 ? "red" : "green";
    }
    radar.set(c);
    radar.draw();

    // 行为
    const b = m.behavior || {};
    if (typeof b.closeness === "number") {
      els.closenessVal.textContent = b.closeness.toFixed(2) + "x";
      els.closenessHint.textContent = b.closeness > 1.35 ? "距离过近" : (b.closeness < 0.6 ? "距离偏远" : "距离正常");
    }
    if (typeof b.fidget === "number") {
      els.fidgetVal.textContent = b.fidget.toFixed(2);
      els.fidgetBar.style.width = Math.round(b.fidget * 100) + "%";
      els.fidgetHint.textContent = b.fidget > 0.55 ? "波动较大" : (b.fidget > 0.3 ? "轻微波动" : "坐姿稳定");
    }
    if (typeof b.mar === "number") {
      els.marVal.textContent = b.mar.toFixed(2);
      els.yawnExtra.textContent = "MAR " + b.mar.toFixed(2) + " · " + (b.yawning ? "正在打哈欠" : "状态正常");
    }

    // 环境（亮度 / 他人干扰）
    const env = m.env || {};
    if (typeof env.brightness === "number" && env.brightness >= 0) {
      const bv = Math.round(env.brightness);
      els.brightVal.textContent = bv;
      els.brightVal.className = "kpi-main" + (bv < 55 ? " alert" : (bv < 80 ? " warn" : " good"));
      els.brightBar.style.width = clamp(bv / 255 * 100, 0, 100) + "%";
      els.brightBar.className = bv < 55 ? "red" : (bv < 80 ? "amber" : "green");
      els.brightHint.textContent = bv < 55 ? "光线偏暗，建议补光" : (bv < 80 ? "光线略暗" : "光线正常");
    }
    if (typeof env.extra_faces === "number") {
      if (env.extra_faces > 0) {
        els.extraVal.textContent = "干扰中";
        els.extraVal.className = "kpi-main alert";
        els.extraHint.textContent = "检测到画面中有其他人";
      } else {
        els.extraVal.textContent = extraTotal > 0 ? String(extraTotal) : "0";
        els.extraVal.className = "kpi-main";
        els.extraHint.textContent = "累计干扰事件 " + extraTotal + " 次";
      }
    }

    // 表情识别（blendshapes）
    const ex = m.expression || {};
    if (typeof ex.confusion === "number") {
      els.exprVal.textContent = ex.label_cn || EXPR_CN[ex.label] || "--";
      els.exprVal.className = "kpi-main small" +
        (ex.label === "confused" || ex.label === "bored" ? " warn" : "");
      els.exprHint.textContent = "困惑 " + Math.round(ex.confusion * 100) + "% · 微笑 " +
        Math.round((ex.smile || 0) * 100) + "% · 无聊 " + Math.round((ex.boredom || 0) * 100) + "%";
    }

    // 分心预测（未来 15 秒风险）
    const fc = m.forecast;
    if (fc && typeof fc.risk === "number") {
      const rp = Math.round(fc.risk * 100);
      els.riskVal.textContent = rp + "%";
      els.riskVal.className = "kpi-main" + (fc.level === "high" ? " alert" : (fc.level === "medium" ? " warn" : " good"));
      els.riskBar.style.width = clamp(fc.risk * 100, 0, 100) + "%";
      els.riskBar.className = fc.level === "high" ? "red" : (fc.level === "medium" ? "amber" : "green");
      els.riskHint.textContent = (fc.model === "trained"
        ? "模型 " + (fc.samples || 0) + " 样本" : "启发式预热") +
        " · 提前 " + (fc.lead_s || 15) + "s 预警";
      if (sessionActive) {
        els.forecastBox.classList.remove("hidden");
        els.forecastBar.style.width = clamp(fc.risk * 100, 0, 100) + "%";
        els.forecastBar.className = fc.level === "high" ? "red" : (fc.level === "medium" ? "amber" : "green");
        els.forecastText.textContent = "未来 " + (fc.lead_s || 15) + "s 分心风险 " + rp + "%";
      }
    }
    if (!sessionActive) els.forecastBox.classList.add("hidden");

    // 键鼠活跃度（行为融合）
    const inp = m.input || {};
    if (typeof inp.rate === "number") {
      els.inputVal.textContent = Math.round(inp.rate);
      els.inputHint.textContent = inp.rate < 8 ? "操作偏少 · 仅统计频次"
        : (inp.rate >= 100 ? "高频操作 · 投入度佳" : "次/分 · 仅统计频次");
    }
    if (m.forced) {
      const FORCED_CN = { distracted: "分心", fatigued: "疲劳",
                          extra_face: "他人干扰", away: "离开" };
      els.presentText.textContent = "演示触发中：" + (FORCED_CN[m.forced] || m.forced);
    }

    // 隐私打码状态
    if (typeof m.privacy === "boolean") {
      els.btnPrivacy.textContent = m.privacy ? "打码 开" : "打码 关";
      els.btnPrivacy.classList.toggle("primary", m.privacy);
    }

    // 校准
    const calib = m.calibration || {
      active: lastCalibActive, remaining: 0, calibrated: false,
    };
    if (calib.failed && (lastCalibActive || els.btnCalibrate.disabled)) {
      lastCalibActive = false;
      els.btnCalibrate.disabled = false;
      els.calibOverlay.classList.add("hidden");
      showBanner("校准失败：" + (calib.fail_reason || "未采集到足够样本，请正对摄像头保持 3 秒后重试"), false, 6000);
    } else if (calib.active) {
      lastCalibActive = true;
      els.calibOverlay.classList.remove("hidden");
      const samples = typeof calib.samples === "number" ? calib.samples : null;
      els.calibCount.textContent = samples !== null && samples > 0
        ? samples
        : Math.max(1, Math.ceil(calib.remaining || 0));
    } else if (lastCalibActive) {
      lastCalibActive = false;
      els.btnCalibrate.disabled = false;
      els.calibOverlay.classList.add("hidden");
      showBanner("校准完成，已更新个人基线", true, 4000);
    }

    // 桌面活动（学习/娱乐应用识别）
    const desk = m.desktop;
    if (els.deskText) {
      if (desk && desk.category && desk.category !== "unknown") {
        const catTxt = { study: "学习应用", fun: "娱乐应用", neutral: "其他应用",
                         idle: "挂机中", unknown: "未知" }[desk.category] || desk.category;
        els.deskText.textContent = "桌面：" + (desk.app || "?") + " · " + catTxt;
        els.deskText.style.color = desk.category === "fun" ? "#fcd34d"
          : (desk.category === "study" ? "#86efac" : "");
      } else {
        els.deskText.textContent = "桌面：--";
        els.deskText.style.color = "";
      }
    }

    // 图表（push 返回是否有新数据：无新点不重绘，省掉 10Hz 空转）
    const t = m.t || 0;
    // Charts belong to the backend session, not to this disposable page.
    // A newly observed session is handled above; revisiting /model never clears it.
    let chartDirty = false;
    if (t >= lastT - 1) {
      if (attChart.push(t, m.score || 0, m.state || "normal")) chartDirty = true;
      if (timeline.push(t, m.state || "normal")) chartDirty = true;
    }
    lastT = t;
    if (chartDirty) {
      attChart.draw();
      timeline.draw();
    }
  }

  function fmtSigned(v) {
    const n = Number(v) || 0;
    return (n >= 0 ? "+" : "") + n.toFixed(1);
  }

  /* ---------------- 事件 ---------------- */
  function handleEvent(ev) {
    const emptyLi = els.eventLog.querySelector("li.empty");
    if (emptyLi) emptyLi.remove();
    const li = document.createElement("li");
    li.className = ev.level || "info";
    const time = document.createElement("time");
    time.textContent = fmtClock(ev.t);
    const span = document.createElement("span");
    span.textContent = ev.msg || ev.etype;
    li.appendChild(time);
    li.appendChild(span);
    els.eventLog.prepend(li);
    while (els.eventLog.children.length > 120) {
      els.eventLog.removeChild(els.eventLog.lastChild);
    }
    eventTotal += 1;
    els.eventCount.textContent = eventTotal + " 条";

    if (ev.etype === "extra_face") extraTotal += 1;

    toast(ev.msg || ev.etype, ev.level, ev.t);
    if (ev.level === "alert") beep("alert");
    else if (ev.level === "ok" || BEEP_ETYPES.indexOf(ev.etype) >= 0) beep("warn");
    if (SPEAK_LEVELS[ev.level]) speak(ev.msg || "");   // 语音只播警告/严重事件，info 不出声
  }

  /* ---------------- 跨会话统计 ---------------- */
  async function loadAnalytics() {
    try {
      const res = await fetch("/api/analytics/overview");
      const data = await res.json();
      const today = data.today || {};
      const fm = today.focus_minutes || 0;
      els.todayFocus.textContent = fm >= 60 ? (fm / 60).toFixed(1) + " h" : Math.round(fm) + " 分";
      els.todaySessions.textContent = (today.sessions || 0) + " 个会话 · 点击查看画像";
      weekly.set(data.daily || []);
      weekly.draw();
    } catch (e) { /* 忽略 */ }
  }

  const todayCard = els.todayFocus.closest(".kpi");
  if (todayCard) {
    todayCard.style.cursor = "pointer";
    todayCard.addEventListener("click", () => window.open("/analytics", "_blank"));
  }

  /* ---------------- 会话控制 ---------------- */
  function resetCharts() {
    attChart.clear();
    timeline.clear();
    lastT = 0;
    eventTotal = 0;
    extraTotal = 0;
    els.eventCount.textContent = "0 条";
    els.eventLog.innerHTML = '<li class="empty">会话进行中，事件将实时显示</li>';
    els.reportBanner.classList.add("hidden");
  }

  async function hydrateLiveCharts(expectedSessionId) {
    if (chartHydrating) return;
    chartHydrating = true;
    try {
      const res = await fetch("/api/session/live-series?window_s=600", { cache: "no-store" });
      if (!res.ok) return;
      const data = await res.json();
      if (expectedSessionId && data.session_id !== expectedSessionId) return;
      const points = Array.isArray(data.points) ? data.points : [];
      attChart.data = points.map((p) => ({ t: Number(p.t), score: Number(p.score), state: p.state || "normal" }));
      timeline.data = points.reduce((out, p) => {
        const t = Number(p.t), state = p.state || "normal", last = out[out.length - 1];
        if (!last || last.state !== state) out.push({ t, state });
        return out;
      }, []);
      lastT = Number(data.elapsed) || (points.length ? points[points.length - 1].t : 0);
      chartSessionId = data.session_id || expectedSessionId || chartSessionId;
      attChart.draw();
      timeline.draw();
    } catch (e) { /* WS will continue appending; retain any existing chart points. */ }
    finally { chartHydrating = false; }
  }

  async function startSession(withPlan) {
    if (startInFlight) return;   // 请求在途时忽略连点/S 键连按，避免重复 POST
    startInFlight = true;
    els.btnStart.disabled = true;
    els.btnStartPlan.disabled = true;
    try {
      const opts = { method: "POST" };
      if (withPlan) {
        const payload = {};
        const gm = parseFloat(els.goalMinutes.value);
        const gs = parseFloat(els.goalScore.value);
        if (gm > 0) payload.goal_minutes = gm;
        if (gs > 0) payload.goal_score = gs;
        opts.headers = { "Content-Type": "application/json" };
        opts.body = JSON.stringify(payload);
      }
      const res = await fetch("/api/session/start", opts);
      const data = await res.json();
      if (!data.ok) {
        showBanner(data.error || "启动失败", false, 4000);
        els.btnStart.disabled = sessionActive;   // 会话可能已被其他端发起
        els.btnStartPlan.disabled = sessionActive;
        return;
      }
      if (withPlan && els.pomoEnable.checked) {
        const focus = parseFloat(els.pomoFocus.value) || 25;
        const brk = parseFloat(els.pomoBreak.value) || 5;
        try {
          const pomRes = await fetch("/api/pomodoro/start", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ focus_min: focus, break_min: brk }),
          });
          const pomData = await pomRes.json().catch(() => ({}));
          if (pomData.ok === false) {
            showBanner(pomData.error || "番茄钟启动失败", false, 4000);
          } else {
            els.planHint.textContent = "番茄钟已启动：" + focus + " 分钟专注 / " + brk + " 分钟休息";
          }
        } catch (e) { /* 番茄钟失败不影响会话 */ }
      }
      resetCharts();
      chartSessionId = data.id || null;
      els.btnStart.disabled = true;
      els.btnStartPlan.disabled = true;
      els.btnStop.disabled = false;
      showBanner("会话已开始 · " + data.id, true, 4000);
    } catch (e) {
      showBanner("启动失败：" + e.message, false, 5000);
      els.btnStart.disabled = false;
      els.btnStartPlan.disabled = false;
    } finally {
      startInFlight = false;
    }
  }

  els.btnStart.addEventListener("click", () => startSession(false));
  els.btnStartPlan.addEventListener("click", () => startSession(true));

  /* ---------------- AI 学习评价（会话结束自动生成） ---------------- */
  let evalPollTimer = null;
  let coachAgentCache = null;   // /api/coach/status 的 agent 标志（null=未查询）

  async function coachAgentEnabled() {
    if (coachAgentCache !== null) return coachAgentCache;
    try {
      const r = await fetch("/api/coach/status");
      const s = await r.json();
      coachAgentCache = !!s.agent;
    } catch (e) { coachAgentCache = false; }
    return coachAgentCache;
  }

  function evalLevelClass(score) {
    if (score >= 75) return "";
    if (score >= 55) return "mid";
    return "low";
  }

  // LLM 相关请求可能长时间挂起：带超时的 fetch，超时后恢复 UI 并提示
  async function fetchTimeout(url, opts, ms) {
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), ms || 45000);
    try {
      return await fetch(url, Object.assign({}, opts, { signal: ctrl.signal }));
    } finally {
      clearTimeout(timer);
    }
  }

  function renderEvalList(el, items) {
    el.innerHTML = "";
    (items || []).forEach((t) => {
      const li = document.createElement("li");
      li.textContent = t;
      el.appendChild(li);
    });
    if (!(items || []).length) {
      const li = document.createElement("li");
      li.textContent = "—";
      li.style.color = "var(--dim)";
      el.appendChild(li);
    }
  }

  function renderEvaluation(ev) {
    if (!ev) {
      els.evalEmpty.classList.remove("hidden");
      els.evalBody.classList.add("hidden");
      els.evalEngine.textContent = "等待会话结束";
      els.evalEngine.className = "eval-chip";
      return;
    }
    els.evalEmpty.classList.add("hidden");
    els.evalBody.classList.remove("hidden");

    const isLlm = ev.engine === "llm";
    els.evalEngine.textContent = isLlm ? "智能体评价" : "规则评价";
    els.evalEngine.className = "eval-chip" + (isLlm ? " llm" : "");
    els.evalEngine.title = isLlm
      ? "由国产大模型智能体按需取数后生成（维度分数仍以可复现的规则口径为准）"
      : "离线规则引擎生成（无网络依赖）";

    const total = Number(ev.total_score || 0);
    els.evalTotal.textContent = total.toFixed(1);
    els.evalRing.style.setProperty("--p", String(Math.max(0, Math.min(100, total))));
    els.evalGrade.textContent = ev.grade_label || "--";
    els.evalGrade.className = "eval-grade" + (ev.grade === "fair" ? " fair" : (ev.grade === "weak" ? " weak" : ""));
    els.evalHeadline.textContent = ev.headline || "--";
    els.evalSummary.textContent = ev.summary || "";
    els.evalSummary.style.display = ev.summary ? "" : "none";

    const st = ev.stats || {};
    els.evalMeta.textContent =
      "会话 " + (ev.session_id || "--") + " · 时长 " + fmtClock(st.duration || 0) +
      " · 均分 " + (st.avg_score || 0).toFixed(1) +
      " · 专注占比 " + Math.round((st.focus_ratio || 0) * 100) + "%" +
      (st.risk_events ? " · 分心预警 " + st.risk_events + " 次" : "");

    els.evalDims.innerHTML = "";
    (ev.dimensions || []).forEach((d) => {
      const row = document.createElement("div");
      row.className = "eval-dim";
      const sc = Number(d.score || 0);
      // 全部 textContent 构建：评价文本可能来自大模型输出，不能拼 innerHTML
      const name = document.createElement("span");
      name.className = "eval-dim-name";
      name.textContent = d.label || d.key || "";
      const barWrap = document.createElement("span");
      barWrap.className = "eval-dim-bar";
      const bar = document.createElement("i");
      bar.className = evalLevelClass(sc);
      barWrap.appendChild(bar);
      const val = document.createElement("span");
      val.className = "eval-dim-val";
      val.textContent = sc.toFixed(1);
      const det = document.createElement("span");
      det.className = "eval-dim-detail";
      det.textContent = d.detail || "";
      row.appendChild(name);
      row.appendChild(barWrap);
      row.appendChild(val);
      row.appendChild(det);
      els.evalDims.appendChild(row);
      setTimeout(() => { bar.style.width = Math.max(0, Math.min(100, sc)) + "%"; }, 40);
    });

    renderEvalList(els.evalHighlights, ev.highlights);
    renderEvalList(els.evalIssues, ev.issues);
    renderEvalList(els.evalActions, ev.actions);
  }

  async function loadEvaluation() {
    try {
      const res = await fetch("/api/evaluation/current");
      const data = await res.json();
      const ev = data.evaluation || null;
      renderEvaluation(ev);
      // 规则评价先出、智能体评价后台补齐：轮询等待升级。
      // 离线部署（未配 HM_LLM_*）下智能体永远不会产出，跳过轮询避免 20 次空转
      if (ev && ev.engine !== "llm" && !evalPollTimer && (await coachAgentEnabled())) {
        let tries = 0;
        evalPollTimer = setInterval(async () => {
          tries += 1;
          try {
            const r2 = await fetch("/api/evaluation/current");
            const d2 = await r2.json();
            const e2 = d2.evaluation || null;
            if (e2 && e2.engine === "llm") {
              renderEvaluation(e2);
              clearInterval(evalPollTimer);
              evalPollTimer = null;
              showBanner("AI 智能体评价已生成", true, 4000);
            }
          } catch (e) { /* 忽略 */ }
          if (tries > 20) { clearInterval(evalPollTimer); evalPollTimer = null; }
        }, 3000);
      }
    } catch (e) { /* 忽略 */ }
  }

  if (els.btnEvalRegen) {
    els.btnEvalRegen.addEventListener("click", async () => {
      els.btnEvalRegen.disabled = true;
      els.evalEngine.textContent = "AI 正在生成…";
      els.evalEngine.className = "eval-chip busy";
      try {
        const res = await fetchTimeout("/api/evaluation/generate", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({}),
        }, 60000);
        const data = await res.json();
        if (data.evaluation) {
          renderEvaluation(data.evaluation);
          showBanner("评价已重新生成", true, 3000);
        } else {
          showBanner(data.error || "生成失败", false, 4000);
          loadEvaluation();
        }
      } catch (e) {
        showBanner("生成失败：" + e.message, false, 4000);
      }
      els.btnEvalRegen.disabled = false;
    });
  }

  if (els.btnEvalAsk) {
    els.btnEvalAsk.addEventListener("click", async () => {
      const q = (els.evalAskInput.value || "").trim();
      if (!q) return;
      els.btnEvalAsk.disabled = true;
      els.evalAskOut.classList.remove("hidden");
      els.evalAskOut.textContent = "AI 思考中…";
      try {
        const res = await fetchTimeout("/api/evaluation/ask", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ question: q }),
        }, 60000);
        const data = await res.json();
        if (!data.ok) { els.evalAskOut.textContent = data.error || "回答失败"; return; }
        const tools = (data.tools || []).map((t) => t.name).join("、");
        els.evalAskOut.textContent = (data.answer || "") +
          (tools ? "\n\n— 调用工具：" + tools : "");
        els.evalAskInput.value = "";
      } catch (e) {
        els.evalAskOut.textContent = "请求失败：" + e.message;
      }
      els.btnEvalAsk.disabled = false;
    });
    if (els.evalAskInput) {
      els.evalAskInput.addEventListener("keydown", (ev) => {
        if (ev.key === "Enter") { ev.preventDefault(); els.btnEvalAsk.click(); }
      });
    }
  }

  loadEvaluation();

  els.btnStop.addEventListener("click", async () => {
    els.btnStop.disabled = true;
    try {
      const res = await fetch("/api/session/stop", { method: "POST" });
      const data = await res.json();
      if (!data.ok) { showBanner(data.error || "结束失败", false, 4000); els.btnStop.disabled = false; return; }
      els.btnStart.disabled = false;
      els.btnStartPlan.disabled = false;
      const s = data.summary || {};
      els.reportBanner.classList.remove("hidden");
      els.reportLink.href = data.report_url;
      els.reportSummary.textContent = s.empty
        ? "数据过短，报告内容有限"
        : "平均注意力 " + (s.avg_score || 0).toFixed(1) + " 分 · 专注占比 " +
          Math.round((s.focus_ratio || 0) * 100) + "% · 时长 " + fmtClock(s.duration || 0);
      els.planHint.textContent = "可选：设定目标与番茄钟";
      loadAnalytics();
      // 会话结束 → AI 自动生成评价（规则先出，智能体随后补齐）
      loadEvaluation();
    } catch (e) {
      showBanner("结束失败：" + e.message, false, 5000);
      els.btnStop.disabled = false;
    }
  });

  els.btnCalibrate.addEventListener("click", async () => {
    els.btnCalibrate.disabled = true;   // 校准进行中禁止重复触发（会重置 3 秒采集窗）
    try {
      const res = await fetch("/api/calibration/start", { method: "POST" });
      const data = await res.json();
      if (data.ok) showBanner("开始校准，请保持正视屏幕", true, 5000);
      else {
        showBanner("校准不可用（视频流未就绪）", false, 4000);
        els.btnCalibrate.disabled = false;
      }
    } catch (e) {
      showBanner("校准失败：" + e.message, false, 5000);
      els.btnCalibrate.disabled = false;
    }
  });

  /* ---------------- 声音 / 语音播报开关 ---------------- */
  function refreshSoundBtn() {
    els.btnSound.textContent = soundOn ? "播报 开" : "播报 关";
    els.btnSound.classList.toggle("primary", soundOn);
  }
  els.btnSound.addEventListener("click", () => {
    soundOn = !soundOn;
    localStorage.setItem("hm_sound", soundOn ? "1" : "0");
    refreshSoundBtn();
    if (soundOn) {
      beep("ok");
      speak("语音播报已开启");
    } else if ("speechSynthesis" in window) {
      window.speechSynthesis.cancel();
    }
  });
  refreshSoundBtn();

  /* ---------------- 隐私打码 ---------------- */
  async function setPrivacy(enabled) {
    try {
      const res = await fetch("/api/privacy", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ enabled: enabled }),
      });
      const data = await res.json();
      els.btnPrivacy.textContent = data.privacy ? "打码 开" : "打码 关";
      els.btnPrivacy.classList.toggle("primary", !!data.privacy);
      showBanner(data.privacy
        ? "隐私打码已开启：" + (data.style === "skeleton" ? "骨架化" : "人脸模糊") +
          "，画面中人脸被隐藏，指标照常计算"
        : "隐私打码已关闭", true, 4000);
    } catch (e) {
      showBanner("隐私模式切换失败：" + e.message, false, 4000);
    }
  }
  els.btnPrivacy.addEventListener("click", () => {
    const on = els.btnPrivacy.textContent.indexOf("开") < 0;
    setPrivacy(on);
  });

  /* ---------------- 答辩演示快捷键（1/2/3/4/0） ---------------- */
  async function demoTrigger(kind) {
    try {
      const res = await fetch("/api/demo/trigger", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ kind: kind }),
      });
      const data = await res.json();
      if (!res.ok) { showBanner(data.detail || "触发失败", false, 3000); return; }
      showBanner("已触发：" + data.label + "（持续 " + Math.round(data.duration) + " 秒" +
        (data.demo_jump ? " · 演示剧本已跳转" : "") + "）", true, 3500);
    } catch (e) {
      showBanner("触发失败：" + e.message, false, 3000);
    }
  }
  document.querySelectorAll("[data-demo]").forEach((btn) => {
    btn.addEventListener("click", () => demoTrigger(btn.dataset.demo));
  });

  /* ---------------- 应用设置：演示面板开关（设置页控制显隐） ---------------- */
  let demoPanelOn = false;
  const demoCard = document.querySelector(".demo-card");

  function applyDemoPanel(on) {
    demoPanelOn = !!on;
    if (demoCard) demoCard.classList.toggle("hidden", !demoPanelOn);
  }

  let floatingPending = false;   // 用户点击开关的在途请求，期间不让轮询回弹按钮

  async function loadSettings() {
    try {
      const res = await fetch("/api/settings");
      const data = await res.json();
      if (data && data.settings) {
        applyDemoPanel(!!data.settings.demo_panel);
        if (!floatingPending) applyFloatingBtn(!!data.settings.floating);
      }
    } catch (e) { /* 读取失败保持默认（隐藏） */ }
  }

  /* ---------------- 悬浮窗开关（顶栏按钮，写设置后由启动器监视线程秒级生效） ---------------- */
  let floatingOn = false;

  function applyFloatingBtn(on) {
    floatingOn = !!on;
    els.btnFloating.textContent = floatingOn ? "悬浮窗 开" : "悬浮窗 关";
    els.btnFloating.classList.toggle("primary", floatingOn);
  }

  els.btnFloating.addEventListener("click", async () => {
    const target = !floatingOn;
    els.btnFloating.disabled = true;
    floatingPending = true;
    try {
      const res = await fetch("/api/settings", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ floating: target }),
      });
      if (!res.ok) throw new Error('HTTP ' + res.status);
      const data = await res.json();
      if (data && data.settings) applyFloatingBtn(!!data.settings.floating);
      showBanner(target
        ? "悬浮窗开启中：桌面应用模式下会在几秒内弹出置顶悬浮球（仅浏览器访问时不适用）"
        : "已关闭悬浮窗", target, 5000);
    } catch (e) {
      showBanner("悬浮窗开关失败：" + e.message, false, 4000);
    }
    els.btnFloating.disabled = false;
    floatingPending = false;
  });
  // 设置页可能在另一标签页修改开关，或悬浮窗自身（右键退出/最小化/意外关闭）
  // 把 floating:false 落盘：定时对账让顶栏按钮秒级同步，不再出现「窗口已关、
  // 按钮还显示开」。文件为唯一真值，所有页面与启动器共享。
  setInterval(loadSettings, 2000);
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) loadSettings();
  });

  /* ---------------- 快捷键帮助浮层（? / F1 打开，Esc 关闭） ---------------- */
  const helpModal = $("helpModal");
  const btnHelp = $("btnHelp");
  const btnHelpClose = $("btnHelpClose");

  function toggleHelp(force) {
    if (!helpModal) return;
    const show = force !== undefined ? !!force : helpModal.classList.contains("hidden");
    helpModal.classList.toggle("hidden", !show);
  }
  if (btnHelp) btnHelp.addEventListener("click", () => toggleHelp());
  if (btnHelpClose) btnHelpClose.addEventListener("click", () => toggleHelp(false));
  if (helpModal) helpModal.addEventListener("click", (ev) => {
    if (ev.target === helpModal) toggleHelp(false);
  });

  document.addEventListener("keydown", (ev) => {
    const tag = (ev.target && ev.target.tagName) || "";
    if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return;
    if (ev.key === "Escape") { toggleHelp(false); return; }
    if (ev.key === "?" || ev.key === "F1") { ev.preventDefault(); toggleHelp(); return; }
    if (ev.key === "s" || ev.key === "S") {
      if (!helpModal || helpModal.classList.contains("hidden")) {
        if (!els.btnStart.disabled) els.btnStart.click();
        else if (!els.btnStop.disabled) els.btnStop.click();
      }
      return;
    }
    const map = { "1": "distracted", "2": "fatigued", "3": "extra_face",
                  "4": "away", "0": "focused" };
    if (map[ev.key] && demoPanelOn) demoTrigger(map[ev.key]);
  });

  /* ---------------- 启动 ---------------- */
  window.addEventListener("resize", () => {
    gauge.draw();
    radar.draw();
    attChart.draw();
    timeline.draw();
    weekly.draw();
  });

  connect();
  refreshCameraStatus();
  loadAnalytics();
  loadSettings();
  setInterval(loadAnalytics, 60000);
})();
