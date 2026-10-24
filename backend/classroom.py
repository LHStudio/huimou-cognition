# -*- coding: utf-8 -*-
"""课堂模式：多脸逐人注意力统计（教师端分布视图）。

演示模式下为每名"学生"各跑一份独立的 DemoSource + AttentionScorer
（与主链路同一套评分器，只是数据来源为模拟信号，阶段错开形成课堂差异）；
摄像头模式下由 pipeline 将同框检测到的多张人脸（主脸 + 干扰脸）逐人送入，
干扰脸使用轻量视觉信号（姿态/视线/眼部/表情）+ 逐人时序状态评分。

对外仅暴露 start/stop/tick_demo/feed_camera/snapshot，页面在 /classroom。
"""
import random
import threading
import time

from backend import demo as demo_mod
from backend.attention.scorer import AttentionScorer
from backend.vision import blink, behavior
from backend.vision.types import FrameAnalysis

try:
    from backend.attention.timeseries import STATE_LABELS
except Exception:  # pragma: no cover
    STATE_LABELS = {"focused": "专注", "normal": "一般", "distracted": "分心",
                    "fatigued": "疲劳", "away": "离开"}

SEAT_NAMES = ("小明", "小红", "小刚", "小美", "小杰", "小琳", "小宇", "小欣", "小凯")
DEFAULT_SEATS = 6
PHASE_OFFSET_S = 53.0   # 每人剧本相位错开，形成"课堂分布"


