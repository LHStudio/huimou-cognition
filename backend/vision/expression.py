"""表情 / 情绪分析：困惑、无聊、愉悦。

主路径：MediaPipe FaceLandmarker 的 52 路 blendshapes（面部动作单元），
        按权重合成"困惑（皱眉+眯眼+抿嘴）/ 无聊（嘴角下垂+目光下移）/ 愉悦（微笑）"，
        再经 EMA 平滑，输出可解释的情绪维度，供注意力融合与报告使用。
回退路径：旧版 Solutions API 无 blendshapes 时，用关键点几何近似
        （眉下压距离 / 嘴角抬起量），保证任何环境下都有表情信号。

自训练分类头（v1.4 新增，backend/vision/expression_head.py）：
        规则公式是第一版（可解释但阈值固定），分类头在其之上做增量学习——
        ① 冷启动：按规则公式蒸馏出带标签样本，先验知识注入；
        ② 在线采样：摄像头模式下把高置信帧写入样本库（src="rule"）；
        ③ 人工标注：用户可在界面上标注"我现在是困惑/无聊/愉悦"（src="human"，权重 3）；
        ④ 训练：蒸馏 + 规则 + 人工样本合并训练一个小 MLP，输出 5 类概率与混淆矩阵；
        ⑤ 推理：分类头与规则结果各占 50% 融合，head 缺失或异常时静默回退纯规则。
"""
import json
import math
import time

from backend.vision import expression_head as head_mod

# 关键点（478 点网格）
BROW_LEFT_LOW = 107      # 左眉下缘
BROW_RIGHT_LOW = 336     # 右眉下缘
EYE_LEFT_TOP = 159       # 左眼上眼睑
EYE_RIGHT_TOP = 386      # 右眼上眼睑
MOUTH_LEFT = 61          # 左嘴角
MOUTH_RIGHT = 291        # 右嘴角
MOUTH_TOP = 13
MOUTH_BOTTOM = 14

EXPRESSION_LABELS = {
    "neutral": "中性",
    "thinking": "思索",
    "confused": "困惑",
    "bored": "无聊",
    "happy": "愉悦",
}


def _clamp(x, lo=0.0, hi=1.0):
    return lo if x < lo else (hi if x > hi else x)


