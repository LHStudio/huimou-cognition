"""纯 Python SVG 图表库（零第三方依赖，报告内联渲染）。

包含：注意力曲线（状态色带）、状态环图、能力雷达、眨眼/PERCLOS 图、
每分钟评分柱状图、头部姿态散点图。
"""
import html as _html
import math

BG_GRID = "#243044"
TEXT = "#a1a1aa"
TEXT_STRONG = "#f4f4f5"
ACCENT = "#2dd4bf"

STATE_COLORS = {
    "focused": "#22c55e",
    "normal": "#38bdf8",
    "distracted": "#f59e0b",
    "fatigued": "#ef4444",
    "away": "#64748b",
}
STATE_LABELS = {
    "focused": "专注", "normal": "一般", "distracted": "分心",
    "fatigued": "疲劳", "away": "离开",
}


def esc(s):
    return _html.escape(str(s), quote=True)


def fmt_mmss(sec):
    sec = int(round(sec))
    return f"{sec // 60:02d}:{sec % 60:02d}"


def fmt_dur(sec):
    sec = int(round(sec))
    if sec < 60:
        return f"{sec} 秒"
    m, s = divmod(sec, 60)
    if m < 60:
        return f"{m} 分 {s:02d} 秒" if s else f"{m} 分钟"
    h, m = divmod(m, 60)
    return f"{h} 小时 {m:02d} 分"


def _score_color(v):
    """分数 -> 颜色（红-琥珀-绿）。"""
    v = max(0.0, min(100.0, v))
    if v < 45:
        return "#f97316" if v < 25 else "#f59e0b"
    if v < 75:
        return "#eab308"
    return "#22c55e"


def _nice_ticks(max_t, target=6):
    step = max(15.0, math.ceil(max_t / target / 15.0) * 15.0)
    ticks = [0.0]
    v = step
    while v < max_t - 1e-6:
        ticks.append(v)
        v += step
    if max_t - ticks[-1] > step * 0.4:
        ticks.append(max_t)
    return ticks


