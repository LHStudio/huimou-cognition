# -*- coding: utf-8 -*-
"""番茄钟：专注 / 休息周期计时（基于流水线时钟，兼容演示倍速）。

- focus_min 分钟专注 -> break_min 分钟休息，循环往复；
- 专注阶段计入学习时长，休息阶段不计入专注统计；
- 阶段切换产生事件（pomodoro_break / pomodoro_focus）；
- 自适应模式：检测到疲劳趋势（PERCLOS 高 / 分心预测风险高）时，
  自动缩短本次专注段并延长休息（rather than 死守固定 25/5），
  让"计时器"变成会看状态的"智能教练"。
"""


def _num_or_default(v, default):
    """请求参数安全转 float：非法值/NaN/inf/非正数一律回落 default，避免接口 500。"""
    if v is None or v == "":
        return default
    try:
        f = float(v)
    except (TypeError, ValueError):
        return default
    if f != f or f in (float("inf"), float("-inf")) or f <= 0:
        return default
    return f


class PomodoroTimer:
    def __init__(self, cfg):
        self.cfg = cfg
        self.active = False
        self.phase = "focus"          # focus / break
        self.focus_min = float(cfg.pomodoro_focus_min)
        self.break_min = float(cfg.pomodoro_break_min)
        self.phase_end = 0.0          # 当前阶段结束（流水线时钟）
        self.cycle = 0                # 已完成的专注周期数
        self._last_ts = 0.0

        # 自适应
        self.adaptive = bool(getattr(cfg, "pomodoro_adaptive", True))
        self.adapted = 0              # 自适应干预次数（本次会话累计）
        self._tired_acc = 0.0         # 本专注段"疲劳趋势"累计时长
        self._adapted_phase = False   # 本阶段是否已调整过
        self._extend_break_s = 0.0    # 切到休息时追加的时长
        self._last_adapt_ts = None

    # ------------------------------------------------------------------
    def start(self, focus_min=None, break_min=None, ts=0.0, adaptive=None):
        self.focus_min = max(1.0, _num_or_default(focus_min, self.focus_min))
        self.break_min = max(0.5, _num_or_default(break_min, self.break_min))
        if adaptive is not None:
            self.adaptive = bool(adaptive)
        self.active = True
        self.phase = "focus"
        self.cycle = 0
        self.adapted = 0
        self._last_ts = ts
        self._last_adapt_ts = ts
        self._tired_acc = 0.0
        self._adapted_phase = False
        self._extend_break_s = 0.0
        self.phase_end = ts + self.focus_min * 60.0

    def stop(self):
        self.active = False
        self.phase = "focus"
        self._last_adapt_ts = None
        # 完成数随停止清零：新会话未开番茄钟时，顶栏不应显示上一会话的"完成 N 个"
        self.cycle = 0
        self.adapted = 0

    # ------------------------------------------------------------------
    def tick(self, ts):
        """推进到 ts，返回 (phase, events)；events 为阶段切换事件列表。"""
        if not self.active:
            return "focus", []
        self._last_ts = ts
        events = []
        guard = 0
        while self.active and ts >= self.phase_end and guard < 1000:
            guard += 1
            if self.phase == "focus":
                self.cycle += 1
                self.phase = "break"
                extra_s = self._extend_break_s
                self.phase_end += self.break_min * 60.0 + extra_s
                msg = "第 %d 个番茄完成，休息 %d 分钟，起来活动一下吧" % (
                    self.cycle, max(1, int(round(self.break_min + extra_s / 60.0))))
                if extra_s > 0:
                    msg = ("自适应番茄钟：本次休息自动延长至 %d 分钟（检测到疲劳趋势）"
                           % max(1, int(round(self.break_min + extra_s / 60.0))))
                events.append({
                    "t": round(ts, 1), "etype": "pomodoro_break", "level": "ok",
                    "msg": msg,
                })
            else:
                self.phase = "focus"
                self.phase_end += self.focus_min * 60.0
                events.append({
                    "t": round(ts, 1), "etype": "pomodoro_focus", "level": "info",
                    "msg": "休息结束，开始第 %d 个专注周期（%d 分钟）" %
                           (self.cycle + 1, int(self.focus_min)),
                })
            self._tired_acc = 0.0
            self._adapted_phase = False
            self._extend_break_s = 0.0
        return self.phase, events

    # ------------------------------------------------------------------
    def adapt(self, ts, perclos=0.0, risk=None):
        """自适应调整（每帧调用）：疲劳趋势累计 -> 缩短专注 / 延长休息。

        返回事件列表（可能为空）。
        """
        if not self.active or not self.adaptive:
            return []
        now = ts
        if self._last_adapt_ts is None:
            self._last_adapt_ts = now
            return []
        dt = max(0.0, min(2.0, now - self._last_adapt_ts))
        self._last_adapt_ts = now
        events = []
        cfg = self.cfg

        tired = (perclos >= getattr(cfg, "adaptive_tired_perclos", 0.24)
                 or (risk is not None and risk >= getattr(cfg, "adaptive_risk_high", 0.80)))

        if self.phase == "focus":
            if tired:
                self._tired_acc += dt
            else:
                self._tired_acc = max(0.0, self._tired_acc - dt * 0.5)
            if (not self._adapted_phase
                    and self._tired_acc >= getattr(cfg, "adaptive_tired_hold_s", 20.0)
                    and self.phase_end - now > 30.0):
                # 提前结束专注段（至少保留 30 秒缓冲），并标记延长休息
                self._adapted_phase = True
                self.adapted += 1
                self._extend_break_s = getattr(cfg, "adaptive_extend_break_min", 2.0) * 60.0
                cut = max(0.0, (self.phase_end - now) * 0.5)
                self.phase_end -= cut
                events.append({
                    "t": round(now, 1), "etype": "pomodoro_adaptive", "level": "warn",
                    "msg": ("自适应番茄钟：检测到疲劳趋势（闭眼比例 %d%%），"
                            "本次专注段自动缩短 %.0f 秒，休息将延长 %.0f 分钟"
                            % (round(perclos * 100), cut,
                               getattr(cfg, "adaptive_extend_break_min", 2.0))),
                })
        else:  # break：休息中疲劳不缓解则延长一次
            if tired:
                self._tired_acc += dt
            else:
                self._tired_acc = max(0.0, self._tired_acc - dt * 0.5)
            if (not self._adapted_phase
                    and self._tired_acc >= getattr(cfg, "adaptive_tired_hold_s", 20.0)):
                self._adapted_phase = True
                self.adapted += 1
                self.phase_end += 60.0  # 休息再加 1 分钟
                events.append({
                    "t": round(now, 1), "etype": "pomodoro_adaptive", "level": "info",
                    "msg": "自适应番茄钟：疲劳尚未缓解，休息自动延长 1 分钟",
                })
        return events

    # ------------------------------------------------------------------
    def snapshot(self):
        return {
            "active": self.active,
            "phase": self.phase,
            "phase_label": "专注" if self.phase == "focus" else "休息",
            "remaining": round(max(0.0, self.phase_end - self._last_ts), 1) if self.active else 0.0,
            "cycle": self.cycle,
            "focus_min": self.focus_min,
            "break_min": self.break_min,
            "adaptive": self.adaptive,
            "adapted": self.adapted,
        }