class ExpressionAnalyzer:
    """blendshapes / 关键点 -> 平滑后的表情维度。"""

    def __init__(self, cfg):
        self.cfg = cfg
        self.confusion = 0.0
        self.boredom = 0.0
        self.smile = 0.0
        self.label = "neutral"
        self._last_ts = None
        # ---- 自训练分类头 ----
        self.head = None            # 已训练的小型分类头（ExpressionHead 实例）
        self.head_store = None      # 在线样本库（SampleStore）
        self._head_loaded = False
        self._last_feat = None      # 最近一帧的 12 维特征（人工标注用）
        self._last_feat_ts = None  # 与最近特征对应的 pipeline 单调时钟时间
        self._last_sample_ts = 0.0  # 上次采样时刻（节流用）

    # ------------------------------------------------------------------
    # 分类头：懒加载 / 重载 / 状态
    # ------------------------------------------------------------------
    def _ensure_head(self):
        """首次使用时加载分类头与样本库（文件缺失或损坏则保持 None，行为退回纯规则）。"""
        if self._head_loaded:
            return
        self._head_loaded = True
        if not getattr(self.cfg, "expression_head_enabled", True):
            return
        try:
            with open(head_mod.HEAD_PATH, encoding="utf-8") as f:
                self.head = head_mod.ExpressionHead.from_json(json.load(f))
        except Exception:
            self.head = None
        try:
            self.head_store = head_mod.SampleStore()
        except Exception:
            self.head_store = None

    def reload_head(self):
        """重新加载分类头（训练完成后调用）。"""
        self._head_loaded = False
        self._ensure_head()
        return self.head is not None

    def head_status(self):
        """分类头状态：{enabled, ready, source, samples, human, val_acc, per_class, confusion}"""
        self._ensure_head()
        st = {
            "enabled": bool(getattr(self.cfg, "expression_head_enabled", True)),
            "ready": self.head is not None,
            "source": "",
            "samples": 0,
            "human": 0,
            "by_label": {},
            "human_by_label": {},
            "val_acc": None,
            "balanced_acc": None,
            "macro_f1": None,
            "majority_baseline": None,
            "real_eval": None,
            "distill_eval": None,
            "human_eval": None,
            "public_eval": None,
            "public_samples": 0,
            "public_train_clips": 0,
            "public_dataset": "",
            "rule_dropped": 0,
            "rule_cap_per_class": None,
            "epochs": None,
            "per_class": {},
            "trained_at": None,
            "confusion": None,
        }
        if self.head_store is not None:
            try:
                s = self.head_store.stats()
                st["samples"] = s.get("total", 0)
                st["human"] = s.get("human", 0)
                st["by_label"] = s.get("by_label", {})
                st["human_by_label"] = s.get("human_by_label", {})
            except Exception:
                pass
        if self.head is not None:
            m = self.head.meta or {}
            st["source"] = m.get("source", "")
            st["val_acc"] = m.get("val_acc")
            st["balanced_acc"] = m.get("balanced_acc")
            st["macro_f1"] = m.get("macro_f1")
            st["majority_baseline"] = m.get("majority_baseline")
            st["real_eval"] = m.get("real_eval")
            st["distill_eval"] = m.get("distill_eval")
            st["human_eval"] = m.get("human_eval")
            st["public_eval"] = m.get("public_eval")
            st["public_samples"] = m.get("public_samples") or 0
            st["public_train_clips"] = m.get("public_train_clips") or 0
            st["public_dataset"] = m.get("public_dataset") or ""
            st["rule_dropped"] = m.get("rule_dropped") or 0
            st["rule_cap_per_class"] = m.get("rule_cap_per_class")
            st["epochs"] = m.get("epochs")
            st["per_class"] = m.get("per_class") or {}
            st["trained_at"] = m.get("trained_at")
            st["confusion"] = m.get("confusion")
            st["labels"] = list(head_mod.LABELS)
        return st

    # ------------------------------------------------------------------
    @staticmethod
    def from_blendshapes(bs):
        """blendshapes dict（category_name -> score）-> (confusion, boredom, smile)。"""
        g = lambda k, d=0.0: float(bs.get(k, d))  # noqa: E731
        brow = 0.5 * (g("browDownLeft") + g("browDownRight"))
        squint = 0.5 * (g("eyeSquintLeft") + g("eyeSquintRight"))
        frown = 0.5 * (g("mouthFrownLeft") + g("mouthFrownRight"))
        press = 0.5 * (g("mouthPressLeft") + g("mouthPressRight"))
        look_down = 0.5 * (g("eyeLookDownLeft") + g("eyeLookDownRight"))
        smile = 0.5 * (g("mouthSmileLeft") + g("mouthSmileRight"))
        confusion = _clamp(0.50 * brow + 0.30 * squint + 0.20 * press)
        boredom = _clamp(0.45 * frown + 0.25 * press + 0.18 * look_down + 0.12 * brow)
        return confusion, boredom, _clamp(smile)

    @staticmethod
    def from_landmarks(pts, face_h):
        """无 blendshapes 时的关键点几何近似。"""
        if face_h is None or face_h < 10.0:
            return 0.0, 0.0, 0.0
        brow_y = (float(pts[BROW_LEFT_LOW, 1]) + float(pts[BROW_RIGHT_LOW, 1])) / 2.0
        eye_y = (float(pts[EYE_LEFT_TOP, 1]) + float(pts[EYE_RIGHT_TOP, 1])) / 2.0
        gap = (eye_y - brow_y) / face_h          # 眉-眼距离比
        furrow = _clamp((0.105 - gap) / 0.045)   # 眉越压低越"困惑"
        mouth_c = (float(pts[MOUTH_TOP, 1]) + float(pts[MOUTH_BOTTOM, 1])) / 2.0
        corners = (float(pts[MOUTH_LEFT, 1]) + float(pts[MOUTH_RIGHT, 1])) / 2.0
        up = (mouth_c - corners) / face_h        # 嘴角相对唇中高度
        smile = _clamp(up / 0.018)
        frown = _clamp(-up / 0.018)
        confusion = furrow
        boredom = _clamp(0.85 * frown)
        return confusion, boredom, smile

    # ------------------------------------------------------------------
    def update(self, ts, blendshapes=None, pts=None, face_h=None):
        """返回 (confusion, boredom, smile, label)；内部做 EMA 平滑。"""
        if blendshapes:
            raw = self.from_blendshapes(blendshapes)
        elif pts is not None:
            raw = self.from_landmarks(pts, face_h)
        else:
            return self.confusion, self.boredom, self.smile, self.label

        if self._last_ts is None:
            dt = 0.1
        else:
            dt = max(0.01, min(2.0, ts - self._last_ts))
        self._last_ts = ts
        alpha = 1.0 - math.exp(-dt / max(0.2, self.cfg.expression_ema_tau_s))
        self.confusion += alpha * (raw[0] - self.confusion)
        self.boredom += alpha * (raw[1] - self.boredom)
        self.smile += alpha * (raw[2] - self.smile)
        # 分类头融合：规则结果与自训练分类头各占 50%（head 缺失时保持纯规则）
        if blendshapes:
            self._fuse_head(blendshapes, ts=ts)
        self.label = self._label()
        return self.confusion, self.boredom, self.smile, self.label

    # ------------------------------------------------------------------
    def _fuse_head(self, bs, ts=None):
        """把分类头输出与规则结果各 50% 融合；任何异常静默回退。"""
        try:
            feat = head_mod.extract_features(bs)
        except Exception:
            return
        self._last_feat = feat
        self._last_feat_ts = float(ts) if ts is not None else None
        self._ensure_head()
        if self.head is None:
            return
        try:
            hc, hb, hs = self.head.scores(feat)
        except Exception:
            return
        self.confusion = 0.5 * self.confusion + 0.5 * hc
        self.boredom = 0.5 * self.boredom + 0.5 * hb
        self.smile = 0.5 * self.smile + 0.5 * hs

    # ------------------------------------------------------------------
    def log_sample(self, ts, blendshapes):
        """在线采样：高置信帧写入样本库（供分类头增量训练）。

        过滤规则：三个系数最大者 ≥0.5（明显表情）或三者均 <0.18（明显中性）；
        采样节流 0.5 秒，避免写盘过频。返回是否写入。
        """
        if not getattr(self.cfg, "expression_head_enabled", True) or not blendshapes:
            return False
        if self._last_sample_ts and (ts - self._last_sample_ts) < 0.5:
            return False
        try:
            c, b, s = self.from_blendshapes(blendshapes)
        except Exception:
            return False
        mx = max(c, b, s)
        if not (mx >= 0.5 or mx < 0.18):
            return False
        self._ensure_head()
        if self.head_store is None:
            return False
        try:
            feat = head_mod.extract_features(blendshapes)
            label = head_mod.label_from_scores(c, b, s)
            self.head_store.append(feat, label, 1.0, "rule", int(ts))
            self._last_sample_ts = ts
            return True
        except Exception:
            return False

    # ------------------------------------------------------------------
    def log_human_label(self, label, features=None):
        """人工标注：把指定帧（或最近一帧）特征写入样本库（权重 3）。"""
        if label not in head_mod.LABELS:
            raise ValueError("非法表情标签: %r（可选: %s）"
                             % (label, "/".join(head_mod.LABELS)))
        self._ensure_head()
        source = features if features is not None else self._last_feat
        if self.head_store is None or not source:
            return False
        try:
            feat = [float(v) for v in source]
            if (len(feat) != len(head_mod.FEATURE_KEYS)
                    or not all(math.isfinite(v) and 0.0 <= v <= 1.0 for v in feat)):
                return False
            self.head_store.append(feat, label, 3.0, "human", int(time.time()))
            return True
        except Exception:
            return False

    def _label(self):
        c, b, s = self.confusion, self.boredom, self.smile
        if c >= 0.45 and c >= b:
            return "confused"
        if b >= 0.45:
            return "bored"
        if s >= 0.40:
            return "happy"
        if c >= 0.22:
            return "thinking"
        return "neutral"

    def reset(self):
        self.confusion = 0.0
        self.boredom = 0.0
        self.smile = 0.0
        self.label = "neutral"
        self._last_ts = None
