"""处理流水线：摄像头采集 / 演示模式 -> 分析 -> 叠加绘制 -> MJPEG 编码。

- 摄像头模式：cv2 采集 + MediaPipe Face Mesh + 全部视觉分析 + 画面标注
- 演示模式：无摄像头时生成模拟信号，走同一套评分/记录/事件链路
"""
import contextlib
import threading
import time

from backend import demo as demo_mod
from backend.vision import face_mesh


class Pipeline:
    def __init__(self, cfg, manager, classroom=None):
        self.cfg = cfg
        self.manager = manager
        self.classroom = classroom   # 课堂模式逐人统计（可为 None）
        self.mode = "demo" if cfg.demo else "camera"

        self._lock = threading.Lock()
        self._restart_lock = threading.Lock()
        self._jpeg = None
        self._seq = 0
        self._expression_capture = None  # 同一分析帧的临时 JPEG + blendshape 特征
        self._stop = threading.Event()
        self._thread = None

        self.clock = 0.0
        self.fps = 0.0
        self.video_available = False
        self.camera_ready = False
        self.face_mesh_ready = face_mesh.available()
        self.error = None
        self.frames_total = 0
        self.last_frame_ts = 0.0
        self.frame_size = None       # (w, h)

        self.analyzer = None
        self.demo_source = None
        if self.mode == "demo":
            self.demo_source = demo_mod.DemoSource(cfg)
            self.face_mesh_ready = True
        self._demo_calib = {"active": False, "end": 0.0, "done": False}

        # 隐私打码演示模式（画面人脸模糊/骨架化，指标照常计算）
        self.privacy = bool(getattr(cfg, "privacy_mode", False))
        self.privacy_style = getattr(cfg, "privacy_style", "blur")

    # ------------------------------------------------------------------
    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        target = self._run_camera if self.mode == "camera" else self._run_demo
        self._thread = threading.Thread(target=target, name="huimou-pipeline", daemon=True)
        self._thread.start()

    def stop(self, timeout=3.0):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=timeout)

    def restart_camera(self):
        """热重启摄像头采集线程（针对摄像头被占用/掉线后的恢复）。"""
        if self.mode != "camera":
            return False
        if not self._restart_lock.acquire(blocking=False):
            return False   # 已有重启在进行，避免并发下双开采集线程
        try:
            self.stop(timeout=8.0)
            if self._thread and self._thread.is_alive():
                # 老线程卡死：放弃重启，避免双线程争抢摄像头。
                # 必须同步清掉可用标志，否则 /api/snapshot 会一直吐陈旧帧、
                # health 谎报可用，前端永远等不到恢复。
                self.error = "摄像头线程未能停止，请重启服务"
                self.camera_ready = False
                self.video_available = False
                return False
            self.error = None
            self.camera_ready = False
            self.video_available = False
            self.frames_total = 0
            self.last_frame_ts = 0.0
            self.analyzer = None
            with self._lock:
                self._expression_capture = None
            self._last_fa = None
            self._last_pts = None
            self._last_extras = []
            self.start()
            return True
        finally:
            self._restart_lock.release()

    # ------------------------------------------------------------------
    def _open_capture(self, cv2):
        """尝试多种后端打开摄像头，成功返回 VideoCapture。"""
        for args in ((self.cfg.camera_index, cv2.CAP_DSHOW), (self.cfg.camera_index,)):
            try:
                cap = cv2.VideoCapture(*args)
            except Exception:
                cap = None
            if cap is not None and cap.isOpened():
                return cap
            if cap is not None:
                with contextlib.suppress(Exception):
                    cap.release()
        return None

    def _run_camera(self):
        try:
            import cv2
        except Exception as exc:  # pragma: no cover
            self.error = f"opencv 未安装: {exc}"
            return
        from backend.vision import overlay

        cap = None
        monitor = None
        try:
            # 打开摄像头（失败则每 5 秒重试，支持热插拔/释放占用）
            while not self._stop.is_set() and cap is None:
                cap = self._open_capture(cv2)
                if cap is None:
                    self.error = "无法打开摄像头（可能被其他程序占用或不存在），正在重试…"
                    self.camera_ready = False
                    for _ in range(50):
                        if self._stop.is_set():
                            return
                        time.sleep(0.1)
            if cap is None:
                return
            self.camera_ready = True
            self.error = None
            cap.set(cv2.CAP_PROP_FRAME_WIDTH, self.cfg.frame_width)
            cap.set(cv2.CAP_PROP_FRAME_HEIGHT, self.cfg.frame_height)
            # 预热：部分摄像头前几帧为黑屏/脏帧
            for _ in range(5):
                cap.read()
                time.sleep(0.02)
                if self._stop.is_set():
                    return

            analyzer = None
            if self.face_mesh_ready:
                try:
                    from backend.vision.analyzer import Analyzer
                    analyzer = Analyzer(self.cfg)
                    self.analyzer = analyzer
                except Exception as exc:  # pragma: no cover
                    self.error = f"分析器初始化失败: {exc}"
                    analyzer = None
            else:
                self.error = "mediapipe 未安装，仅显示原始画面"
            self.video_available = True

            # 桌面活动监控（学习/娱乐应用分类，仅本机读取窗口标题）
            if self.cfg.desktop_monitor:
                try:
                    from backend import desktop as desktop_mod
                    if desktop_mod.platform_supported():
                        monitor = desktop_mod.DesktopMonitor(self.cfg, self.manager.set_desktop)
                        monitor.start()
                except Exception:
                    monitor = None

            t0 = time.monotonic()
            frame_i = 0
            last_t = t0
            read_fails = 0
            # 自适应跳帧（性能兜底）：仅在分析占用的 CPU 份额过高（低配机带不动）
            # 时增大跳帧步长，空闲后回落。分析器全部按 ts 计时，跳帧不影响
            # 眨眼/PERCLOS/状态机的正确性，只降低时间分辨率。
            base_skip = max(1, int(self.cfg.process_every_n))
            self.eff_skip = base_skip
            self._proc_ms_ema = 0.0
            self._last_skip_adjust = t0
            # 最近一次分析结果缓存：跳帧帧复用它重绘叠加层（防"检测↔未检测"闪烁）
            self._last_fa = None
            self._last_pts = None
            self._last_extras = []
            while not self._stop.is_set():
                ok, frame = cap.read()
                if not ok or frame is None:
                    read_fails += 1
                    if read_fails >= 100:
                        # 连续约 5 秒读不到帧：摄像头大概率被拔出/被占用。
                        # 不能无限静默重试（画面冻结无任何提示），转回打开重试循环
                        self.error = "摄像头读取失败（可能被拔出或占用），正在重连…"
                        self.camera_ready = False
                        self.video_available = False
                        with contextlib.suppress(Exception):
                            cap.release()
                        cap = None
                        while not self._stop.is_set() and cap is None:
                            cap = self._open_capture(cv2)
                            if cap is None:
                                for _ in range(50):
                                    if self._stop.is_set():
                                        return
                                    time.sleep(0.1)
                        if cap is None:
                            return
                        self.camera_ready = True
                        self.error = None
                        self.video_available = True
                        read_fails = 0
                        continue
                    time.sleep(0.05)
                    continue
                read_fails = 0
                now = time.monotonic()
                dt = max(1e-3, now - last_t)
                last_t = now
                self.fps = self.fps * 0.9 + (1.0 / dt) * 0.1
                self.frames_total += 1
                self.last_frame_ts = time.time()
                self.frame_size = (frame.shape[1], frame.shape[0])

                if self.cfg.mirror:
                    frame = cv2.flip(frame, 1)

                self.clock = now - t0
                fa = None
                face_pts = []
                analyzed_this_frame = False
                if analyzer is not None and frame_i % self.eff_skip == 0:
                    try:
                        _t_proc = time.monotonic()
                        fa, pts, extras = analyzer.process(frame, self.clock)
                        analyzed_this_frame = True
                        # 分析耗时 EMA（ms/次）：跳帧自适应的输入信号
                        self._proc_ms_ema = (self._proc_ms_ema * 0.9
                                             + (time.monotonic() - _t_proc) * 1000.0 * 0.1)
                        fa.fps = round(self.fps, 1)
                        self.manager.on_frame(fa, self.fps)
                        if self.classroom is not None:
                            self.classroom.feed_camera(fa, getattr(fa, "extra_analyses", None))
                        self._last_fa = fa
                        self._last_pts = pts
                        self._last_extras = extras or []
                        if pts is not None:
                            overlay.draw_face(frame, pts, self._with_scored(fa), self.cfg)
                            face_pts.append(pts)
                        if extras:
                            overlay.draw_extra_faces(frame, extras)
                            face_pts.extend(extras)
                        overlay.draw_hud(frame, self._with_scored(fa))
                    except Exception as exc:
                        self._draw_once(frame, overlay, f"analysis error: {exc}")
                else:
                    # 跳帧帧必须复用上一次分析结果重绘，否则画面会在
                    # 「人脸网格+已检测 ↔ 空面板+未检测」之间高频闪烁，
                    # 隐私打码也会跟着漏人脸。scorer 更新的是同一个 fa 对象，
                    # 缓存里的分数/状态始终是最新值。
                    fa = self._last_fa
                    if fa is not None:
                        fa.fps = round(self.fps, 1)
                        if self._last_pts is not None:
                            overlay.draw_face(frame, self._last_pts, fa, self.cfg)
                            face_pts.append(self._last_pts)
                        if self._last_extras:
                            overlay.draw_extra_faces(frame, self._last_extras)
                            face_pts.extend(self._last_extras)
                        overlay.draw_hud(frame, fa)
                    else:
                        overlay.draw_hud(frame, self._with_scored(None))
                    if analyzer is None:
                        overlay.draw_notice(frame, "Face Mesh unavailable - install mediapipe")

                # 隐私打码：分析完成后对画面中的人脸做模糊/骨架化，指标不受影响
                if self.privacy:
                    if face_pts:
                        overlay.apply_privacy(frame, face_pts, self.privacy_style)
                    overlay.draw_privacy_badge(frame, self.privacy_style)

                previous_seq = self.get_jpeg()[1]
                self._encode(frame, cv2)
                if analyzed_this_frame and analyzer is not None:
                    expr = getattr(analyzer, "expr", None)
                    features = getattr(expr, "_last_feat", None) if expr is not None else None
                    feature_ts = getattr(expr, "_last_feat_ts", None) if expr is not None else None
                    jpeg, jpeg_seq = self.get_jpeg()
                    if (features and feature_ts is not None and float(feature_ts) == float(self.clock)
                            and jpeg is not None
                            and jpeg_seq != previous_seq):
                        with self._lock:
                            self._expression_capture = {
                                "jpeg": jpeg, "seq": int(jpeg_seq),
                                "frame_seq": int(self.frames_total),
                                "features": list(features), "feature_ts": float(feature_ts),
                                "captured_at": float(self.last_frame_ts),
                            }
                frame_i += 1

                # 每 2 秒评估一次跳帧步长。判据 = 分析占用的 CPU 份额
                # （单次耗时 × 实际分析频率），>60% 加大步长、<30% 回落：
                # 两个阈值相差 2 倍而每加一档负载近似减半，天然滞回不抖动。
                # 正常机器分析耗时虽不低但 CPU 份额远到不了 60%，不会触发跳帧。
                if analyzer is not None and now - self._last_skip_adjust >= 2.0:
                    self._last_skip_adjust = now
                    load = self._proc_ms_ema * self.fps / max(1, self.eff_skip)
                    if load > 600.0 and self.eff_skip < 4:
                        self.eff_skip += 1
                    elif load < 300.0 and self.eff_skip > base_skip:
                        self.eff_skip -= 1
        except Exception as exc:
            # 采集/分析/编码任一环致命异常：记录错误并让前端降级为快照模式，
            # 而不是线程静默死亡（旧版还会跳过 cap.release / monitor.stop 造成资源泄漏）
            self.error = f"采集线程异常：{exc}"
            self.camera_ready = False
            self.video_available = False
        finally:
            if cap is not None:
                with contextlib.suppress(Exception):
                    cap.release()
            if monitor is not None:
                with contextlib.suppress(Exception):
                    monitor.stop()

    def _with_scored(self, fa):
        """绘制时使用最近一次评分结果（scorer 在 manager 内更新）。"""
        if fa is None:
            from backend.vision.types import FrameAnalysis
            fa = FrameAnalysis(ts=self.clock)
            latest = self.manager.fa_latest
            if latest is not None:
                fa.score = latest.score
                fa.state = latest.state
        return fa

    @staticmethod
    def _draw_once(frame, overlay, text):
        overlay.draw_notice(frame, text[:64])

    # ------------------------------------------------------------------
    def _run_demo(self):
        src = self.demo_source
        speed = max(0.1, float(self.cfg.demo_speed))
        self.video_available = False
        last_real = time.monotonic()
        try:
            while not self._stop.is_set():
                now = time.monotonic()
                # 以真实经过时间 × 倍速推进模拟时钟（避免系统 sleep 精度导致倍速失真）
                dt_sim = min(0.5, max(0.01, (now - last_real) * speed))
                last_real = now
                fa = src.tick(dt_sim)
                self.clock = fa.ts
                self.fps = round(1.0 / max(1e-3, dt_sim / speed), 1)
                self.manager.on_frame(fa, self.fps)
                if self.classroom is not None:
                    self.classroom.tick_demo(dt_sim)

                # 演示模式校准
                if self._demo_calib["active"] and fa.ts >= self._demo_calib["end"]:
                    self._demo_calib["active"] = False
                    self._demo_calib["done"] = True

                time.sleep(0.01)
        except Exception as exc:
            self.error = f"演示线程异常：{exc}"

    # ------------------------------------------------------------------
    def _encode(self, frame, cv2):
        try:
            ok, buf = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), self.cfg.jpeg_quality])
            if ok:
                with self._lock:
                    self._jpeg = buf.tobytes()
                    self._seq += 1
                self._encode_fails = 0
            else:
                self._note_encode_failure()
        except Exception:
            self._note_encode_failure()

    def _note_encode_failure(self):
        """编码持续失败不能无声吞掉：累计后反映到 error，便于排查（如帧尺寸异常）。"""
        self._encode_fails = getattr(self, "_encode_fails", 0) + 1
        if self._encode_fails == 50:
            self.error = "视频编码连续失败，画面流可能异常（指标计算不受影响）"

    def get_jpeg(self):
        with self._lock:
            return self._jpeg, self._seq

    def get_expression_capture(self):
        """返回最近一次成功分析帧的配对画面/特征副本；原图仅驻留内存。"""
        with self._lock:
            sample = self._expression_capture
            return dict(sample) if sample is not None else None

    # ------------------------------------------------------------------
    def begin_calibration(self):
        if self.mode == "camera" and not self.video_available:
            return False
        if self.mode == "camera" and self.analyzer is not None:
            # 关键：必须使用与帧处理相同的时钟（now - t0），否则永远不会完成
            self.analyzer.begin_calibration(ts=self.clock, auto=False)
            return True
        if self.mode == "demo":
            self._demo_calib = {"active": True, "end": self.clock + self.cfg.calibration_duration_s,
                                "done": self._demo_calib.get("done", False)}
            return True
        return False

    def reset_calibration(self):
        if self.mode == "camera" and self.analyzer is not None:
            self.analyzer.reset_calibration()
        elif self.mode == "demo":
            self._demo_calib = {"active": False, "end": 0.0, "done": False}

    def calibration_status(self):
        if self.mode == "camera" and self.analyzer is not None:
            st = self.analyzer.calibration_status(ts=self.clock)
            self.analyzer.consume_just_finished()
            return st
        if self.mode == "demo":
            remaining = max(0.0, self._demo_calib["end"] - self.clock) if self._demo_calib["active"] else 0.0
            return {
                "active": self._demo_calib["active"],
                "remaining": round(remaining, 1),
                "samples": 60,
                "failed": False,
                "fail_reason": "",
                "calibrated": True,
                "source": "demo",
            }
        return {"active": False, "remaining": 0.0, "samples": 0, "failed": False,
                "fail_reason": "", "calibrated": False, "source": None}

    # ------------------------------------------------------------------
    def set_privacy(self, enabled=None, style=None):
        """切换隐私打码演示模式（blur / skeleton），返回最新状态。"""
        if enabled is not None:
            self.privacy = bool(enabled)
        if style in ("blur", "skeleton"):
            self.privacy_style = style
        return {"privacy": self.privacy, "style": self.privacy_style}

    def trigger(self, kind):
        """答辩快捷键：演示模式先跳转剧本，再按新剧本时间强制注入信号（双保险）。"""
        jumped = False
        if self.mode == "demo" and self.demo_source is not None:
            jumped = self.demo_source.jump_to(kind)
        base = self.demo_source.t if (jumped and self.demo_source is not None) else None
        res = self.manager.force(kind, base_ts=base)
        res["demo_jump"] = bool(res.get("ok") and jumped)
        res["mode"] = self.mode
        return res

    # ------------------------------------------------------------------
    def health(self):
        last_age = (time.time() - self.last_frame_ts) if self.last_frame_ts else None
        fa = self.manager.fa_latest
        return {
            "ok": True,
            "demo": self.mode == "demo",
            "mode": self.mode,
            "privacy": self.privacy,
            "privacy_style": self.privacy_style,
            "camera_ready": self.camera_ready,
            "video_available": self.video_available,
            "face_mesh_ready": self.face_mesh_ready,
            "present": bool(fa.present) if fa is not None else False,
            "error": self.error,
            "fps": round(self.fps, 1),
            "frames_total": self.frames_total,
            "last_frame_age_s": round(last_age, 2) if last_age is not None else None,
            "frame_size": list(self.frame_size) if self.frame_size else None,
            "camera_index": self.cfg.camera_index,
        }