# ----------------------------------------------------------------------
# 1. 注意力曲线
# ----------------------------------------------------------------------
def attention_curve(curve, duration, chapters=None):
    """curve: [{'t','score','state'}] 时间升序；chapters: [{'t','title',...}] 可选章节标线。"""
    W, H = 880, 300
    L, R, T, B = 52, 16, 18, 34
    pw, ph = W - L - R, H - T - B
    dur = max(30.0, float(duration or (curve[-1]["t"] if curve else 30.0)))

    def px(t):
        return L + pw * min(1.0, max(0.0, t / dur))

    def py(s):
        # NaN 经 min(100.0, nan) 会被静默取成 100.0（画成满分），先判有限性；
        # None/非法值按 0 分处理，与 components_radar 的防护语义一致。
        v = 0.0 if s is None else float(s)
        if v != v or v in (float("inf"), float("-inf")):
            v = 0.0
        return T + ph * (1.0 - max(0.0, min(100.0, v)) / 100.0)

    parts = [f'<svg viewBox="0 0 {W} {H}" xmlns="http://www.w3.org/2000/svg" '
             f'font-family="ui-sans-serif,system-ui,sans-serif">']
    parts.append(
        f'<defs><linearGradient id="attGrad" x1="0" y1="0" x2="0" y2="1">'
        f'<stop offset="0%" stop-color="{ACCENT}" class="svg-a" stop-opacity="0.35"/>'
        f'<stop offset="100%" stop-color="{ACCENT}" class="svg-a" stop-opacity="0.02"/>'
        f"</linearGradient></defs>"
    )
    # 状态色带
    if curve:
        run_state, run_start = curve[0]["state"], curve[0]["t"]
        runs = []
        for p in curve[1:]:
            if p["state"] != run_state:
                runs.append((run_start, p["t"], run_state))
                run_start, run_state = p["t"], p["state"]
        runs.append((run_start, dur, run_state))
        for t0, t1, st in runs:
            color = STATE_COLORS.get(st, "#64748b")
            parts.append(
                f'<rect x="{px(t0):.1f}" y="{T}" width="{max(0.5, px(t1) - px(t0)):.1f}" '
                f'height="{ph}" fill="{color}" opacity="0.10"/>'
            )
    # 网格
    for gv in (0, 25, 50, 75, 100):
        y = py(gv)
        parts.append(f'<line x1="{L}" y1="{y:.1f}" x2="{W - R}" y2="{y:.1f}" '
                     f'stroke="{BG_GRID}" stroke-width="1" class="svg-g"/>')
        parts.append(f'<text x="{L - 8}" y="{y + 4:.1f}" fill="{TEXT}" class="svg-t" font-size="11" '
                     f'text-anchor="end">{gv}</text>')
    # 阈值线
    for th, _lbl in ((60, "60"), (80, "80")):
        y = py(th)
        parts.append(f'<line x1="{L}" y1="{y:.1f}" x2="{W - R}" y2="{y:.1f}" '
                     f'stroke="#f59e0b" stroke-width="1" stroke-dasharray="4 6" opacity="0.45"/>')
    # X 轴
    for tk in _nice_ticks(dur):
        x = px(tk)
        parts.append(f'<line x1="{x:.1f}" y1="{T}" x2="{x:.1f}" y2="{T + ph}" '
                     f'stroke="{BG_GRID}" stroke-width="1" class="svg-g" opacity="0.5"/>')
        parts.append(f'<text x="{x:.1f}" y="{H - 10}" fill="{TEXT}" class="svg-t" font-size="11" '
                     f'text-anchor="middle">{fmt_mmss(tk)}</text>')
    # 课程章节标线（可选）
    if chapters:
        for ch in chapters[:12]:
            x = px(ch.get("t", 0.0))
            label = esc(str(ch.get("title") or "")[:10])
            parts.append(
                f'<line x1="{x:.1f}" y1="{T}" x2="{x:.1f}" y2="{T + ph}" '
                f'stroke="#fbbf24" stroke-width="1.2" stroke-dasharray="3 4" opacity="0.65"/>'
                f'<text x="{x + 4:.1f}" y="{T + 12}" fill="#fbbf24" class="svg-warn" font-size="10" '
                f'opacity="0.9">{label}<title>章节：{esc(str(ch.get("title") or ""))}</title></text>')
    # 曲线
    if curve:
        pts = " ".join(f"{px(p['t']):.1f},{py(p['score']):.1f}" for p in curve)
        area = (f"M {px(curve[0]['t']):.1f},{py(0):.1f} L "
                + " L ".join(f"{px(p['t']):.1f},{py(p['score']):.1f}" for p in curve)
                + f" L {px(curve[-1]['t']):.1f},{py(0):.1f} Z")
        parts.append(f'<path d="{area}" fill="url(#attGrad)"/>')
        parts.append(f'<polyline points="{pts}" fill="none" stroke="{ACCENT}" class="svg-a" '
                     f'stroke-width="2" stroke-linejoin="round"/>')
        step = max(1, len(curve) // 140)
        for p in curve[::step]:
            parts.append(
                f'<circle cx="{px(p["t"]):.1f}" cy="{py(p["score"]):.1f}" r="6" fill="transparent">'
                f'<title>{fmt_mmss(p["t"])} · 分数 {p["score"]:.0f} · {STATE_LABELS.get(p["state"], p["state"])}</title>'
                f"</circle>"
            )
    parts.append("</svg>")
    return "".join(parts)


# ----------------------------------------------------------------------
# 2. 状态环图
# ----------------------------------------------------------------------
def state_donut(state_time):
    W, H = 880, 240
    cx, cy, r_out, r_in = 150, 120, 92, 58
    total = sum(state_time.values()) or 1.0
    parts = [f'<svg viewBox="0 0 {W} {H}" xmlns="http://www.w3.org/2000/svg" '
             f'font-family="ui-sans-serif,system-ui,sans-serif">']
    angle = -90.0
    for st in ("focused", "normal", "distracted", "fatigued", "away"):
        secs = state_time.get(st, 0.0)
        if secs <= 0:
            continue
        sweep = 360.0 * secs / total
        a0 = math.radians(angle)
        a1 = math.radians(angle + min(359.99, sweep))
        large = 1 if sweep > 180 else 0
        x0o, y0o = cx + r_out * math.cos(a0), cy + r_out * math.sin(a0)
        x1o, y1o = cx + r_out * math.cos(a1), cy + r_out * math.sin(a1)
        x1i, y1i = cx + r_in * math.cos(a1), cy + r_in * math.sin(a1)
        x0i, y0i = cx + r_in * math.cos(a0), cy + r_in * math.sin(a0)
        d = (f"M {x0o:.2f} {y0o:.2f} A {r_out} {r_out} 0 {large} 1 {x1o:.2f} {y1o:.2f} "
             f"L {x1i:.2f} {y1i:.2f} A {r_in} {r_in} 0 {large} 0 {x0i:.2f} {y0i:.2f} Z")
        color = STATE_COLORS[st]
        parts.append(f'<path d="{d}" fill="{color}" opacity="0.9"><title>{STATE_LABELS[st]} '
                     f'{fmt_dur(secs)} ({secs / total * 100:.1f}%)</title></path>')
        angle += sweep
    parts.append(f'<text x="{cx}" y="{cy - 4}" fill="{TEXT_STRONG}" class="svg-ts" font-size="22" '
                 f'font-weight="700" text-anchor="middle">{fmt_dur(total)}</text>')
    parts.append(f'<text x="{cx}" y="{cy + 20}" fill="{TEXT}" class="svg-t" font-size="12" '
                 f'text-anchor="middle">总时长</text>')
    # 图例
    ly = 42
    for st in ("focused", "normal", "distracted", "fatigued", "away"):
        secs = state_time.get(st, 0.0)
        pct = secs / total * 100
        parts.append(f'<rect x="330" y="{ly - 10}" width="14" height="14" rx="3" '
                     f'fill="{STATE_COLORS[st]}"/>')
        parts.append(f'<text x="356" y="{ly + 1}" fill="{TEXT_STRONG}" class="svg-ts" font-size="13">'
                     f'{STATE_LABELS[st]}</text>')
        parts.append(f'<text x="430" y="{ly + 1}" fill="{TEXT}" class="svg-t" font-size="13">'
                     f'{fmt_dur(secs)}</text>')
        parts.append(f'<text x="600" y="{ly + 1}" fill="{TEXT}" class="svg-t" font-size="13">'
                     f'{pct:.1f}%</text>')
        ly += 34
    parts.append("</svg>")
    return "".join(parts)


# ----------------------------------------------------------------------
# 3. 能力雷达
# ----------------------------------------------------------------------
def components_radar(component_avgs):
    W, H = 460, 310
    cx, cy, R = 230, 162, 106
    labels = [("gaze", "视线聚焦"), ("head", "头部朝向"),
              ("stability", "姿态稳定"), ("alertness", "清醒程度"),
              ("engagement", "键鼠投入"), ("expression", "表情状态"),
              ("posture", "身体姿态")]
    parts = [f'<svg viewBox="0 0 {W} {H}" xmlns="http://www.w3.org/2000/svg" '
             f'font-family="ui-sans-serif,system-ui,sans-serif">']
    n = len(labels)
    angles = [-90.0 + i * 360.0 / n for i in range(n)]

    def pt(i, frac):
        a = math.radians(angles[i])
        return cx + R * frac * math.cos(a), cy + R * frac * math.sin(a)

    for ring in (0.25, 0.5, 0.75, 1.0):
        pts = " ".join(f"{x:.1f},{y:.1f}" for x, y in (pt(i, ring) for i in range(n)))
        parts.append(f'<polygon points="{pts}" fill="none" stroke="{BG_GRID}" stroke-width="1" class="svg-g"/>')
    for i in range(n):
        x, y = pt(i, 1.0)
        parts.append(f'<line x1="{cx}" y1="{cy}" x2="{x:.1f}" y2="{y:.1f}" '
                     f'stroke="{BG_GRID}" stroke-width="1" class="svg-g"/>')
    # NaN 经 min(1.0, nan) 会被静默取成 1.0（满分），必须先判有限性，
    # 非法维度按 0（数据不足）处理，不画成满分雷达。
    vals = []
    for k, _ in labels:
        v = float(component_avgs.get(k, 0.0) or 0.0)
        if v != v or v in (float("inf"), float("-inf")):
            v = 0.0
        vals.append(max(0.02, min(1.0, v)))
    poly = " ".join(f"{x:.1f},{y:.1f}" for x, y in (pt(i, vals[i]) for i in range(n)))
    parts.append(f'<polygon points="{poly}" fill="{ACCENT}" class="svg-a" fill-opacity="0.22" '
                 f'stroke="{ACCENT}" stroke-width="2"/>')
    for i in range(n):
        x, y = pt(i, vals[i])
        parts.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3.5" fill="{ACCENT}" class="svg-a"/>')
        lx, ly = pt(i, 1.22)
        anchor = "middle"
        if lx > cx + 40:
            anchor = "start"
        elif lx < cx - 40:
            anchor = "end"
        parts.append(f'<text x="{lx:.1f}" y="{ly:.1f}" fill="{TEXT_STRONG}" class="svg-ts" font-size="12.5" '
                     f'text-anchor="{anchor}">{labels[i][1]}</text>')
        parts.append(f'<text x="{lx:.1f}" y="{ly + 16:.1f}" fill="{TEXT}" class="svg-t" font-size="11.5" '
                     f'text-anchor="{anchor}">{vals[i] * 100:.0f} 分</text>')
    parts.append("</svg>")
    return "".join(parts)


# ----------------------------------------------------------------------
# 4. 眨眼 / PERCLOS
# ----------------------------------------------------------------------
def blink_perclos_chart(per_minute):
    W, H = 880, 260
    L, R, T, B = 52, 52, 20, 40
    pw, ph = W - L - R, H - T - B
    n = max(1, len(per_minute))
    max_rate = max(30.0, max((p.get("blink_rate", 0) for p in per_minute), default=0) * 1.2)

    def px(i):
        return L + (pw * (i + 0.5) / n)

    def py_rate(v):
        return T + ph * (1.0 - max(0.0, min(max_rate, v)) / max_rate)

    def py_perclos(v):
        return T + ph * (1.0 - min(1.0, max(0.0, v / 0.35)))

    parts = [f'<svg viewBox="0 0 {W} {H}" xmlns="http://www.w3.org/2000/svg" '
             f'font-family="ui-sans-serif,system-ui,sans-serif">']
    for i in range(5):
        gv = max_rate * i / 4.0
        y = py_rate(gv)
        parts.append(f'<line x1="{L}" y1="{y:.1f}" x2="{W - R}" y2="{y:.1f}" '
                     f'stroke="{BG_GRID}" stroke-width="1" class="svg-g"/>')
        parts.append(f'<text x="{L - 8}" y="{y + 4:.1f}" fill="{TEXT}" class="svg-t" font-size="11" '
                     f'text-anchor="end">{gv:.0f}</text>')
    bw = max(2.0, pw / n * 0.55)
    for i, p in enumerate(per_minute):
        v = p.get("blink_rate", 0.0)
        y = py_rate(v)
        parts.append(f'<rect x="{px(i) - bw / 2:.1f}" y="{y:.1f}" width="{bw:.1f}" '
                     f'height="{T + ph - y:.1f}" rx="2" fill="{ACCENT}" class="svg-a" opacity="0.55">'
                     f'<title>第 {p["minute"] + 1} 分钟 · 眨眼 {v:.1f} 次/分</title></rect>')
    line_pts = " ".join(f"{px(i):.1f},{py_perclos(p.get('perclos', 0.0)):.1f}"
                        for i, p in enumerate(per_minute))
    if per_minute:
        parts.append(f'<polyline points="{line_pts}" fill="none" stroke="#f59e0b" '
                     f'stroke-width="2"/>')
        for i, p in enumerate(per_minute):
            parts.append(f'<circle cx="{px(i):.1f}" cy="{py_perclos(p.get("perclos", 0.0)):.1f}" '
                         f'r="3" fill="#f59e0b"><title>第 {p["minute"] + 1} 分钟 · '
                         f'PERCLOS {p.get("perclos", 0.0) * 100:.0f}%</title></circle>')
    step = max(1, n // 12)
    for i in range(0, len(per_minute), step):
        parts.append(f'<text x="{px(i):.1f}" y="{H - 14}" fill="{TEXT}" class="svg-t" font-size="11" '
                     f'text-anchor="middle">{per_minute[i]["minute"] + 1}</text>')
    parts.append(f'<text x="{W - R + 10}" y="{py_perclos(0.35):.1f}" fill="#f59e0b" '
                 f'font-size="11">35%</text>')
    parts.append(f'<text x="{W - R + 10}" y="{py_perclos(0.0):.1f}" fill="#f59e0b" '
                 f'font-size="11">0%</text>')
    parts.append(f'<text x="{L}" y="{T - 6}" fill="{TEXT}" class="svg-t" font-size="11.5">'
                 f'柱=眨眼频率(次/分) · 线=PERCLOS(闭眼占比)</text>')
    parts.append("</svg>")
    return "".join(parts)


# ----------------------------------------------------------------------
# 5. 每分钟评分柱状图
# ----------------------------------------------------------------------
def per_minute_bars(per_minute):
    W, H = 880, 240
    L, R, T, B = 52, 16, 20, 40
    pw, ph = W - L - R, H - T - B
    n = max(1, len(per_minute))

    def px(i):
        return L + (pw * (i + 0.5) / n)

    def py(v):
        return T + ph * (1.0 - max(0.0, min(100.0, v)) / 100.0)

    parts = [f'<svg viewBox="0 0 {W} {H}" xmlns="http://www.w3.org/2000/svg" '
             f'font-family="ui-sans-serif,system-ui,sans-serif">']
    for gv in (0, 25, 50, 75, 100):
        y = py(gv)
        parts.append(f'<line x1="{L}" y1="{y:.1f}" x2="{W - R}" y2="{y:.1f}" '
                     f'stroke="{BG_GRID}" stroke-width="1" class="svg-g"/>')
        parts.append(f'<text x="{L - 8}" y="{y + 4:.1f}" fill="{TEXT}" class="svg-t" font-size="11" '
                     f'text-anchor="end">{gv}</text>')
    bw = max(3.0, pw / n * 0.6)
    for i, p in enumerate(per_minute):
        v = p.get("avg_score", 0.0)
        y = py(v)
        parts.append(f'<rect x="{px(i) - bw / 2:.1f}" y="{y:.1f}" width="{bw:.1f}" '
                     f'height="{T + ph - y:.1f}" rx="2" fill="{_score_color(v)}" opacity="0.85">'
                     f'<title>第 {p["minute"] + 1} 分钟 · 平均 {v:.1f} 分 · '
                     f'分心 {p.get("distracted_s", 0):.0f}s</title></rect>')
    y60 = py(60)
    parts.append(f'<line x1="{L}" y1="{y60:.1f}" x2="{W - R}" y2="{y60:.1f}" '
                 f'stroke="#f59e0b" stroke-width="1" stroke-dasharray="4 6" opacity="0.5"/>')
    step = max(1, n // 14)
    for i in range(0, len(per_minute), step):
        parts.append(f'<text x="{px(i):.1f}" y="{H - 14}" fill="{TEXT}" class="svg-t" font-size="11" '
                     f'text-anchor="middle">{per_minute[i]["minute"] + 1}</text>')
    parts.append(f'<text x="{L}" y="{T - 6}" fill="{TEXT}" class="svg-t" font-size="11.5">'
                 f'纵轴=注意力均分，横轴=会话第 N 分钟</text>')
    parts.append("</svg>")
    return "".join(parts)


# ----------------------------------------------------------------------
# 6. 头部姿态散点
# ----------------------------------------------------------------------
def pose_scatter(scatter):
    W, H = 420, 300
    L, R, T, B = 44, 20, 22, 40
    pw, ph = W - L - R, H - T - B
    lim = 45.0

    def px(yaw):
        return L + pw * (yaw + lim) / (2 * lim)

    def py(pitch):
        return T + ph * (1.0 - (pitch + lim) / (2 * lim))

    parts = [f'<svg viewBox="0 0 {W} {H}" xmlns="http://www.w3.org/2000/svg" '
             f'font-family="ui-sans-serif,system-ui,sans-serif">']
    for v in (-30, -15, 0, 15, 30):
        parts.append(f'<line x1="{px(v):.1f}" y1="{T}" x2="{px(v):.1f}" y2="{T + ph}" '
                     f'stroke="{BG_GRID}" stroke-width="1" class="svg-g" opacity="0.6"/>')
        parts.append(f'<line x1="{L}" y1="{py(v):.1f}" x2="{W - R}" y2="{py(v):.1f}" '
                     f'stroke="{BG_GRID}" stroke-width="1" class="svg-g" opacity="0.6"/>')
    parts.append(f'<line x1="{px(0):.1f}" y1="{T}" x2="{px(0):.1f}" y2="{T + ph}" '
                 f'stroke="{TEXT}" stroke-width="1" opacity="0.35"/>')
    parts.append(f'<line x1="{L}" y1="{py(0):.1f}" x2="{W - R}" y2="{py(0):.1f}" '
                 f'stroke="{TEXT}" stroke-width="1" opacity="0.35"/>')
    for p in scatter:
        yaw, pitch, score = p.get("yaw", 0), p.get("pitch", 0), p.get("score", 50)
        if abs(yaw) > lim or abs(pitch) > lim:
            continue
        hue = max(0.0, min(140.0, (score / 100.0) * 140.0))
        parts.append(
            f'<circle cx="{px(yaw):.1f}" cy="{py(pitch):.1f}" r="3" '
            f'fill="hsl({hue:.0f},80%,55%)" opacity="0.75">'
            f'<title>偏航 {yaw:.1f}° · 俯仰 {pitch:.1f}° · 分数 {score:.0f}</title></circle>'
        )
    parts.append(f'<text x="{W - R}" y="{T + ph + 26}" fill="{TEXT}" class="svg-t" font-size="11" '
                 f'text-anchor="end">头部偏航(右+)</text>')
    parts.append(f'<text x="{L - 30}" y="{T + 10}" fill="{TEXT}" class="svg-t" font-size="11">抬头</text>')
    parts.append(f'<text x="{L - 30}" y="{T + ph}" fill="{TEXT}" class="svg-t" font-size="11">低头</text>')
    parts.append("</svg>")
    return "".join(parts)


# ----------------------------------------------------------------------
# 7. 视线方位分布环图
# ----------------------------------------------------------------------
ZONE_COLORS = {
    "center": "#22c55e", "left": "#38bdf8", "right": "#f59e0b",
    "up": "#a78bfa", "down": "#f97316",
}
ZONE_LABELS = {
    "center": "屏幕中央", "left": "看向左侧", "right": "看向右侧",
    "up": "抬头向上", "down": "低头向下（含阅读）",
}


def gaze_donut(zones, note=""):
    """视线方位占比环图（五方位）。"""
    W, H = 880, 240
    cx, cy, r_out, r_in = 150, 120, 92, 58
    total = sum(zones.values()) or 1
    parts = [f'<svg viewBox="0 0 {W} {H}" xmlns="http://www.w3.org/2000/svg" '
             f'font-family="ui-sans-serif,system-ui,sans-serif">']
    angle = -90.0
    for z in ("center", "left", "right", "up", "down"):
        n = zones.get(z, 0)
        if n <= 0:
            continue
        sweep = 360.0 * n / total
        a0 = math.radians(angle)
        a1 = math.radians(angle + min(359.99, sweep))
        large = 1 if sweep > 180 else 0
        x0o, y0o = cx + r_out * math.cos(a0), cy + r_out * math.sin(a0)
        x1o, y1o = cx + r_out * math.cos(a1), cy + r_out * math.sin(a1)
        x1i, y1i = cx + r_in * math.cos(a1), cy + r_in * math.sin(a1)
        x0i, y0i = cx + r_in * math.cos(a0), cy + r_in * math.sin(a0)
        d = (f"M {x0o:.2f} {y0o:.2f} A {r_out} {r_out} 0 {large} 1 {x1o:.2f} {y1o:.2f} "
             f"L {x1i:.2f} {y1i:.2f} A {r_in} {r_in} 0 {large} 0 {x0i:.2f} {y0i:.2f} Z")
        color = ZONE_COLORS[z]
        parts.append(f'<path d="{d}" fill="{color}" opacity="0.9"><title>{ZONE_LABELS[z]} '
                     f'{n / total * 100:.1f}%</title></path>')
        angle += sweep
    parts.append(f'<text x="{cx}" y="{cy - 4}" fill="{TEXT_STRONG}" class="svg-ts" font-size="20" '
                 f'font-weight="700" text-anchor="middle">{int(round(total))}</text>')
    parts.append(f'<text x="{cx}" y="{cy + 20}" fill="{TEXT}" class="svg-t" font-size="12" '
                 f'text-anchor="middle">采样点数</text>')
    ly = 30
    for z in ("center", "left", "right", "up", "down"):
        n = zones.get(z, 0)
        pct = n / total * 100
        parts.append(f'<rect x="330" y="{ly - 10}" width="14" height="14" rx="3" '
                     f'fill="{ZONE_COLORS[z]}"/>')
        parts.append(f'<text x="356" y="{ly + 1}" fill="{TEXT_STRONG}" class="svg-ts" font-size="13">'
                     f'{ZONE_LABELS[z]}</text>')
        parts.append(f'<text x="600" y="{ly + 1}" fill="{TEXT}" class="svg-t" font-size="13">{pct:.1f}%</text>')
        ly += 36
    if note:
        parts.append(f'<text x="330" y="{ly + 4}" fill="{TEXT}" class="svg-t" font-size="11.5">{esc(note)}</text>')
    parts.append("</svg>")
    return "".join(parts)


# ----------------------------------------------------------------------
# 8. 环境亮度曲线
# ----------------------------------------------------------------------
def brightness_chart(per_minute):
    """每分钟环境亮度折线（阈值 55 为光线不足参考线）。"""
    W, H = 880, 220
    L, R, T, B = 52, 16, 20, 40
    pw, ph = W - L - R, H - T - B
    n = max(1, len(per_minute))

    def px(i):
        return L + (pw * (i + 0.5) / n)

    def py(v):
        return T + ph * (1.0 - max(0.0, min(255.0, v)) / 255.0)

    parts = [f'<svg viewBox="0 0 {W} {H}" xmlns="http://www.w3.org/2000/svg" '
             f'font-family="ui-sans-serif,system-ui,sans-serif">']
    for gv in (0, 64, 128, 192, 255):
        y = py(gv)
        parts.append(f'<line x1="{L}" y1="{y:.1f}" x2="{W - R}" y2="{y:.1f}" '
                     f'stroke="{BG_GRID}" stroke-width="1" class="svg-g"/>')
        parts.append(f'<text x="{L - 8}" y="{y + 4:.1f}" fill="{TEXT}" class="svg-t" font-size="11" '
                     f'text-anchor="end">{gv}</text>')
    th = py(55.0)
    parts.append(f'<line x1="{L}" y1="{th:.1f}" x2="{W - R}" y2="{th:.1f}" '
                 f'stroke="#f59e0b" stroke-width="1" stroke-dasharray="4 6" opacity="0.6"/>')
    parts.append(f'<text x="{L + 6}" y="{th - 6:.1f}" fill="#f59e0b" class="svg-warn" font-size="11">'
                 f'光线不足阈值 55</text>')
    # brightness 用 is not None 判有效采样：0.0 是合法值（夜间/暗室），
    # truthy 过滤会把 0 丢成折线缺口甚至整场「无亮度数据」。
    pts = [(i, p.get("brightness")) for i, p in enumerate(per_minute) if p.get("brightness") is not None]
    if pts:
        line = " ".join(f"{px(i):.1f},{py(v):.1f}" for i, v in pts)
        parts.append(f'<polyline points="{line}" fill="none" stroke="#facc15" stroke-width="2"/>')
        for i, v in pts:
            parts.append(f'<circle cx="{px(i):.1f}" cy="{py(v):.1f}" r="3" fill="#facc15">'
                         f'<title>第 {per_minute[i]["minute"] + 1} 分钟 · 亮度 {v:.0f}/255</title>'
                         f'</circle>')
    else:
        parts.append(f'<text x="{W / 2}" y="{T + ph / 2}" fill="{TEXT}" class="svg-t" font-size="13" '
                     f'text-anchor="middle">本次会话无亮度数据</text>')
    step = max(1, n // 14)
    for i in range(0, len(per_minute), step):
        parts.append(f'<text x="{px(i):.1f}" y="{H - 14}" fill="{TEXT}" class="svg-t" font-size="11" '
                     f'text-anchor="middle">{per_minute[i]["minute"] + 1}</text>')
    parts.append(f'<text x="{L}" y="{T - 6}" fill="{TEXT}" class="svg-t" font-size="11.5">'
                 f'纵轴=画面平均亮度(0-255)，横轴=会话第 N 分钟</text>')
    parts.append("</svg>")
    return "".join(parts)


# ----------------------------------------------------------------------
# 9. 近 N 天趋势（分析页）
# ----------------------------------------------------------------------
def daily_bars(daily):
    """柱=每日平均注意力，折线=专注分钟（右轴）。"""
    W, H = 880, 260
    L, R, T, B = 52, 60, 22, 42
    pw, ph = W - L - R, H - T - B
    n = max(1, len(daily))
    max_focus = max([d.get("focus_minutes", 0.0) for d in daily] + [30.0]) * 1.25

    def px(i):
        return L + (pw * (i + 0.5) / n)

    def py(v):
        return T + ph * (1.0 - max(0.0, min(100.0, v)) / 100.0)

    def pyf(v):
        return T + ph * (1.0 - max(0.0, min(max_focus, v)) / max_focus)

    parts = [f'<svg viewBox="0 0 {W} {H}" xmlns="http://www.w3.org/2000/svg" '
             f'font-family="ui-sans-serif,system-ui,sans-serif">']
    for gv in (0, 25, 50, 75, 100):
        y = py(gv)
        parts.append(f'<line x1="{L}" y1="{y:.1f}" x2="{W - R}" y2="{y:.1f}" '
                     f'stroke="{BG_GRID}" stroke-width="1" class="svg-g"/>')
        parts.append(f'<text x="{L - 8}" y="{y + 4:.1f}" fill="{TEXT}" class="svg-t" font-size="11" '
                     f'text-anchor="end">{gv}</text>')
    bw = max(6.0, pw / n * 0.42)
    fpts = []
    for i, d in enumerate(daily):
        v = d.get("avg_score")
        if v is not None:
            y = py(v)
            parts.append(f'<rect x="{px(i) - bw:.1f}" y="{y:.1f}" width="{bw:.1f}" '
                         f'height="{T + ph - y:.1f}" rx="3" fill="{_score_color(v)}" opacity="0.9">'
                         f'<title>{d.get("date", "")} · 平均 {v:.1f} 分 · '
                         f'{d.get("sessions", 0)} 个会话</title></rect>')
        else:
            parts.append(f'<rect x="{px(i) - bw:.1f}" y="{T + ph - 4:.1f}" width="{bw:.1f}" '
                         f'height="4" rx="2" fill="{BG_GRID}" class="svg-g"/>')
        fpts.append((px(i) + bw * 0.6, pyf(d.get("focus_minutes", 0.0))))
        parts.append(f'<text x="{px(i):.1f}" y="{H - 16}" fill="{TEXT}" class="svg-t" font-size="11" '
                     f'text-anchor="middle">{d.get("label", "")}</text>')
    line = " ".join(f"{x:.1f},{y:.1f}" for x, y in fpts)
    parts.append(f'<polyline points="{line}" fill="none" stroke="#5eead4" class="svg-a" '
                 f'stroke-width="2" stroke-dasharray="5 4"/>')
    for (x, y), d in zip(fpts, daily):
        parts.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3.2" fill="#5eead4" class="svg-a">'
                     f'<title>专注 {d.get("focus_minutes", 0):.0f} 分钟</title></circle>')
    parts.append(f'<text x="{W - R + 8}" y="{pyf(max_focus):.1f}" fill="#5eead4" class="svg-a" '
                 f'font-size="11">0</text>')
    parts.append(f'<text x="{W - R + 8}" y="{pyf(max_focus / 2):.1f}" fill="#5eead4" class="svg-a" '
                 f'font-size="11">{max_focus / 2:.0f}分</text>')
    parts.append(f'<text x="{L}" y="{T - 8}" fill="{TEXT}" class="svg-t" font-size="11.5">'
                 f'柱=日均注意力（左轴 0-100） · 虚线=专注分钟（右轴）</text>')
    parts.append("</svg>")
    return "".join(parts)


# ----------------------------------------------------------------------
# 9b. 周报：本周 vs 上周 每日对比（双柱）
# ----------------------------------------------------------------------
def weekly_compare_bars(this_daily, prev_daily):
    """每天两根柱：本周=按分数着色实心，上周=灰蓝半透明；无数据的日期画底线。"""
    W, H = 880, 260
    L, R, T, B = 52, 16, 26, 42
    pw, ph = W - L - R, H - T - B
    n = max(1, len(this_daily))

    def px(i):
        return L + pw * (i + 0.5) / n

    def py(v):
        return T + ph * (1.0 - max(0.0, min(100.0, v)) / 100.0)

    parts = [f'<svg viewBox="0 0 {W} {H}" xmlns="http://www.w3.org/2000/svg" '
             f'font-family="ui-sans-serif,system-ui,sans-serif">']
    for gv in (0, 25, 50, 75, 100):
        y = py(gv)
        parts.append(f'<line x1="{L}" y1="{y:.1f}" x2="{W - R}" y2="{y:.1f}" '
                     f'stroke="{BG_GRID}" stroke-width="1" class="svg-g"/>')
        parts.append(f'<text x="{L - 8}" y="{y + 4:.1f}" fill="{TEXT}" class="svg-t" font-size="11" '
                     f'text-anchor="end">{gv}</text>')
    slot = pw / n
    bw = max(5.0, min(20.0, slot * 0.26))
    gap = 2.0
    for i, d in enumerate(this_daily):
        pd = (prev_daily[i] if prev_daily and i < len(prev_daily) else None) or {}
        cx = px(i)
        # 上周柱（左，半透明）
        pv = pd.get("avg_score")
        if pv is not None:
            y = py(pv)
            parts.append(f'<rect x="{cx - bw - gap:.1f}" y="{y:.1f}" width="{bw:.1f}" '
                         f'height="{T + ph - y:.1f}" rx="3" fill="#64748b" opacity="0.38">'
                         f'<title>上周 {pd.get("date", "")} · 平均 {pv:.1f} 分</title></rect>')
        else:
            parts.append(f'<rect x="{cx - bw - gap:.1f}" y="{T + ph - 3:.1f}" width="{bw:.1f}" '
                         f'height="3" rx="1.5" fill="{BG_GRID}" class="svg-g"/>')
        # 本周柱（右，按分数着色）
        v = d.get("avg_score")
        if v is not None:
            y = py(v)
            parts.append(f'<rect x="{cx + gap:.1f}" y="{y:.1f}" width="{bw:.1f}" '
                         f'height="{T + ph - y:.1f}" rx="3" fill="{_score_color(v)}" opacity="0.92">'
                         f'<title>本周 {d.get("date", "")} · 平均 {v:.1f} 分 · '
                         f'专注 {d.get("focus_minutes", 0):.0f} 分钟</title></rect>')
        else:
            parts.append(f'<rect x="{cx + gap:.1f}" y="{T + ph - 3:.1f}" width="{bw:.1f}" '
                         f'height="3" rx="1.5" fill="{BG_GRID}" class="svg-g"/>')
        parts.append(f'<text x="{cx:.1f}" y="{H - 16}" fill="{TEXT}" class="svg-t" font-size="11" '
                     f'text-anchor="middle">{d.get("label", "")}</text>')
    parts.append(f'<rect x="{L + 4}" y="{T - 14}" width="11" height="11" rx="2" '
                 f'fill="#22c55e" opacity="0.9"/>')
    parts.append(f'<text x="{L + 20}" y="{T - 5}" fill="{TEXT_STRONG}" class="svg-ts" font-size="12">本周</text>')
    parts.append(f'<rect x="{L + 60}" y="{T - 14}" width="11" height="11" rx="2" '
                 f'fill="#64748b" opacity="0.38"/>')
    parts.append(f'<text x="{L + 76}" y="{T - 5}" fill="{TEXT_STRONG}" class="svg-ts" font-size="12">上周</text>')
    parts.append("</svg>")
    return "".join(parts)


# ----------------------------------------------------------------------
# 10. 24 小时时段画像（分析页）
# ----------------------------------------------------------------------
def hourly_bars(hourly):
    """24 小时平均注意力柱状图，最佳时段高亮。"""
    W, H = 880, 250
    L, R, T, B = 52, 16, 22, 42
    pw, ph = W - L - R, H - T - B
    n = 24

    def px(i):
        return L + (pw * (i + 0.5) / n)

    def py(v):
        return T + ph * (1.0 - max(0.0, min(100.0, v)) / 100.0)

    best = None
    best_v = None
    for h in hourly:
        if h.get("minutes", 0) >= 10 and h.get("avg_score") is not None and \
                (best_v is None or h["avg_score"] > best_v):
            best_v, best = h["avg_score"], h["hour"]

    parts = [f'<svg viewBox="0 0 {W} {H}" xmlns="http://www.w3.org/2000/svg" '
             f'font-family="ui-sans-serif,system-ui,sans-serif">']
    for gv in (0, 25, 50, 75, 100):
        y = py(gv)
        parts.append(f'<line x1="{L}" y1="{y:.1f}" x2="{W - R}" y2="{y:.1f}" '
                     f'stroke="{BG_GRID}" stroke-width="1" class="svg-g"/>')
        parts.append(f'<text x="{L - 8}" y="{y + 4:.1f}" fill="{TEXT}" class="svg-t" font-size="11" '
                     f'text-anchor="end">{gv}</text>')
    bw = pw / n * 0.62
    for h in hourly:
        i = h["hour"]
        v = h.get("avg_score")
        if v is not None:
            y = py(v)
            stroke = f' stroke="{ACCENT}" class="svg-a" stroke-width="2"' if h["hour"] == best else ""
            parts.append(f'<rect x="{px(i) - bw / 2:.1f}" y="{y:.1f}" width="{bw:.1f}" '
                         f'height="{T + ph - y:.1f}" rx="3" fill="{_score_color(v)}" '
                         f'opacity="0.9"{stroke}>'
                         f'<title>{h["hour"]:02d}:00 · 平均 {v:.1f} 分 · '
                         f'专注 {h.get("focus_minutes", 0):.0f} 分钟</title></rect>')
        else:
            parts.append(f'<rect x="{px(i) - bw / 2:.1f}" y="{T + ph - 3:.1f}" '
                         f'width="{bw:.1f}" height="3" rx="1.5" fill="{BG_GRID}" class="svg-g"/>')
    for i in range(0, 24, 2):
        parts.append(f'<text x="{px(i):.1f}" y="{H - 14}" fill="{TEXT}" class="svg-t" font-size="11" '
                     f'text-anchor="middle">{i}</text>')
    if best is not None:
        parts.append(f'<text x="{W - R}" y="{T - 8}" fill="{ACCENT}" class="svg-a" font-size="12" '
                     f'text-anchor="end">最佳时段 {"%02d:00" % best}（平均 {best_v:.1f} 分）已高亮</text>')
    parts.append(f'<text x="{L}" y="{T - 8}" fill="{TEXT}" class="svg-t" font-size="11.5">'
                 f'纵轴=平均注意力，横轴=小时（0-23）</text>')
    parts.append("</svg>")
    return "".join(parts)
