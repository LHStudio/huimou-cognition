/* 慧眸认知 - 轻量 Canvas 图表库（零依赖） */
(function (global) {
  "use strict";

  const STATE_COLORS = {
    focused: "#22c55e",
    normal: "#38bdf8",
    distracted: "#f59e0b",
    fatigued: "#ef4444",
    away: "#71717a",
  };

  /* ---------------- 主题令牌 ----------------
     绘图用色一律读 CSS 变量（--cv-grid/--cv-text/...，定义在 static/css/pages.css），
     暗色为默认、html[data-theme="light"] 时自动换为浅色值。
     localStorage('hm-theme') 由顶栏脚本在 head 内先行设置，本库加载时属性已就位。 */
  const cv = {};
  function refreshTheme() {
    try {
      const cs = getComputedStyle(document.documentElement);
      const read = (name, fallback) => {
        const v = (cs.getPropertyValue(name) || "").trim();
        return v || fallback;
      };
      cv.grid = read("--cv-grid", "#202024");
      cv.text = read("--cv-text", "#71717a");
      cv.accent = read("--cv-accent", "#2dd4bf");
      cv.face = read("--cv-face", "#0c0c0e");
      cv.tip = read("--cv-tip", "rgba(9,9,11,0.75)");
      cv.tick = read("--cv-tick", "#e2e8f0");
      cv.muted = read("--cv-muted", "#334155");
    } catch (e) { /* 无 DOM 环境兜底保持默认 */ }
  }

  /* 活动图表登记：主题切换时逐个重绘（draw 内部自带 clearRect，幂等）。 */
  const live = new Set();
  function redrawAll() {
    refreshTheme();
    live.forEach((c) => {
      try { c.draw(); } catch (e) { /* 单个画布异常不影响其余 */ }
    });
  }
  refreshTheme();
  document.addEventListener("hm-theme", function () {
    // hm-theme 事件与属性变化可能竞争，统一走重绘路径即可
    redrawAll();
  });
  if (typeof MutationObserver !== "undefined") {
    new MutationObserver(function () { redrawAll(); }).observe(
      document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
  }
  // 未设过主题时跟随系统的场景：顶栏仅在点击时广播事件，此处补一个媒体查询监听
  if (global.matchMedia) {
    try { global.matchMedia("(prefers-color-scheme: light)").addEventListener("change", function () { redrawAll(); }); } catch (e) {}
  }

  function setupCanvas(canvas) {
    const dpr = window.devicePixelRatio || 1;
    const rect = canvas.getBoundingClientRect();
    const w = Math.max(80, rect.width);
    // 设计高度 = HTML height 属性（首帧在任何写入前读取并缓存）。
    // 不能用 rect.height：CSS 是 width:100% + height:auto，画布没有 width 属性时
    // 浏览器按默认宽 300 的宽高比缩放显示高度（宽卡片下被放大 2.5 倍），
    // 且把 rect.height×dpr 写回 canvas.height 后 CSS 高度随之变化，高 DPI 屏幕
    // （Windows 125%/150% 缩放）会形成 ×dpr 正反馈，画布逐帧膨胀直至失控。
    if (canvas.__hmDesignH == null) {
      canvas.__hmDesignH = Math.max(60, parseInt(canvas.getAttribute("height"), 10) || 120);
    }
    const h = canvas.__hmDesignH;
    const pw = Math.round(w * dpr), ph = Math.round(h * dpr);
    // 尺寸未变时不重赋 width/height：重赋会清空画布并重新分配后备缓冲，
    // 10Hz × 5 画布的常态重绘下这是主要卡顿源（getBoundingClientRect 读布局本身开销小）
    if (canvas.width !== pw || canvas.height !== ph) {
      canvas.width = pw;
      canvas.height = ph;
    }
    const ctx = canvas.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    return { ctx, w, h };
  }

  function fmtTime(sec) {
    sec = Math.max(0, Math.round(sec));
    const m = Math.floor(sec / 60);
    const s = sec % 60;
    return String(m).padStart(2, "0") + ":" + String(s).padStart(2, "0");
  }

  /* ---------------- 注意力曲线 ---------------- */
  class AttentionChart {
    constructor(canvas, windowSec) {
      this.canvas = canvas;
      this.windowSec = windowSec || 600;
      this.data = [];
      live.add(this);
    }
    push(t, score, state) {
      // 降采样：WS 以 10Hz 推送同值点，绘制 2.5Hz 足够还原状态切换；
      // 空闲时 t 恒为 0 也会在此被拦下，避免同坐标死点无限堆积
      const last = this.data[this.data.length - 1];
      if (last && t >= last.t && t - last.t < 0.4) return false;
      this.data.push({ t: t, score: score, state: state });
      const cutoff = t - this.windowSec;
      while (this.data.length && this.data[0].t < cutoff) this.data.shift();
      if (this.data.length > 2000) this.data.splice(0, this.data.length - 2000);
      return true;
    }
    clear() { this.data = []; }
    draw() {
      const { ctx, w, h } = setupCanvas(this.canvas);
      ctx.clearRect(0, 0, w, h);
      const L = 34, R = 10, T = 10, B = 22;
      const pw = w - L - R, ph = h - T - B;
      const tNow = this.data.length ? this.data[this.data.length - 1].t : this.windowSec;
      const t0 = Math.max(0, tNow - this.windowSec);
      const span = Math.max(30, tNow - t0);
      const X = (t) => L + pw * (t - t0) / span;
      const Y = (s) => T + ph * (1 - Math.max(0, Math.min(100, s)) / 100);

      // 网格
      ctx.strokeStyle = cv.grid;
      ctx.fillStyle = cv.text;
      ctx.font = "11px sans-serif";
      ctx.lineWidth = 1;
      [0, 25, 50, 75, 100].forEach((v) => {
        const y = Y(v);
        ctx.beginPath(); ctx.moveTo(L, y); ctx.lineTo(w - R, y); ctx.stroke();
        ctx.textAlign = "right"; ctx.textBaseline = "middle";
        ctx.fillText(String(v), L - 6, y);
      });
      // x 轴时间刻度（每分钟）
      ctx.textAlign = "center"; ctx.textBaseline = "top";
      const firstMin = Math.ceil(t0 / 60) * 60;
      for (let t = firstMin; t <= tNow; t += 60) {
        const x = X(t);
        ctx.strokeStyle = cv.grid;
        ctx.beginPath(); ctx.moveTo(x, T); ctx.lineTo(x, T + ph); ctx.stroke();
        ctx.fillStyle = cv.text;
        ctx.fillText(fmtTime(t), x, h - B + 4);
      }
      // 均值线（可见窗口内的动态平均值）：虚线画在数据层之下，
      // 数值文字记录位置、最后再画，避免被面积/曲线盖住
      let avgLabel = null;
      if (this.data.length) {
        let sum = 0;
        for (const p of this.data) sum += p.score;
        const avg = sum / this.data.length;
        const ya = Y(avg);
        avgLabel = { y: ya, text: "均值 " + avg.toFixed(1) };
        ctx.setLineDash([4, 6]);
        ctx.strokeStyle = "rgba(245,158,11,0.45)";
        ctx.beginPath(); ctx.moveTo(L, ya); ctx.lineTo(w - R, ya); ctx.stroke();
        ctx.setLineDash([]);
      }

      if (this.data.length < 2) return;

      // 状态色带（底部 5px）
      let runStart = this.data[0];
      for (let i = 1; i <= this.data.length; i++) {
        const cur = this.data[i];
        if (!cur || cur.state !== runStart.state) {
          ctx.fillStyle = STATE_COLORS[runStart.state] || "#64748b";
          ctx.globalAlpha = 0.55;
          const x0 = X(runStart.t);
          const x1 = X(cur ? cur.t : tNow);
          ctx.fillRect(x0, h - B - 4, Math.max(1, x1 - x0), 4);
          ctx.globalAlpha = 1;
          if (cur) runStart = cur;
        }
      }

      // 面积渐变
      const grad = ctx.createLinearGradient(0, T, 0, T + ph);
      grad.addColorStop(0, "rgba(34,211,238,0.28)");
      grad.addColorStop(1, "rgba(34,211,238,0.02)");
      ctx.beginPath();
      ctx.moveTo(X(this.data[0].t), Y(0));
      for (const p of this.data) ctx.lineTo(X(p.t), Y(p.score));
      ctx.lineTo(X(this.data[this.data.length - 1].t), Y(0));
      ctx.closePath();
      ctx.fillStyle = grad;
      ctx.fill();

      // 曲线
      ctx.beginPath();
      this.data.forEach((p, i) => {
        const x = X(p.t), y = Y(p.score);
        if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
      });
      ctx.strokeStyle = cv.accent;
      ctx.lineWidth = 2;
      ctx.lineJoin = "round";
      ctx.stroke();

      // 最新点
      const last = this.data[this.data.length - 1];
      ctx.beginPath();
      ctx.arc(X(last.t), Y(last.score), 4, 0, Math.PI * 2);
      ctx.fillStyle = STATE_COLORS[last.state] || cv.accent;
      ctx.fill();

      // 均值文字最后绘制（永远在面积/曲线之上），带半透明底避免与网格混叠
      if (avgLabel) {
        ctx.font = "11px sans-serif";
        const tw = ctx.measureText(avgLabel.text).width;
        const ty = Math.max(T + 12, avgLabel.y - 4);
        ctx.fillStyle = cv.tip;
        ctx.fillRect(L + 2, ty - 12, tw + 10, 15);
        ctx.fillStyle = "rgba(245,158,11,0.95)";
        ctx.textAlign = "left"; ctx.textBaseline = "bottom";
        ctx.fillText(avgLabel.text, L + 7, ty + 1);
      }
    }
  }

  /* ---------------- 仪表盘 ---------------- */
  class Gauge {
    constructor(canvas) {
      this.canvas = canvas;
      this.score = 0;
      this.state = "normal";
      live.add(this);
    }
    set(score, state) { this.score = score; this.state = state; }
    draw() {
      const { ctx, w, h } = setupCanvas(this.canvas);
      ctx.clearRect(0, 0, w, h);
      // 半径与圆心按画布自适应：保证 0/100 端弧、45° 顶部刻度与指针圆点
      // 全部落在画布内（旧版底部两端被裁掉、低分圆点不可见）
      const R = Math.max(24, Math.min(w * 0.36, (h - 20) / 1.68 - 11));
      const cy = Math.min(h - 6 - (R + 11) * 0.707, (R + 11) * 0.972 + 4);
      const cx = w / 2;
      const start = Math.PI * 0.75, end = Math.PI * 2.25;
      const frac = Math.max(0, Math.min(100, this.score)) / 100;

      ctx.lineCap = "round";
      // 底弧
      ctx.beginPath();
      ctx.arc(cx, cy, R, start, end);
      ctx.strokeStyle = cv.grid;
      ctx.lineWidth = 13;
      ctx.stroke();
      // 分区刻度（0/45/75/100 阈值）
      [0, 45, 75, 100].forEach((v) => {
        const a = start + (end - start) * (v / 100);
        const x1 = cx + Math.cos(a) * (R - 11), y1 = cy + Math.sin(a) * (R - 11);
        const x2 = cx + Math.cos(a) * (R + 11), y2 = cy + Math.sin(a) * (R + 11);
        ctx.beginPath(); ctx.moveTo(x1, y1); ctx.lineTo(x2, y2);
        ctx.strokeStyle = cv.muted; ctx.lineWidth = 2; ctx.stroke();
      });
      // 值弧
      const color = STATE_COLORS[this.state] || cv.accent;
      const grad = ctx.createLinearGradient(cx - R, cy, cx + R, cy);
      grad.addColorStop(0, "#f59e0b");
      grad.addColorStop(0.55, "#eab308");
      grad.addColorStop(1, "#22c55e");
      ctx.beginPath();
      ctx.arc(cx, cy, R, start, start + (end - start) * frac);
      ctx.strokeStyle = this.score > 0 ? grad : color;
      ctx.lineWidth = 13;
      ctx.stroke();
      // 指针圆点
      const a = start + (end - start) * frac;
      ctx.beginPath();
      ctx.arc(cx + Math.cos(a) * R, cy + Math.sin(a) * R, 6, 0, Math.PI * 2);
      ctx.fillStyle = color;
      ctx.shadowColor = color; ctx.shadowBlur = 12;
      ctx.fill();
      ctx.shadowBlur = 0;
      // 数字
      ctx.fillStyle = cv.tick;
      ctx.font = "700 34px ui-sans-serif, sans-serif";
      ctx.textAlign = "center"; ctx.textBaseline = "middle";
      ctx.fillText(this.score.toFixed(1), cx, cy - 8);
      ctx.fillStyle = cv.text;
      ctx.font = "12px sans-serif";
      ctx.fillText("注意力分数 / 100", cx, cy + 20);
    }
  }

  /* ---------------- 雷达图 ---------------- */
  class RadarChart {
    constructor(canvas) {
      this.canvas = canvas;
      this.values = { gaze: 0.7, head: 0.7, stability: 0.7, alertness: 0.7,
                      engagement: 0.7, expression: 0.7, posture: 0.7 };
      live.add(this);
    }
    set(components) {
      if (components) this.values = Object.assign(this.values, components);
    }
    draw() {
      const { ctx, w, h } = setupCanvas(this.canvas);
      ctx.clearRect(0, 0, w, h);
      const cx = w / 2, cy = h / 2 + 6;
      const R = Math.min(w, h) * 0.30;
      // 标签偏移随画布高度自适应（画布较矮时收拢，避免上下标签被裁掉）
      const labelOff = Math.min(22, h * 0.15);
      const axes = [
        ["gaze", "视线聚焦"],
        ["head", "头部朝向"],
        ["stability", "姿态稳定"],
        ["alertness", "清醒程度"],
        ["engagement", "键鼠投入"],
        ["expression", "表情状态"],
        ["posture", "身体姿态"],
      ];
      const n = axes.length;
      const angle = (i) => -Math.PI / 2 + (i * Math.PI * 2) / n;

      // 网格环
      ctx.strokeStyle = cv.grid; ctx.lineWidth = 1;
      [0.25, 0.5, 0.75, 1].forEach((ring) => {
        ctx.beginPath();
        for (let i = 0; i <= n; i++) {
          const a = angle(i % n);
          const x = cx + Math.cos(a) * R * ring;
          const y = cy + Math.sin(a) * R * ring;
          if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
        }
        ctx.closePath(); ctx.stroke();
      });
      // 轴线 + 标签
      ctx.fillStyle = cv.text;
      ctx.font = "12px sans-serif";
      ctx.textAlign = "center";
      for (let i = 0; i < n; i++) {
        const a = angle(i);
        ctx.beginPath();
        ctx.moveTo(cx, cy);
        ctx.lineTo(cx + Math.cos(a) * R, cy + Math.sin(a) * R);
        ctx.stroke();
        const lx = cx + Math.cos(a) * (R + labelOff);
        const ly = cy + Math.sin(a) * (R + labelOff);
        ctx.fillText(axes[i][1], lx, ly);
      }
      // 数据多边形
      ctx.beginPath();
      for (let i = 0; i <= n; i++) {
        const idx = i % n;
        const v = Math.max(0.02, Math.min(1, this.values[axes[idx][0]] || 0));
        const a = angle(idx);
        const x = cx + Math.cos(a) * R * v;
        const y = cy + Math.sin(a) * R * v;
        if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
      }
      ctx.closePath();
      ctx.fillStyle = "rgba(34,211,238,0.22)";
      ctx.strokeStyle = cv.accent;
      ctx.lineWidth = 2;
      ctx.fill();
      ctx.stroke();
      // 顶点
      for (let i = 0; i < n; i++) {
        const v = Math.max(0.02, Math.min(1, this.values[axes[i][0]] || 0));
        const a = angle(i);
        ctx.beginPath();
        ctx.arc(cx + Math.cos(a) * R * v, cy + Math.sin(a) * R * v, 3.5, 0, Math.PI * 2);
        ctx.fillStyle = cv.accent;
        ctx.fill();
      }
    }
  }

  /* ---------------- 状态时间轴 ---------------- */
  class TimelineChart {
    constructor(canvas, windowSec) {
      this.canvas = canvas;
      this.windowSec = windowSec || 600;
      this.data = [];
      live.add(this);
    }
    push(t, state) {
      const last = this.data[this.data.length - 1];
      if (last && last.state === state && t - last.t < 2) return false;
      if (last && t < last.t) this.clear();   // 时钟回退 = 新会话开始，丢弃旧曲线
      this.data.push({ t: t, state: state });
      const cutoff = t - this.windowSec;
      while (this.data.length > 2 && this.data[1].t < cutoff) this.data.shift();
      if (this.data.length > 3000) this.data.splice(0, this.data.length - 3000);
      return true;
    }
    clear() { this.data = []; }
    draw() {
      const { ctx, w, h } = setupCanvas(this.canvas);
      ctx.clearRect(0, 0, w, h);
      const L = 8, R = 8, T = 10, B = 24;
      const pw = w - L - R, ph = h - T - B;
      const tNow = this.data.length ? this.data[this.data.length - 1].t : this.windowSec;
      const t0 = Math.max(0, tNow - this.windowSec);
      const span = Math.max(30, tNow - t0);
      const X = (t) => L + pw * (t - t0) / span;

      ctx.fillStyle = cv.face;
      ctx.fillRect(L, T, pw, ph);
      if (this.data.length) {
        for (let i = 0; i < this.data.length; i++) {
          const cur = this.data[i];
          const next = this.data[i + 1];
          ctx.fillStyle = STATE_COLORS[cur.state] || "#64748b";
          const x0 = X(cur.t);
          const x1 = X(next ? next.t : tNow);
          ctx.fillRect(x0, T, Math.max(1, x1 - x0), ph);
        }
      }
      ctx.strokeStyle = cv.grid;
      ctx.strokeRect(L + 0.5, T + 0.5, pw - 1, ph - 1);
      // 时间刻度
      ctx.fillStyle = cv.text;
      ctx.font = "11px sans-serif";
      ctx.textAlign = "center";
      const step = span > 480 ? 120 : 60;
      const first = Math.ceil(t0 / step) * step;
      for (let t = first; t <= tNow; t += step) {
        ctx.fillText(fmtTime(t), X(t), h - B + 6);
      }
    }
  }

  /* ---------------- 近 7 天迷你柱状图 ---------------- */
  function scoreColor(v) {
    if (v == null) return "#334155";
    if (v < 25) return "#f97316";
    if (v < 45) return "#f59e0b";
    if (v < 75) return "#eab308";
    return "#22c55e";
  }

  class MiniBars {
    constructor(canvas) {
      this.canvas = canvas;
      this.data = [];
      live.add(this);
    }
    set(data) { this.data = data || []; }
    draw() {
      const { ctx, w, h } = setupCanvas(this.canvas);
      ctx.clearRect(0, 0, w, h);
      const L = 6, R = 6, T = 8, B = 18;
      const pw = w - L - R, ph = h - T - B;
      const n = Math.max(1, this.data.length);
      if (!this.data.length) {
        ctx.fillStyle = cv.text;
        ctx.font = "12px sans-serif";
        ctx.textAlign = "center"; ctx.textBaseline = "middle";
        ctx.fillText("暂无历史数据，完成会话后显示", w / 2, h / 2);
        return;
      }
      // 基线
      ctx.strokeStyle = cv.grid;
      ctx.beginPath(); ctx.moveTo(L, T + ph); ctx.lineTo(w - R, T + ph); ctx.stroke();
      const bw = Math.min(26, pw / n * 0.52);
      const today = new Date();
      const todayStr = today.getFullYear() + "-" +
        String(today.getMonth() + 1).padStart(2, "0") + "-" +
        String(today.getDate()).padStart(2, "0");
      this.data.forEach((d, i) => {
        const cx = L + pw * (i + 0.5) / n;
        const v = d.avg_score;
        if (v != null) {
          const bh = Math.max(3, ph * Math.min(100, v) / 100);
          ctx.fillStyle = scoreColor(v);
          ctx.globalAlpha = d.date === todayStr ? 1.0 : 0.82;
          ctx.beginPath();
          const x = cx - bw / 2, y = T + ph - bh;
          const r = Math.min(3, bw / 2);
          ctx.moveTo(x, y + r);
          ctx.arcTo(x, y, x + bw, y, r);
          ctx.arcTo(x + bw, y, x + bw, y + bh, r);
          ctx.lineTo(x + bw, T + ph);
          ctx.lineTo(x, T + ph);
          ctx.closePath();
          ctx.fill();
          ctx.globalAlpha = 1;
        } else {
          ctx.fillStyle = cv.muted;
          ctx.fillRect(cx - bw / 2, T + ph - 3, bw, 3);
        }
        ctx.fillStyle = cv.text;
        ctx.font = "10.5px sans-serif";
        ctx.textAlign = "center"; ctx.textBaseline = "top";
        ctx.fillText(d.label || "", cx, T + ph + 5);
      });
    }
  }

  global.HMCharts = {
    AttentionChart, Gauge, RadarChart, TimelineChart, MiniBars,
    STATE_COLORS, fmtTime, themeColors: cv, refreshTheme, redrawAll,
  };
})(window);
