# -*- coding: utf-8 -*-
"""单帧分析器：编排 Face Mesh -> 头部姿态 / 视线 / 眨眼 / 行为 -> FrameAnalysis。

同时负责在线校准（采集基线）与基线自动加载。所有计算均为帧级，
时序融合与状态判定在 backend/attention 中完成。
"""
import json
import statistics
import time

import config as app_config
from backend.vision import face_mesh, head_pose, gaze, blink, behavior
from backend.vision.expression import ExpressionAnalyzer
from backend.vision.types import FrameAnalysis


class Analyzer:
    def __init__(self, cfg):
        self.cfg = cfg
        self.mesh = face_mesh.FaceMeshProcessor()
        self.pose = head_pose.HeadPoseEstimator(cfg)
        self.blinks = blink.BlinkDetector(cfg)
        self.yawns = blink.YawnDetector(cfg)
        self.fidget = behavior.FidgetTracker(cfg)
        self.expr = ExpressionAnalyzer(cfg)
        # 身体姿态（v1.7.0 第 7 维，主脸单人）：模型缺失/关闭时为 None，评分取中性值
        self.body_pose = None
        if getattr(cfg, "pose_enabled", True):
            try:
                from backend.vision import pose as pose_mod
                proc = pose_mod.PoseProcessor()
                if proc.available:
                    self.body_pose = proc
            except Exception:
                self.body_pose = None

        self.baseline = self._load_baseline()
        self.baseline = self.baseline or {}   # 空 dict = 未校准
        self.last_hv = (0.0, 0.0)
        self._extra_track = []   # 他人脸有状态分析器（按质心就近匹配，含头姿/表情）

        # 主脸身份追踪：多人同框时按质心+尺寸给每张脸稳定的 track id，
        # 校准成功后锁定学习者身份（并持久化位置提示），主脸不再来回切换
        self._tracks = {}          # track_id -> {cx, cy, size, last_ts}（归一化）
        self._next_track_id = 1
        self.primary_id = None     # 校准锁定的学习者 track id
        self._subject_hint = (self.baseline.get("subject") or None)   # 位置/尺寸提示
        self._main_info = None     # (track_id, cx, cy, size) 最近一帧主脸信息

        # 校准状态
        self.calib_active = False
        self.calib_end = 0.0
        self.calib_auto = False
        self.calib_samples = []
        self.calib_just_finished = False
        self.calib_failed = False       # 上一次校准因缺少人脸样本而失败
        self.calib_fail_reason = ""
        self.ear_samples = []

        # 无人脸计时
        self.absent_since = None
        self._frame_count = 0
        self._auto_calib_retry_at = 0.0   # 自动校准失败后的重试时刻（ts 时钟）

    # ------------------------------------------------------------------
    def _load_baseline(self):
        try:
            with open(app_config.CALIBRATION_PATH, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return None

    def _save_baseline(self):
        try:
            with open(app_config.CALIBRATION_PATH, "w", encoding="utf-8") as f:
                json.dump(self.baseline, f, ensure_ascii=False, indent=2)
        except Exception:
            pass

    # ------------------------------------------------------------------
    def begin_calibration(self, ts=None, auto=False):
        ts = time.monotonic() if ts is None else ts
        self.calib_active = True
        self.calib_auto = auto
        self.calib_end = ts + self.cfg.calibration_duration_s
        self.calib_samples = []
        self.calib_just_finished = False
        self.calib_failed = False
        self.calib_fail_reason = ""

    def calibration_status(self, ts=None):
        ts = time.monotonic() if ts is None else ts
        remaining = 0.0
        if self.calib_active:
            remaining = max(0.0, self.calib_end - ts)
        return {
            "active": self.calib_active,
            "remaining": round(remaining, 1),
            "samples": len(self.calib_samples),
            "failed": self.calib_failed,
            "fail_reason": self.calib_fail_reason,
            "calibrated": bool(self.baseline),
            "source": self.baseline.get("source") if self.baseline else None,
        }

    def reset_calibration(self):
        self.baseline = {}
        self.calib_active = False
        self.calib_samples = []
        self._auto_calib_retry_at = 0.0   # 重置后允许自动校准重新开始
        self.primary_id = None            # 身份锁随基线一起清除
        self._subject_hint = None
        try:
            app_config.CALIBRATION_PATH.unlink(missing_ok=True)
        except Exception:
            pass

    def _finish_calibration(self):
        s = self.calib_samples
        if len(s) >= 5:
            med = lambda key: statistics.median([x[key] for x in s])  # noqa: E731
            self.baseline = {
                "gaze_h0": round(med("gaze_h"), 4),
                "gaze_v0": round(med("gaze_v"), 4),
                "yaw0": round(med("yaw"), 2),
                "pitch0": round(med("pitch"), 2),
                "ear_open": round(med("ear"), 4),
                "face_h0": round(med("face_h"), 2),
                "source": "manual" if not self.calib_auto else "auto",
                "updated_at": int(time.time()),
            }
            # 校准完成即锁定学习者身份：记住这张脸的位置/体型提示，
            # 之后多人同框、遮挡后重现都能优先认出「正在学习的人」
            main_info = getattr(self, "_main_info", None)
            if main_info is not None:
                _tid, cx, cy, sz = main_info
                self.primary_id = _tid
                self._subject_hint = {"cx": round(cx, 3), "cy": round(cy, 3),
                                      "size": round(sz, 3)}
                self.baseline["subject"] = self._subject_hint
            self._save_baseline()
            self.calib_failed = False
        else:
            # 样本不足：手动校准明确反馈失败；自动校准记录原因并安排稍后重试
            self.calib_failed = True
            if self.calib_auto:
                self.calib_fail_reason = (
                    "自动校准样本不足（当前 %d 个），稍后自动重试；请正对摄像头、保持光线充足" % len(s))
            else:
                self.calib_fail_reason = (
                    "未采集到人脸样本（当前 %d 个），请正对摄像头、保证光线充足后重试" % len(s)
                    if len(s) == 0 else
                    "有效样本不足（当前 %d 个，需至少 5 个），请保持坐姿稳定正对屏幕重试" % len(s))
        self.calib_active = False
        self.calib_just_finished = True

    # ------------------------------------------------------------------
    # 主脸身份追踪（多人同框时锁定「正在学习的人」）
    # ------------------------------------------------------------------
    def _match_tracks(self, infos, ts):
        """把本帧人脸匹配到稳定 track id（质心 + 尺寸就近，贪心）。

        infos: [(orig_idx, cx, cy, size)]（归一化坐标）；返回与 infos 等长的 id 列表。
        """
        pairs = []
        for k, (_i, cx, cy, sz) in enumerate(infos):
            for tid, t in self._tracks.items():
                d = (abs(cx - t["cx"]) + abs(cy - t["cy"])
                     + 2.0 * abs(sz - t["size"]))
                pairs.append((d, k, tid))
        pairs.sort()
        used_k, used_t, assign = set(), set(), {}
        for d, k, tid in pairs:
            if d > 0.35 or k in used_k or tid in used_t:
                continue
            used_k.add(k)
            used_t.add(tid)
            assign[k] = tid
            t = self._tracks[tid]
            t["cx"], t["cy"], t["size"], t["last_ts"] = infos[k][1], infos[k][2], infos[k][3], ts
        ids = []
        for k, (_i, cx, cy, sz) in enumerate(infos):
            if k in assign:
                ids.append(assign[k])
                continue
            tid = self._next_track_id
            self._next_track_id += 1
            self._tracks[tid] = {"cx": cx, "cy": cy, "size": sz, "last_ts": ts}
            ids.append(tid)
        # 清理 3 秒未出现的踪迹
        self._tracks = {tid: t for tid, t in self._tracks.items()
                        if ts - t["last_ts"] <= 3.0}
        return ids

    def _identity_order(self, faces, w, h, ts):
        """返回「学习者优先」的人脸索引序列：锁定身份 > 位置提示 > 最大脸。

        校准过的用户即使在多人同框、被短暂遮挡后回来，也始终是主脸；
        表情/头姿等有状态分析器因此不会被来回切换的人脸污染。
        """
        n = len(faces)
        if n == 0:
            return []
        infos = []
        for i, pts in enumerate(faces):
            fh, cx, cy = behavior.face_metrics(pts)
            infos.append((i, cx / max(1, w), cy / max(1, h), fh / max(1, h)))
        ids = self._match_tracks(infos, ts)
        primary_k = None
        if self.primary_id is not None:
            for k, tid in enumerate(ids):
                if tid == self.primary_id:
                    primary_k = k
                    break
        if primary_k is None and self._subject_hint:
            hint = self._subject_hint
            best_k, best_d = None, 1e9
            for k, (_i, cx, cy, sz) in enumerate(infos):
                d = (abs(cx - float(hint.get("cx", 0.5))) + abs(cy - float(hint.get("cy", 0.5)))
                     + 2.0 * abs(sz - float(hint.get("size", 0.3))))
                if d < best_d:
                    best_k, best_d = k, d
            # 与提示足够接近才重新认领（换座位需重新校准）
            if best_k is not None and best_d < 0.30:
                primary_k = best_k
                self.primary_id = ids[best_k]
        if primary_k is not None:
            order = sorted(range(n), key=lambda i: 0 if i == primary_k else 1)
        else:
            order = sorted(range(n), key=lambda i: -infos[i][3])   # 兜底：最大脸
        main_k = order[0]
        _i, cx, cy, sz = infos[main_k]
        self._main_info = (ids[main_k], cx, cy, sz)
        return order

    # ------------------------------------------------------------------
    def process(self, frame_bgr, ts, seq_count=0):
        """处理一帧，返回 (FrameAnalysis, pts, extra_faces)。

        pts 为本人人脸关键点（供 overlay 绘制，无人脸为 None）；
        extra_faces 为其他人脸关键点列表（他人干扰检测）。
        """
        cfg = self.cfg
        fa = FrameAnalysis(ts=ts)
        faces, shapes = self.mesh.process_full(frame_bgr)
        h, w = frame_bgr.shape[:2]
        # 身份排序：校准锁定的学习者永远排第一（主脸），其余为他人脸
        if faces:
            order = self._identity_order(faces, w, h, ts)
            faces = [faces[i] for i in order]
            if shapes is not None:
                shapes = [shapes[i] for i in order]
        pts = faces[0] if faces else None
        extras = faces[1:]
        main_bs = shapes[0] if shapes else None

        # 环境光线估计：降采样求平均亮度（0~255）
        try:
            small = frame_bgr[::16, ::16]
            fa.brightness = round(float(small.reshape(-1, 3).mean()), 1)
        except Exception:
            fa.brightness = 0.0

        if pts is None:
            fa.present = False
            fa.extra_faces = 0
            if self.absent_since is None:
                self.absent_since = ts
            # 人脸消失较久后，姿态 EMA 保留的旧值已无意义，回来时重新收敛
            self.pose.reset()
            # 眨眼器在无人脸时送入 None，不污染 PERCLOS
            upd = self.blinks.update(ts, None, self._ear_baseline())
            fa.perclos = upd["perclos"]
            fa.blink_rate = upd["blink_rate"]
            fa.blink_total = self.blinks.total
            fa.ear_baseline = self._ear_baseline()
            # 校验超时：即使全程无人脸也必须按时结束（否则界面会一直"采集基线"）
            if self.calib_active and ts >= self.calib_end:
                self._finish_calibration()
            return fa, None, []

        if self.absent_since is not None:
            self.absent_since = None
        fa.present = True
        fa.extra_faces = len(extras)

        # 1) 头部姿态
        pose = self.pose.estimate(pts, w, h)
        if pose is None:
            pose = (0.0, 0.0, 0.0)
        yaw0 = float(self.baseline.get("yaw0", 0.0))
        pitch0 = float(self.baseline.get("pitch0", 0.0))
        fa.yaw = pose[0] - yaw0
        fa.pitch = pose[1] - pitch0
        fa.roll = pose[2]

        # 2) 视线
        hv = gaze.apply_gaze(fa, pts, cfg, self.baseline)
        if hv:
            self.last_hv = hv

        # 3) 眼部
        ear = blink.compute_ear(pts)
        if ear is not None:
            fa.ear = ear
        # 自动 EAR 基线：未校准时用睁眼滚动上四分位近似。
        # 失败帧（ear 无效为 0）不入样本，否则 0 会把 80 分位基线拉低、闭眼误判正反馈
        if fa.ear and fa.ear > 0:
            self.ear_samples.append(fa.ear)
        if len(self.ear_samples) > 300:
            # 只保留最近 300 个（_ear_baseline 只读尾部）；旧版无限增长是内存泄漏
            del self.ear_samples[:-300]
        upd = self.blinks.update(ts, fa.ear if fa.ear > 0 else None, self._ear_baseline())
        fa.ear_baseline = self._ear_baseline()
        fa.eye_closed = upd["closed"]
        fa.blink = upd["blink"]
        fa.perclos = upd["perclos"]
        fa.blink_rate = upd["blink_rate"]
        fa.blink_total = self.blinks.total

        # 4) 嘴部 / 哈欠
        mar = behavior.compute_mar(pts)
        if mar is not None:
            fa.mar = mar
        yupd = self.yawns.update(ts, fa.mar)
        fa.yawning = yupd["yawn"]
        fa.yawn_rate = yupd["yawn_rate"]
        fa.yawn_total = yupd["yawn_total"]

        # 5) 行为
        fa.fidget = self.fidget.update(ts, fa.yaw, fa.pitch)
        face_h, _cx, _cy = behavior.face_metrics(pts)
        fa.face_h = face_h
        fh0 = float(self.baseline.get("face_h0", 0.0))
        if fh0 > 1.0:
            fa.closeness = face_h / fh0
        else:
            fa.closeness = 1.0

        # 5b) 表情 / 情绪（blendshapes 主路径，关键点几何回退）
        exc, exb, exs, exl = self.expr.update(ts, blendshapes=main_bs,
                                              pts=pts, face_h=face_h)
        fa.confusion, fa.boredom, fa.smile, fa.expression = exc, exb, exs, exl

        # 5b-2) 身体姿态（MediaPipe Pose 单人；只服务主学习者，v1.7.0）
        if self.body_pose is not None:
            pf = self.body_pose.process(frame_bgr, ts)
            if pf:
                fa.pose_ok = True
                fa.hand_face = pf["hand_face"]
                fa.torso_tilt = pf["torso_tilt"]

        # 5c) 在线采样到表情分类头样本库（高置信帧，节流写入）
        if main_bs:
            try:
                self.expr.log_sample(ts, main_bs)
            except Exception:
                pass

        # 6) 校准采样
        if self.calib_active:
            self.calib_samples.append(
                {
                    "gaze_h": fa.gaze_h,
                    "gaze_v": fa.gaze_v,
                    "yaw": pose[0],
                    "pitch": pose[1],
                    "ear": fa.ear or 0.30,
                    "face_h": face_h,
                }
            )
            if ts >= self.calib_end:
                self._finish_calibration()
                if self.calib_auto and not self.baseline:
                    # 自动校准失败：20 秒冷却后重试（旧版只在第 3 帧触发一次，
                    # 样本不足就永远不再校准，且无任何提示）
                    self._auto_calib_retry_at = ts + 20.0
        elif (not self.baseline and cfg.auto_calibration
              and self._frame_count >= 3 and ts >= self._auto_calib_retry_at):
            self.begin_calibration(ts, auto=True)

        self._frame_count += 1
        fa.extra_analyses = self._analyze_extras(extras, shapes, ts, w, h, fa.brightness)
        return fa, pts, extras

    def _extra_slot(self, cx, cy, ts):
        """按质心就近匹配他人脸的有状态分析器（头姿 EMA / 表情平滑）。

        按帧内序号缓存会在两人前后位置互换时把 A 的平滑状态串到 B 头上；
        与主脸共用同一个 HeadPoseEstimator 更会让他人姿态持续拉扯主脸 EMA。
        """
        best, best_d = None, 1e9
        for t in self._extra_track:
            d = abs(t["cx"] - cx) + abs(t["cy"] - cy)
            if d < best_d:
                best, best_d = t, d
        if best is not None and best_d < 0.25:
            best["cx"], best["cy"], best["last_ts"] = cx, cy, ts
            return best
        t = {"cx": cx, "cy": cy, "last_ts": ts,
             "pose": head_pose.HeadPoseEstimator(self.cfg),
             "expr": ExpressionAnalyzer(self.cfg)}
        self._extra_track.append(t)
        return t

    def _analyze_extras(self, pts_list, shapes, ts, w, h, brightness):
        """其他人脸的轻量分析（姿态/视线/眼部/表情），供课堂模式逐人统计。"""
        out = []
        if not pts_list:
            return out
        # 清理 2 秒未更新的踪迹（人脸已离开）
        self._extra_track = [t for t in self._extra_track if ts - t["last_ts"] < 2.0]
        yaw0 = float(self.baseline.get("yaw0", 0.0))
        pitch0 = float(self.baseline.get("pitch0", 0.0))
        fh0 = float(self.baseline.get("face_h0", 0.0))
        for i, pts in enumerate(pts_list[:5]):
            try:
                ef = FrameAnalysis(ts=ts)
                ef.present = True
                ef.brightness = brightness
                _fh, cx, cy = behavior.face_metrics(pts)
                slot = self._extra_slot(cx / max(1, w), cy / max(1, h), ts)
                pose = slot["pose"].estimate(pts, w, h) or (0.0, 0.0, 0.0)
                ef.yaw = pose[0] - yaw0
                ef.pitch = pose[1] - pitch0
                ef.roll = pose[2]
                gaze.apply_gaze(ef, pts, self.cfg, self.baseline)
                ear = blink.compute_ear(pts)
                if ear is not None:
                    ef.ear = ear
                mar = behavior.compute_mar(pts)
                if mar is not None:
                    ef.mar = mar
                face_h, _cx, _cy = behavior.face_metrics(pts)
                ef.face_h = face_h
                ef.closeness = face_h / fh0 if fh0 > 1.0 else 1.0
                bs = shapes[i + 1] if (shapes and i + 1 < len(shapes)) else None
                exc, exb, exs, exl = slot["expr"].update(ts, blendshapes=bs, pts=pts, face_h=face_h)
                ef.confusion, ef.boredom, ef.smile, ef.expression = exc, exb, exs, exl
                out.append(ef)
            except Exception:
                out.append(None)
        return out

    def _ear_baseline(self):
        v = float(self.baseline.get("ear_open", 0.0))
        if v > 0.1:
            return v
        # 未校准：用已采集样本中较大值近似开眼状态
        if len(self.ear_samples) >= 10:
            s = sorted(self.ear_samples[-300:])
            return s[int(len(s) * 0.8)] or 0.30
        return 0.30

    def consume_just_finished(self):
        v = self.calib_just_finished
        self.calib_just_finished = False
        return v
