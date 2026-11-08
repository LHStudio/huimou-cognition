"""会话管理：注意力评分编排、采样记录、事件检测、番茄钟/目标、WebSocket 快照。"""
import threading
import time
from collections import deque

from backend.attention.predictor import DistractionPredictor
from backend.attention.scorer import AttentionScorer
from backend.pomodoro import PomodoroTimer
from backend.vision.expression import EXPRESSION_LABELS
from config import GAZE_ZONE_LABELS, STATE_LABELS


def _safe_float(v, default=None):
    """把请求参数安全转成有限 float（非法值/NaN/inf 一律回退 default，防止接口 500）。"""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return default
    if f != f or f in (float("inf"), float("-inf")):
        return default
    return f


class SessionManager:
    def __init__(self, cfg, store):
        self.cfg = cfg
        self.store = store
        self._lock = threading.RLock()
        self.scorer = AttentionScorer(cfg)
        self.score_ema = 70.0
        # 分心预测（轻量序列模型，启动时后台用历史数据训练）
        self.predictor = DistractionPredictor(cfg)
        self.forecast = None
        self._last_pred_ts = -1e9

        self.active = False
        self.session_id = None
        self.start_clock = 0.0
        self.start_wall = 0.0
        self.records = []
        self.events = []
        self.new_events = []          # 待推送给前端
        self._event_queues = []       # 每个 WS 连接一个独立事件队列（广播用，防多端抢事件）
        self.last_record_ts = -1e9
        self.mode = "demo" if cfg.demo else "camera"

        # 事件节流 / 持续跟踪
        self._close_notified = 0.0
        self._last_frames = {}
        self.fa_latest = None
        self.fps = 0.0

        # 键鼠活跃度 / 演示强制触发
        self._input_rate = 0.0
        self._force = None            # {"kind":..., "until": ts}（答辩演示快捷键）

        # 番茄钟 / 学习目标 / 统计
        self.pomodoro = PomodoroTimer(cfg)
        self.goal = None              # {"target_s":.., "target_score":..}
        self.goal_reached = False
        self.study_time = 0.0         # 专注阶段累计时长（秒）
        self.focus_streak = 0.0       # 当前连续专注时长
        self._streak_since = None
        self._last_st = 0.0

        # 持续型信号计时（秒，相对会话开始）
        self._extra_since = None
        self._low_light_since = None
        self._head_down_since = None
        self._tilt_since = None
        self._phone_since = None
        self._hand_since = None
        self._slouch_since = None
        self._sedentary_acc = 0.0
        self._away_since = None

        # 桌面活动（学习/娱乐应用分类）
        self.desktop = None            # 最近一次前台窗口信息
        self.app_time = {}             # 分类 -> 累计秒
        self.app_usage = {}            # 应用名 -> 累计秒
        self.fun_time = 0.0            # 娱乐应用累计秒
        self._fun_since = None
        self._last_cat = None
        self._app_switch_count = 0

    # ------------------------------------------------------------------
    # 外部接口
    # ------------------------------------------------------------------
    def start_session(self, goal_minutes=None, goal_score=None):
        with self._lock:
            if self.active:
                return {"ok": False, "error": "会话已在进行中", "id": self.session_id}
            sid = self.store.new_session_id()
            self.session_id = sid
            self.active = True
            self.start_clock = None   # 第一帧到达时确定
            self.start_wall = time.time()
            self.records = []
            self.events = []
            self.new_events = []
            self.last_record_ts = -1e9
            self.scorer = AttentionScorer(self.cfg)
            self.pomodoro.stop()
            self.goal = None
            self.goal_reached = False
            gm = _safe_float(goal_minutes)
            gs = _safe_float(goal_score, 0.0)
            if gm is not None and gm > 0:
                self.goal = {
                    "target_s": gm * 60.0,
                    "target_score": max(0.0, gs),
                }
            self.study_time = 0.0
            self.focus_streak = 0.0
            self._streak_since = None
            self._last_st = 0.0
            self.forecast = None
            self._last_pred_ts = -1e9
            self._force = None
            self._extra_since = None
            self._low_light_since = None
            self._head_down_since = None
            self._tilt_since = None
            self._phone_since = None
            self._hand_since = None
            self._slouch_since = None
            self._sedentary_acc = 0.0
            self._away_since = None
            self.app_time = {}
            self.app_usage = {}
            self.fun_time = 0.0
            self._fun_since = None
            self._last_cat = None
            self._app_switch_count = 0
            # 事件节流时间戳与会话相对时间绑定，必须随会话重置，
            # 否则上一会话的大数值 st 会压制新会话的全部节流告警
            self._last_frames = {}
            self._close_notified = 0.0
            self.desktop = None
            self._input_rate = 0.0
            self.store.create_session(sid, self.start_wall, self.mode)
            return {"ok": True, "id": sid, "started_at": self.start_wall,
                    "goal": self.goal}

    def add_chapter(self, title, course_pos=None):
        """给进行中的会话打一个课程章节点（t 与会话采样时钟对齐）。"""
        title = str(title or "").strip()[:60]
        if not title:
            return None
        with self._lock:
            if not self.active or self.session_id is None:
                return None
            sid = self.session_id
            t = max(0.0, self._last_st)
        try:
            course_pos = float(course_pos) if course_pos is not None else None
        except (TypeError, ValueError):
            course_pos = None
        self.store.add_chapter(sid, round(t, 1), title, course_pos)
        return {"ok": True, "session_id": sid, "t": round(t, 1),
                "title": title, "course_pos": course_pos}

    def stop_session(self):
        with self._lock:
            if not self.active:
                return {"ok": False, "error": "当前没有进行中的会话"}
            sid = self.session_id
            records = list(self.records)
            events = list(self.events)
            duration = records[-1]["t"] if records else 0.0
            pom = self.pomodoro.snapshot()
            goal = dict(self.goal) if self.goal else None
            study_time = self.study_time
            # 桌面统计在锁内拷贝：锁外读取可能与紧随其到的 start_session 竞态
            mode = self.mode
            start_wall = self.start_wall
            app_time = dict(self.app_time)
            app_usage = dict(self.app_usage)
            fun_time = self.fun_time
            app_switch_count = self._app_switch_count
            self.active = False
            self.session_id = None
            self.pomodoro.stop()

        from backend.attention import timeseries
        meta = {
            "mode": mode,
            "started_at": start_wall,
            "ended_at": time.time(),
            "records": len(records),
            "goal": goal,
            "pomodoro": {
                "used": pom["active"] or pom["cycle"] > 0,
                "focus_min": pom["focus_min"],
                "break_min": pom["break_min"],
                "done": pom["cycle"],
            },
            "study_time": round(study_time, 1),
            "desktop": {
                "category_time": {k: round(v, 1) for k, v in app_time.items()},
                "top_apps": sorted(
                    ({"app": k, "s": round(v, 1)} for k, v in app_usage.items()),
                    key=lambda x: x["s"], reverse=True)[:8],
                "fun_time": round(fun_time, 1),
                "switches": app_switch_count,
            } if (app_time or app_usage) else None,
        }
        summary = timeseries.compute_summary(records, events, meta)
        # 空会话（无采样记录）avg_score 落 NULL：以「-」显示在历史列表，
        # 且被分析/评价/成就的 avg_score IS NOT NULL 过滤自然排除——
        # 落 0.0 会让误触的几秒会话显示成「平均注意力 0.0 分」
        avg = summary.get("avg_score") if not summary.get("empty") else None
        try:
            self.store.insert_records(sid, records)
            self.store.insert_events(sid, events)
            self.store.finish_session(sid, time.time(), duration, avg, summary)
        except Exception:
            # DB 抖动（磁盘满/锁超时）不应让整场会话数据无声丢失
            import logging
            logging.exception("会话 %s 落库失败（%d 条记录）", sid, len(records))
        # 每次会话结束后增量重训分心预测模型（后台线程，不阻塞响应）
        self.predictor.train_async(self.store)
        return {"ok": True, "id": sid, "duration": duration, "summary": summary,
                "report_url": f"/report/{sid}"}

    # ------------------------------------------------------------------
    def start_pomodoro(self, focus_min=None, break_min=None):
        with self._lock:
            if not self.active:
                return {"ok": False, "error": "请先开始学习会话，再启动番茄钟"}
            ts = self._current_ts()
            self.pomodoro.start(_safe_float(focus_min), _safe_float(break_min), ts)
            return {"ok": True, **self.pomodoro.snapshot()}

    def stop_pomodoro(self):
        with self._lock:
            self.pomodoro.stop()
            return {"ok": True}

    def _current_ts(self):
        if self.fa_latest is not None:
            return self.fa_latest.ts
        return self.start_clock if self.start_clock is not None else 0.0

    def set_desktop(self, d):
        """桌面监控线程回调：更新当前前台窗口信息（摄像头模式）。"""
        if d:
            self.desktop = d

    # ------------------------------------------------------------------
    def force(self, kind, duration=None, base_ts=None):
        """答辩演示快捷键：强制触发 分心 / 疲劳 / 他人干扰 / 离开（摄像头与演示模式通吃）。

        base_ts：演示模式跳转剧本后时钟会前跳，用新的剧本时间作为起点，
        保证强制窗口仍然覆盖跳转后的片段。
        """
        kind = (kind or "").lower()
        if kind in ("extra", "other_face"):
            kind = "extra_face"
        if kind in ("focused", "normal", "reset"):
            with self._lock:
                self._force = None
            return {"ok": True, "kind": "focused", "duration": 0.0, "label": "恢复正常"}
        names = {"distracted": "分心", "fatigued": "疲劳",
                 "extra_face": "他人干扰", "away": "离开"}
        if kind not in names:
            return {"ok": False, "error": "未知触发类型（distracted/fatigued/extra_face/away）"}
        # duration/base_ts 都经 _safe_float 净化：NaN 会让 `until = ts + duration`
        # 变成 nan，而 `ts > nan` 恒 False，强制窗口此后永不过期（演示状态卡死）。
        duration = _safe_float(duration, None)
        if duration is None or duration <= 0:
            duration = _safe_float(getattr(self.cfg, "demo_force_s", 20.0), 20.0)
        ts = _safe_float(base_ts, None) if base_ts is not None else self._current_ts()
        if ts is None:
            ts = self._current_ts()
        with self._lock:
            self._force = {"kind": kind, "until": ts + duration}
            if self.active:
                st = max(0.0, ts - (self.start_clock or ts))
                self._push_event(st, "demo_trigger",
                                 "演示触发：强制%s（持续 %.0f 秒）" % (names[kind], duration),
                                 "warn" if kind != "away" else "info")
        return {"ok": True, "kind": kind, "duration": duration, "label": names[kind]}

    def _apply_signal_force(self, fa, ts):
        """评分前注入信号级强制（他人干扰/疲劳），让评分链路真实响应。"""
        f = self._force
        if not f or ts > f["until"]:
            return
        if f["kind"] == "extra_face":
            fa.extra_faces = max(1, int(getattr(fa, "extra_faces", 0)))
        elif f["kind"] == "fatigued":
            fa.perclos = max(fa.perclos, 0.42)
        elif f["kind"] == "away":
            fa.present = False

    def _apply_state_force(self, fa, ts):
        """评分后强制状态（分心/疲劳/离开），保证评委肉眼可见。"""
        f = self._force
        if not f or ts > f["until"]:
            if f and ts > f["until"]:
                self._force = None
            return
        kind = f["kind"]
        if kind == "distracted":
            self.scorer.score = min(self.scorer.score, 38.0)
            self.scorer.state = "distracted"
            self.scorer.last_switch_ts = ts
        elif kind == "fatigued":
            self.scorer.state = "fatigued"
            self.scorer.last_switch_ts = ts
        elif kind == "away":
            self.scorer.state = "away"
            self.scorer.last_switch_ts = ts
        fa.score = round(self.scorer.score, 1)
        fa.state = self.scorer.state

    def _update_forecast(self, ts):
        """分心预测：每 predict_interval_s 用最近 30s 特征推理一次并预警。"""
        if ts - self._last_pred_ts < self.cfg.predict_interval_s:
            return
        self._last_pred_ts = ts
        res = self.predictor.predict(self.records)
        if res is None:
            return
        # 风险 EMA 平滑：单次推理抖动大，直接展示会"忽高忽低"；
        # 平滑后再用于 KPI 展示与预警事件（首次直接采用）
        prev = (self.forecast or {}).get("risk")
        risk = res.get("risk")
        if isinstance(risk, (int, float)) and isinstance(prev, (int, float)):
            res = dict(res, risk=round(0.6 * risk + 0.4 * prev, 3))
        self.forecast = res
        if (self.active and res["risk"] >= self.cfg.predict_risk_warn
                and self.scorer.state not in ("distracted", "fatigued", "away")):
            st = max(0.0, ts - (self.start_clock or ts))
            self._throttled(
                st, "distraction_risk", 90.0,
                "分心预警：未来 %d 秒内注意力可能下滑（风险 %.0f%%），建议深呼吸/调整坐姿"
                % (res["lead_s"], res["risk"] * 100.0), "warn")

    # ------------------------------------------------------------------
    def on_frame(self, fa, fps=0.0):
        """流水线每帧调用：评分 + 采样 + 事件。"""
        ts = fa.ts
        # 键鼠活跃度（演示模式由剧本写入 fa；摄像头模式由桌面监控线程统计）
        d = getattr(fa, "desktop", None)
        rate = None
        if isinstance(d, dict):
            if d.get("input_rate") is not None:
                rate = float(d.get("input_rate") or 0.0)
            else:
                rate = float(getattr(fa, "input_rate", 0.0) or 0.0)
        elif self.desktop and self.desktop.get("input_rate") is not None:
            rate = float(self.desktop.get("input_rate") or 0.0)
        if rate is not None:
            self._input_rate = rate
        fa.input_rate = self._input_rate
        # 强制触发（信号级先注入，参与真实评分链路）
        self._apply_signal_force(fa, ts)
        changed, new_state, old_state = self.scorer.update(fa, ts)
        self._apply_state_force(fa, ts)
        self.fa_latest = fa
        self.fps = fps

        with self._lock:
            if not self.active:
                return
            if self.start_clock is None:
                self.start_clock = ts
            st = ts - self.start_clock
            dtf = max(0.0, min(1.0, st - self._last_st))
            self._last_st = st

            # ---- 番茄钟阶段推进（含自适应调整）----
            phase, pom_events = self.pomodoro.tick(ts)
            risk = (self.forecast or {}).get("risk") if self.forecast else None
            pom_events = list(pom_events) + self.pomodoro.adapt(ts, fa.perclos, risk)
            fa.phase = phase if self.pomodoro.active else "focus"
            for ev in pom_events:
                self._push_event(st, ev.get("etype", "pomodoro"),
                                 ev.get("msg", ""), ev.get("level", "info"))

            # ---- 学习时长与目标 ----
            if fa.phase == "focus":
                self.study_time += dtf
            if self.goal and not self.goal_reached and self.study_time >= self.goal["target_s"]:
                self.goal_reached = True
                self._push_event(st, "goal_reached", "学习目标达成！已完成目标时长 %.0f 分钟" %
                                 (self.goal["target_s"] / 60.0), "ok")

            # ---- 连续专注计时 ----
            if fa.state == "focused":
                if self._streak_since is None:
                    self._streak_since = st
                self.focus_streak = st - self._streak_since
            else:
                self._streak_since = None
                self.focus_streak = 0.0

            if changed:
                self._emit_state_event(st, old_state, new_state)

            # ---- 桌面活动（学习/娱乐应用）----
            d = getattr(fa, "desktop", None)
            if d is not None:
                self.desktop = d
            self._track_desktop(st, dtf)

            # 持续型事件
            if fa.present:
                self._track_present_events(fa, st, dtf)
            else:
                self._extra_since = None
                self._low_light_since = None
                self._head_down_since = None
                self._tilt_since = None
                self._phone_since = None
                self._hand_since = None
                self._slouch_since = None
                # 离开超过阈值视为起身，重置久坐计时
                if self._away_since is None:
                    self._away_since = st
                elif st - self._away_since >= self.cfg.sedentary_reset_away_s:
                    self._sedentary_acc = 0.0

            # 2Hz 采样
            if ts - self.last_record_ts >= 1.0 / self.cfg.record_hz:
                self.last_record_ts = ts
                self.records.append(self._make_record(fa, st))

        # 分心预测预警（锁外执行推理：预测耗时不应阻塞 WS 快照/健康检查抢锁）
        self._update_forecast(ts)

    def _track_desktop(self, st, dtf):
        """累计桌面活动时长并产生娱乐/回归事件。"""
        d = self.desktop
        if not d:
            return
        cat = d.get("category") or "unknown"
        if cat != self._last_cat:
            if self._last_cat is not None:
                self._app_switch_count += 1
            self._last_cat = cat
        self.app_time[cat] = self.app_time.get(cat, 0.0) + dtf
        app = d.get("app") or ""
        if app:
            self.app_usage[app] = self.app_usage.get(app, 0.0) + dtf

        if cat == "fun":
            self.fun_time += dtf
            if self._fun_since is None:
                self._fun_since = st
            elif st - self._fun_since >= self.cfg.fun_alert_hold_s:
                title = d.get("title") or d.get("app") or "未知应用"
                self._throttled(st, "entertainment", self.cfg.fun_alert_interval_s,
                                "检测到娱乐应用「%s」已持续 %.0f 秒，建议回到学习任务"
                                % (title[:24], st - self._fun_since), "warn")
        else:
            if self._fun_since is not None and st - self._fun_since >= self.cfg.fun_alert_hold_s:
                self._push_event(st, "study_back", "已离开娱乐应用，继续加油", "ok")
            self._fun_since = None

    def _track_present_events(self, fa, st, dtf):
        cfg = self.cfg
        self._away_since = None

        if fa.yawning:
            self._push_event(st, "yawn", "检测到打哈欠", "warn")
        if fa.closeness > cfg.too_close_ratio and st - self._close_notified > 60.0:
            self._close_notified = st
            self._push_event(st, "too_close", "距离屏幕过近，注意调整坐姿", "warn")
        if fa.blink_rate > 0:
            if fa.blink_rate < cfg.blink_rate_low and st > 20.0:
                self._throttled(st, "blink_low", 90.0,
                                "眨眼频率偏低（%.1f 次/分），注意用眼健康" % fa.blink_rate, "warn")
            elif fa.blink_rate > cfg.blink_rate_high:
                self._throttled(st, "blink_high", 90.0,
                                "眨眼频率偏高（%.1f 次/分）" % fa.blink_rate, "info")
        if fa.fidget > cfg.fidget_high:
            self._throttled(st, "fidget", 120.0, "坐姿波动较大，尝试保持稳定姿势", "info")

        # 表情 / 情绪（困惑检测：皱眉+眯眼+抿嘴；无聊：嘴角下垂+目光下移）
        if getattr(fa, "confusion", 0.0) >= cfg.confusion_alert:
            self._throttled(st, "confused", cfg.confusion_interval_s,
                            "检测到困惑表情（皱眉/抿嘴），可回看当前内容或放慢节奏", "info")
        elif getattr(fa, "boredom", 0.0) >= 0.60:
            self._throttled(st, "bored", cfg.confusion_interval_s,
                            "检测到无聊表情（嘴角下垂/目光下移），建议切换任务或短暂休息", "info")

        # 他人干扰（第二张人脸持续出现）
        if getattr(fa, "extra_faces", 0) > 0:
            if self._extra_since is None:
                self._extra_since = st
            elif st - self._extra_since >= cfg.extra_face_hold_s:
                self._throttled(st, "extra_face", cfg.extra_face_interval_s,
                                "画面中出现其他人（他人干扰），建议保持独立的学习空间", "warn")
        else:
            self._extra_since = None

        # 环境光线不足
        if 0 < fa.brightness < cfg.low_light_threshold:
            if self._low_light_since is None:
                self._low_light_since = st
            elif st - self._low_light_since >= cfg.low_light_hold_s:
                self._throttled(st, "low_light", cfg.low_light_interval_s,
                                "环境光线偏暗（亮度 %.0f/255），注意护眼" % fa.brightness, "warn")
        else:
            self._low_light_since = None

        # 低头（颈椎/视力保护）
        if fa.pitch < -cfg.head_down_deg:
            if self._head_down_since is None:
                self._head_down_since = st
            elif st - self._head_down_since >= cfg.head_down_hold_s:
                self._throttled(st, "head_down", cfg.posture_interval_s,
                                "低头角度较大（俯仰 %.0f°），注意颈椎与视力保护" % fa.pitch, "warn")
        else:
            self._head_down_since = None

        # 疑似使用手机（启发式）：深度低头 + 键鼠无输入 + 前台非学习应用。
        # FaceMesh 看不到手/手机，本提示供自律参考（看纸质材料也会命中）
        if (fa.pitch < -cfg.phone_suspect_deg and fa.input_rate < 8
                and (self.desktop or {}).get("category") != "study"):
            if self._phone_since is None:
                self._phone_since = st
            elif st - self._phone_since >= cfg.phone_suspect_hold_s:
                self._throttled(st, "phone_suspect", cfg.phone_suspect_interval_s,
                                "疑似低头使用手机（长时间低头且无键鼠操作），建议放下手机专注学习",
                                "warn")
        else:
            self._phone_since = None

        # 手部靠近面部（托腮/玩手机；MediaPipe Pose 姿态维度，v1.7.0）
        if (getattr(fa, "pose_ok", False)
                and getattr(fa, "hand_face", 0.0) >= cfg.hand_face_alert):
            if self._hand_since is None:
                self._hand_since = st
            elif st - self._hand_since >= cfg.hand_face_hold_s:
                self._throttled(st, "hand_face", cfg.hand_face_interval_s,
                                "检测到手部靠近面部（疑似托腮/玩手机），建议保持端正坐姿",
                                "info")
        else:
            self._hand_since = None

        # 躯干倾斜（转身/侧趴；姿态维度）
        if (getattr(fa, "pose_ok", False)
                and abs(getattr(fa, "torso_tilt", 0.0)) >= cfg.slouch_deg):
            if self._slouch_since is None:
                self._slouch_since = st
            elif st - self._slouch_since >= cfg.slouch_hold_s:
                self._throttled(st, "slouch", cfg.slouch_interval_s,
                                "身体倾斜明显（躯干 %.0f°），建议转回正对屏幕的坐姿"
                                % abs(fa.torso_tilt), "info")
        else:
            self._slouch_since = None

        # 头部倾斜
        if abs(fa.roll) > cfg.tilt_deg:
            if self._tilt_since is None:
                self._tilt_since = st
            elif st - self._tilt_since >= cfg.tilt_hold_s:
                self._throttled(st, "tilt", cfg.posture_interval_s,
                                "头部倾斜明显（侧倾 %.0f°），建议端正坐姿" % fa.roll, "info")
        else:
            self._tilt_since = None

        # 久坐提醒
        self._sedentary_acc += dtf
        if self._sedentary_acc >= cfg.sedentary_interval_s:
            self._sedentary_acc -= cfg.sedentary_interval_s
            self._push_event(st, "sedentary",
                             "已连续学习 %.0f 分钟，建议起身活动 2-3 分钟" %
                             (cfg.sedentary_interval_s / 60.0), "info")

    def _make_record(self, fa, st):
        return {
            "t": round(st, 2),
            "score": fa.score,
            "state": fa.state,
            "yaw": round(fa.yaw, 2), "pitch": round(fa.pitch, 2), "roll": round(fa.roll, 2),
            "gaze_h": round(fa.gaze_h, 4), "gaze_v": round(fa.gaze_v, 4),
            "combined_h": round(fa.combined_h, 2), "combined_v": round(fa.combined_v, 2),
            "ear": round(fa.ear, 4), "perclos": round(fa.perclos, 4),
            "blink_rate": round(fa.blink_rate, 1), "mar": round(fa.mar, 4),
            "fidget": round(fa.fidget, 3), "closeness": round(fa.closeness, 3),
            "yawning": bool(getattr(fa, "yawning", False)),
            "present": fa.present,
            "phase": getattr(fa, "phase", "focus"),
            "brightness": round(getattr(fa, "brightness", 0.0), 1),
            "extra_faces": int(getattr(fa, "extra_faces", 0)),
            "confusion": round(getattr(fa, "confusion", 0.0), 3),
            "boredom": round(getattr(fa, "boredom", 0.0), 3),
            "smile": round(getattr(fa, "smile", 0.0), 3),
            "expression": getattr(fa, "expression", "neutral"),
            "input_rate": round(getattr(fa, "input_rate", 0.0), 1),
            "hand_face": round(getattr(fa, "hand_face", 0.0), 3),
            "torso_tilt": round(getattr(fa, "torso_tilt", 1), 1),
            "risk": round(float((self.forecast or {}).get("risk") or 0.0), 3),
            "app": (self.desktop or {}).get("app", ""),
            "app_category": (self.desktop or {}).get("category", ""),
            "components": dict(fa.components),
        }

    # ------------------------------------------------------------------
    def _emit_state_event(self, st, old, new):
        etype_map = {
            "focused": "focused_enter", "distracted": "distracted_enter",
            "fatigued": "fatigued_enter", "away": "away_enter", "normal": "normal_enter",
        }
        msg_map = {
            "focused": "进入专注状态",
            "distracted": "注意力开始分散（视线/头部偏离屏幕）",
            "fatigued": "检测到疲劳迹象（闭眼比例升高）",
            "away": "离开画面",
            "normal": "状态转为一般",
        }
        level_map = {"focused": "ok", "distracted": "warn", "fatigued": "alert",
                     "away": "info", "normal": "info"}
        if new in msg_map:
            self._push_event(st, etype_map[new], msg_map[new], level_map[new])

    def _push_event(self, st, etype, msg, level):
        ev = {"t": round(st, 1), "etype": etype, "msg": msg, "level": level}
        # 持锁写入并广播：订阅/退订会改动 _event_queues，无锁迭代可能跨队列跳过（RLock 可重入）
        with self._lock:
            self.events.append(ev)
            self.new_events.append(ev)
            for q in self._event_queues:
                q.append(ev)

    def _throttled(self, st, etype, interval, msg, level):
        last = self._last_frames.get(etype, -1e9)
        if st - last >= interval:
            self._last_frames[etype] = st
            self._push_event(st, etype, msg, level)

    def subscribe_events(self):
        """注册一个 WS 连接专属事件队列：多端同开时各自收全量事件，互不抢消息。"""
        q = deque(maxlen=200)
        with self._lock:
            self._event_queues.append(q)
        return q

    def unsubscribe_events(self, q):
        """按对象身份移除（deque 按值相等，list.remove 可能误删其他连接的空队列）。"""
        with self._lock:
            for i, item in enumerate(self._event_queues):
                if item is q:
                    del self._event_queues[i]
                    break

    def drain_events(self):
        with self._lock:
            evs, self.new_events = self.new_events, []
        return evs

    # ------------------------------------------------------------------
    def _goal_snapshot(self):
        if not self.goal:
            return None
        target = max(1e-6, self.goal["target_s"])
        return {
            "target_s": self.goal["target_s"],
            "target_score": self.goal["target_score"],
            "study_time": round(self.study_time, 1),
            "progress": round(min(1.0, self.study_time / target), 3),
            "reached": self.goal_reached,
        }

    def snapshot(self):
        """构建 WebSocket 推送快照（全程持锁，字段取自同一时刻的一致视图）。"""
        fa = self.fa_latest
        with self._lock:
            active = self.active
            sid = self.session_id
            elapsed = 0.0
            if active and self.start_clock is not None and fa is not None:
                elapsed = max(0.0, fa.ts - self.start_clock)
            n_records = len(self.records)
            score = self.scorer.score if fa is None else fa.score
            state = self.scorer.state if fa is None else fa.state
            snap = {
                "type": "metrics",
                "t": round(elapsed, 1),
                "session_active": active,
                "session_id": sid,
                "records": n_records,
                "fps": round(self.fps, 1),
                "score": round(score, 1),
                "state": state,
                "state_label": STATE_LABELS.get(state, state),
                "present": bool(fa.present) if fa else False,
                "pomodoro": self.pomodoro.snapshot(),
                "goal": self._goal_snapshot(),
                "focus_streak": round(self.focus_streak, 1),
                "study_time": round(self.study_time, 1),
                "fun_time": round(self.fun_time, 1),
                "forecast": self.forecast,
                "input": {"rate": round(self._input_rate, 1)},
                "forced": (self._force or {}).get("kind") if (
                    self._force and fa is not None and fa.ts <= self._force["until"]) else None,
            }
            d = self.desktop
            snap["desktop"] = {
                "title": (d.get("title") or "")[:60] if d else "",
                "app": d.get("app", "") if d else "",
                "category": d.get("category", "unknown") if d else "unknown",
                "idle_s": d.get("idle_s", 0.0) if d else 0.0,
            } if d else None
        if fa is not None:
            snap.update({
                "gaze": {
                    "h": round(fa.gaze_h, 4), "v": round(fa.gaze_v, 4),
                    "eye_h": round(fa.eye_h_deg, 1), "eye_v": round(fa.eye_v_deg, 1),
                    "combined_h": round(fa.combined_h, 1), "combined_v": round(fa.combined_v, 1),
                    "zone": fa.gaze_zone,
                    "zone_label": GAZE_ZONE_LABELS.get(fa.gaze_zone, fa.gaze_zone),
                },
                "head": {"yaw": round(fa.yaw, 1), "pitch": round(fa.pitch, 1),
                         "roll": round(fa.roll, 1)},
                "eye": {"ear": round(fa.ear, 3), "closed": fa.eye_closed,
                        "blink_rate": round(fa.blink_rate, 1), "perclos": round(fa.perclos, 3),
                        "blink_total": fa.blink_total},
                "behavior": {"mar": round(fa.mar, 3), "yawning": fa.yawning,
                             "fidget": round(fa.fidget, 3), "closeness": round(fa.closeness, 3)},
                "env": {"brightness": round(getattr(fa, "brightness", 0.0), 1),
                        "extra_faces": int(getattr(fa, "extra_faces", 0))},
                "expression": {
                    "confusion": round(getattr(fa, "confusion", 0.0), 3),
                    "boredom": round(getattr(fa, "boredom", 0.0), 3),
                    "smile": round(getattr(fa, "smile", 0.0), 3),
                    "label": getattr(fa, "expression", "neutral"),
                    "label_cn": EXPRESSION_LABELS.get(
                        getattr(fa, "expression", "neutral"), "中性"),
                },
                "components": dict(fa.components),
            })
        else:
            snap.update({"gaze": {}, "head": {}, "eye": {}, "behavior": {},
                         "env": {"brightness": None, "extra_faces": 0},
                         "expression": {"confusion": 0.0, "boredom": 0.0, "smile": 0.0,
                                        "label": "neutral", "label_cn": "中性"},
                         "components": {}})
        return snap