class ClassroomTracker:
    def __init__(self, cfg, seats=DEFAULT_SEATS):
        self.cfg = cfg
        self.seat_count = max(1, min(len(SEAT_NAMES), int(seats)))
        self.mode = "demo" if cfg.demo else "camera"
        self.active = False

        self._lock = threading.Lock()
        self._seats = {}
        self._demo_srcs = {}

    # ------------------------------------------------------------------
    def start(self, seats=None, now=None):
        try:
            if seats is not None:
                self.seat_count = max(1, min(len(SEAT_NAMES), int(seats)))
        except (TypeError, ValueError):
            pass
        with self._lock:
            self.active = True
            self._seats = {}
            self._demo_srcs = {}
            for i in range(self.seat_count):
                sid = "S%d" % (i + 1)
                self._seats[sid] = self._new_seat(sid, i)
                if self.mode == "demo":
                    src = demo_mod.DemoSource(self.cfg, seed=20261018 + i * 7919)
                    src.t = i * PHASE_OFFSET_S
                    self._demo_srcs[sid] = src
        return self.snapshot()

    def stop(self):
        with self._lock:
            self.active = False
            self._demo_srcs = {}
        return self.snapshot()

    # ------------------------------------------------------------------
    def _new_seat(self, sid, idx):
        return {
            "id": sid,
            "name": SEAT_NAMES[idx % len(SEAT_NAMES)],
            "scorer": AttentionScorer(self.cfg),
            "blinks": blink.BlinkDetector(self.cfg),
            "fidget": behavior.FidgetTracker(self.cfg),
            "score": 70.0,
            "state": "normal",
            "total_s": 0.0,
            "focus_s": 0.0,
            "distracted_s": 0.0,
            # 初始不在场：无人时不虚增班级均值/在场人数，首帧人脸到来再置 True
            "present": False,
            "hist": [],
            "last_ts": None,
            # 考勤：首次出现（墙钟，签到时间）与累计在场时长
            "first_seen": None,
            "present_s": 0.0,
        }

    def tick_demo(self, dt_sim):
        """演示模式：主循环每帧调用，推进每名学生的模拟剧本并评分。"""
        with self._lock:
            if not self.active or self.mode != "demo":
                return
            for sid, src in self._demo_srcs.items():
                fa = src.tick(dt_sim)
                self._feed_locked(sid, fa, dt_sim)

    def feed_camera(self, fa, extras):
        """摄像头模式：主脸（已由主链路评分）+ 干扰脸轻量分析结果逐人送入。"""
        if not self.active or self.mode != "camera" or fa is None:
            return
        with self._lock:
            if "S1" not in self._seats:
                self._seats["S1"] = self._new_seat("S1", 0)
            self._feed_locked("S1", fa, 0.0, pre_scored=True)
            for i, efa in enumerate(extras or []):
                sid = "S%d" % (i + 2)
                if sid not in self._seats and len(self._seats) < len(SEAT_NAMES):
                    self._seats[sid] = self._new_seat(sid, i + 1)
                if sid in self._seats and efa is not None:
                    self._feed_locked(sid, efa, 0.0)

    # ------------------------------------------------------------------
    def _feed_locked(self, sid, fa, dt_sim, pre_scored=False):
        st = self._seats.get(sid)
        if st is None:
            return
        ts = fa.ts
        if not fa.present:
            st["present"] = False
            st["last_ts"] = ts
            return

        if not pre_scored:
            if self.mode == "camera":
                # 干扰脸：用逐人时序器补全眨眼/小动作信号后再评分
                upd = st["blinks"].update(ts, fa.ear if fa.ear > 0 else None, 0.30)
                fa.perclos = upd["perclos"]
                fa.blink_rate = upd["blink_rate"]
                fa.eye_closed = upd["closed"]
                fa.fidget = st["fidget"].update(ts, fa.yaw, fa.pitch)
            st["scorer"].update(fa, ts)
        if st["first_seen"] is None:
            st["first_seen"] = time.time()   # 签到：首次被检测到的墙钟时刻
        st["score"] = round(float(fa.score), 1)
        st["state"] = fa.state or "normal"
        st["present"] = True

        if dt_sim > 0:
            d = dt_sim
        else:
            prev = st["last_ts"]
            d = 0.5 if prev is None else max(0.0, min(1.0, ts - prev))
        st["total_s"] += d
        st["present_s"] += d
        if st["state"] == "focused":
            st["focus_s"] += d
        elif st["state"] == "distracted":
            st["distracted_s"] += d

        st["hist"].append(st["score"])
        if len(st["hist"]) > 200:
            del st["hist"][:100]
        st["last_ts"] = ts

    # ------------------------------------------------------------------
    def snapshot(self):
        with self._lock:
            rows = []
            dist = {k: 0 for k in STATE_LABELS}
            for sid in sorted(self._seats, key=lambda s: int(s[1:])):
                st = self._seats[sid]
                if st["present"]:
                    dist[st["state"]] = dist.get(st["state"], 0) + 1
                total = max(1e-6, st["total_s"])
                rows.append({
                    "seat": sid,
                    "name": st["name"],
                    "score": st["score"],
                    "state": st["state"],
                    "state_label": STATE_LABELS.get(st["state"], st["state"]),
                    "focus_ratio": round(st["focus_s"] / total, 2),
                    "focus_s": round(st["focus_s"]),
                    "distracted_s": round(st["distracted_s"]),
                    "present": st["present"],
                    # 考勤字段：签到时刻（墙钟）与累计在场秒数（从未到课为 None）
                    "first_seen": st["first_seen"],
                    "present_s": round(st["present_s"]),
                    "hist": st["hist"][-60::4],
                })
            present = [r for r in rows if r["present"]]
            arrived = [r for r in rows if r["first_seen"] is not None]
            attendance = {
                "arrived": len(arrived),
                "of": len(rows) or self.seat_count,
                "ratio": round(len(arrived) / max(1, len(rows) or self.seat_count), 2),
            }
            class_avg = (round(sum(r["score"] for r in present) / len(present), 1)
                         if present else None)
            focus_ratio = (round(sum(1 for r in present if r["state"] == "focused")
                                 / len(present), 2) if present else None)
            at_risk = [r["name"] for r in present
                       if r["score"] < 55 or r["state"] in ("distracted", "fatigued")]
            return {
                "ok": True,
                "active": self.active,
                "mode": self.mode,
                "updated": time.time(),
                "seats": len(rows),
                "present_count": len(present),
                "class_avg": class_avg,
                "focus_ratio": focus_ratio,
                "at_risk": at_risk,
                "distribution": dist,
                "attendance": attendance,
                "rows": rows,
            }
