"""注意力融合评分与学习状态机。

融合六个维度（各 0~1，加权求和 *100）：
  gaze       视线聚焦：综合注视方向偏离屏幕中心的程度
  head       头部朝向：偏航/俯仰偏离正视的程度
  stability  姿态稳定：小动作（头部姿态波动）越低越稳定
  alertness  清醒度：PERCLOS 与哈欠频率的疲劳反向指标
  engagement 键鼠活跃度：键盘鼠标输入频率（真正的多模态融合，仅计数）
  expression 表情状态：困惑/无聊/愉悦（blendshapes 情绪维度）

状态机（带滞回与最短驻留，避免抖动）：
  away 离开 > fatigued 疲劳 > distracted 分心 > focused 专注 > normal 一般
"""
import math

from config import STATE_LABELS


def _clamp(x, lo=0.0, hi=1.0):
    # 三元夹取对 NaN 全部为 False，会原样返回 nan 并污染 EMA（不可逆）；
    # 先判有限性，非法帧信号回落下限而非把整个评分链带成 nan。
    if x != x or x in (float("inf"), float("-inf")):
        return lo
    return lo if x < lo else (hi if x > hi else x)


class AttentionScorer:
    def __init__(self, cfg, start_ts=None):
        self.cfg = cfg
        self.score = 70.0
        self.state = "normal"
        self.last_switch_ts = start_ts if start_ts is not None else 0.0
        self.last_ts = None
        self.components = {"gaze": 0.7, "head": 0.7, "stability": 0.7,
                           "alertness": 0.7, "engagement": 0.7, "expression": 0.7,
                           "posture": 0.7}
        self._cond_since = {}          # 状态条件计时
        self._closed_since = None      # 长闭眼计时（帧级信号）
        self.yawn_recent = []          # 近 5 分钟（300s）哈欠时间戳
        self.absent_since = None

    # ------------------------------------------------------------------
    def update(self, fa, ts):
        """输入 FrameAnalysis（需已含原始信号），回填 score/state/components。

        返回 (state_changed, new_state, old_state)。
        """
        cfg = self.cfg
        if self.last_ts is None:
            dt = 1.0 / 15.0
        else:
            dt = max(0.01, min(1.0, ts - self.last_ts))
        self.last_ts = ts

        # ---- 组件得分 ----
        if fa.present:
            gh = _clamp(abs(fa.combined_h) / max(1e-6, cfg.gaze_h_limit_deg))
            # 阅读姿态识别：向下看（看资料/记笔记）给予 gaze_down_free_deg 的免罚区，
            # 向上/水平偏离则按正常角度惩罚
            cv_ = fa.combined_v
            if cv_ >= 0:
                gv_raw = abs(cv_)
            else:
                gv_raw = max(0.0, abs(cv_) - cfg.gaze_down_free_deg)
            gv = _clamp(gv_raw / max(1e-6, getattr(cfg, "gaze_v_limit_deg", 38.0)))
            # 偏离惩罚曲线：指数 >1 时对小偏差更宽容，远离屏幕仍重罚
            gh = gh ** cfg.gaze_dev_exp
            gv = gv ** cfg.gaze_dev_exp
            gaze_comp = 1.0 - _clamp(0.72 * gh + 0.28 * gv)
            yaw_d = _clamp(abs(fa.yaw) / max(1e-6, cfg.head_yaw_free_deg)) ** cfg.head_dev_exp
            pitch_d = _clamp(abs(fa.pitch) / max(1e-6, cfg.head_pitch_free_deg)) ** cfg.head_dev_exp
            head_comp = 1.0 - _clamp(0.6 * yaw_d + 0.4 * pitch_d)
            stab_comp = 1.0 - _clamp(fa.fidget) ** cfg.fidget_exp
            if fa.yawning:
                self.yawn_recent.append(ts)
            while self.yawn_recent and ts - self.yawn_recent[0] > 300.0:
                self.yawn_recent.pop(0)
            yawn_factor = _clamp(len(self.yawn_recent) / 3.0)
            alert_comp = 1.0 - _clamp(fa.perclos / (cfg.perclos_fatigue * 1.6))
            alert_comp *= (1.0 - 0.35 * yawn_factor)
            if fa.eye_closed:
                if self._closed_since is None:
                    self._closed_since = ts
                closed_dur = ts - self._closed_since
                if closed_dur > 1.0:
                    alert_comp *= _clamp(1.0 - (closed_dur - 1.0) / 3.0, 0.15, 1.0)
            else:
                self._closed_since = None

            # 键鼠活跃度：无数据（非 Windows 等）时取中性值，不误伤
            rate = getattr(fa, "input_rate", None)
            if rate is None or rate <= 0:
                eng_comp = 0.55
            else:
                eng_comp = _clamp(0.20 + 0.80 * rate / max(1e-6, cfg.input_rate_full))
            # 表情状态：困惑/无聊轻微降权，微笑小幅加成（可解释、幅度可控）
            expr_comp = _clamp(1.0 - 0.70 * getattr(fa, "confusion", 0.0)
                               - 0.45 * getattr(fa, "boredom", 0.0)
                               + 0.12 * getattr(fa, "smile", 0.0), 0.05, 1.0)
            # 身体姿态（v1.7.0 第 7 维）：手靠近面部（托腮/玩手机）与躯干倾斜扣分；
            # Pose 关闭/不可用时取中性值，不误伤
            if getattr(fa, "pose_ok", False):
                hand = _clamp(getattr(fa, "hand_face", 0.0))
                tilt = _clamp(abs(getattr(fa, "torso_tilt", 0.0))
                              / max(1e-6, getattr(cfg, "torso_tilt_limit_deg", 30.0)))
                posture_comp = _clamp(1.0 - 0.62 * hand ** 1.1 - 0.38 * tilt ** 1.2)
            else:
                posture_comp = 0.7

            weighted = (
                cfg.w_gaze * gaze_comp
                + cfg.w_head * head_comp
                + cfg.w_stability * stab_comp
                + cfg.w_alertness * alert_comp
                + cfg.w_engagement * eng_comp
                + cfg.w_expression * expr_comp
                + getattr(cfg, "w_posture", 0.10) * posture_comp
            )
            # 视线门控：视线严重偏离时，其他维度得分不能独立撑起高分
            gate = cfg.gate_base + (1.0 - cfg.gate_base) * gaze_comp
            raw = 100.0 * weighted * gate
            # 他人干扰：画面出现第二张人脸时注意力打折
            if getattr(fa, "extra_faces", 0) > 0:
                raw *= cfg.extra_face_penalty
            # 疲劳封顶（软化）：轻度自然眨眼不压分，PERCLOS 接近疲劳阈值才显著封顶
            if fa.perclos > cfg.perclos_soft:
                span = max(1e-6, cfg.perclos_fatigue - cfg.perclos_soft)
                cap = 100.0 - cfg.fatigue_cap_drop * _clamp((fa.perclos - cfg.perclos_soft) / span)
                raw = min(raw, cap)
            if self._closed_since is not None and (ts - self._closed_since) > 1.0:
                raw = min(raw, 35.0)
            self.components = {
                "gaze": round(gaze_comp, 3),
                "head": round(head_comp, 3),
                "stability": round(stab_comp, 3),
                "alertness": round(alert_comp, 3),
                "engagement": round(eng_comp, 3),
                "expression": round(expr_comp, 3),
                "posture": round(posture_comp, 3),
            }
            self.absent_since = None
        else:
            if self.absent_since is None:
                self.absent_since = ts
            raw = 0.0
            self.components = {"gaze": 0.0, "head": 0.0, "stability": 0.0,
                               "alertness": 0.0, "engagement": 0.0, "expression": 0.0,
                               "posture": 0.0}

        # ---- 平滑（不对称 EMA：升分快、降分慢）----
        # 上升侧用更短的时间常数（ema_tau_up_s）：回到屏幕/专注时分数更快跟手；
        # 下降侧保持原常数：分心/疲劳仍平滑回落，避免瞬时抖动误判
        tau = getattr(cfg, "ema_tau_up_s", cfg.ema_tau_s) if raw > self.score else cfg.ema_tau_s
        alpha = 1.0 - math.exp(-dt / max(0.05, tau))
        self.score += alpha * (raw - self.score)
        self.score = _clamp(self.score, 0.0, 100.0)

        # ---- 状态机 ----
        absent_dur = (ts - self.absent_since) if self.absent_since is not None else 0.0
        # 疲劳滞回：进入用 perclos_fatigue，已处于疲劳时用更低的解除阈值
        # perclos_fatigue_exit，避免 PERCLOS 在阈值附近漂移导致状态反复翻转
        fatigue_exit_thr = getattr(cfg, "perclos_fatigue_exit", None)
        fatigue_thr = fatigue_exit_thr if (fatigue_exit_thr and self.state == "fatigued") \
            else cfg.perclos_fatigue
        conditions = {
            "away": fa.present is False and absent_dur >= cfg.away_hold_s,
            "fatigued": fa.present and (
                fa.perclos >= fatigue_thr
                or (self._closed_since is not None and (ts - self._closed_since) > 2.0)
            ),
            "distracted": fa.present and self.score < cfg.score_distracted,
            "focused": fa.present and self.score >= cfg.score_focused,
        }
        holds = {
            "away": 0.0,  # absent_dur 已计入
            "fatigued": cfg.fatigue_hold_s,
            "distracted": cfg.distracted_hold_s,
            "focused": cfg.focused_hold_s,
        }
        for name, active in conditions.items():
            if active:
                if name not in self._cond_since:
                    self._cond_since[name] = ts
            else:
                self._cond_since.pop(name, None)

        candidate = "normal"
        for name in ("away", "fatigued", "distracted", "focused"):
            since = self._cond_since.get(name)
            if since is not None and (ts - since) >= holds[name]:
                candidate = name
                break

        old_state = self.state
        changed = False
        if candidate != self.state and ts - self.last_switch_ts >= cfg.state_min_dwell_s:
            self.state = candidate
            self.last_switch_ts = ts
            changed = True

        fa.score = round(self.score, 1)
        fa.state = self.state
        fa.components = dict(self.components)
        return changed, self.state, old_state

    @property
    def state_label(self):
        return STATE_LABELS.get(self.state, self.state)
