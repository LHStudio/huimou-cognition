"""SQLite 会话存储：会话元数据、2Hz 指标记录、事件。"""
import contextlib
import json
import math
import sqlite3
import threading
import time

import config as app_config

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,
    started_at REAL,
    ended_at REAL,
    duration REAL,
    mode TEXT,
    avg_score REAL,
    summary TEXT
);
CREATE TABLE IF NOT EXISTS records (
    session_id TEXT,
    t REAL, score REAL, state TEXT,
    yaw REAL, pitch REAL, roll REAL,
    gaze_h REAL, gaze_v REAL, combined_h REAL, combined_v REAL,
    ear REAL, perclos REAL, blink_rate REAL, mar REAL, fidget REAL,
    closeness REAL, present INTEGER,
    phase TEXT, brightness REAL, extra_faces INTEGER,
    confusion REAL, boredom REAL, smile REAL, expression TEXT,
    input_rate REAL, risk REAL,
    yawning INTEGER, app TEXT, app_category TEXT,
    c_gaze REAL, c_head REAL, c_stability REAL, c_alertness REAL,
    c_engagement REAL, c_expression REAL
);
CREATE INDEX IF NOT EXISTS idx_records_session ON records(session_id, t);
CREATE TABLE IF NOT EXISTS events (
    session_id TEXT,
    t REAL,
    etype TEXT,
    msg TEXT,
    level TEXT
);
CREATE INDEX IF NOT EXISTS idx_events_session ON events(session_id, t);
CREATE TABLE IF NOT EXISTS chapters (
    session_id TEXT,
    t REAL,
    course_pos REAL,
    title TEXT
);
CREATE INDEX IF NOT EXISTS idx_chapters_session ON chapters(session_id, t);
CREATE TABLE IF NOT EXISTS evaluations (
    session_id TEXT PRIMARY KEY,
    created_at REAL,
    engine TEXT,
    payload TEXT
);
"""

RECORD_COLS = (
    "t", "score", "state", "yaw", "pitch", "roll",
    "gaze_h", "gaze_v", "combined_h", "combined_v",
    "ear", "perclos", "blink_rate", "mar", "fidget",
    "closeness", "present",
    "phase", "brightness", "extra_faces",
    "confusion", "boredom", "smile", "expression", "input_rate", "risk",
    "yawning", "app", "app_category",
    "hand_face", "torso_tilt",
    "c_gaze", "c_head", "c_stability", "c_alertness", "c_engagement",
    "c_expression", "c_posture",
)

# 旧版本数据库的增量迁移列
MIGRATION_COLS = (
    ("phase", "TEXT"),
    ("brightness", "REAL"),
    ("extra_faces", "INTEGER"),
    ("confusion", "REAL"),
    ("boredom", "REAL"),
    ("smile", "REAL"),
    ("expression", "TEXT"),
    ("input_rate", "REAL"),
    ("risk", "REAL"),
    ("yawning", "INTEGER"),
    ("app", "TEXT"),
    ("app_category", "TEXT"),
    ("c_engagement", "REAL"),
    ("c_expression", "REAL"),
    ("hand_face", "REAL"),
    ("torso_tilt", "REAL"),
    ("c_posture", "REAL"),
)


def _finite_or_zero(v):
    """float 转换并拒绝 NaN/inf：float('nan') 不抛 TypeError/ValueError，
    放行入库会让下游 json 序列化产出非法 JSON。"""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return 0.0
    return f if math.isfinite(f) else 0.0


class SessionStore:
    def __init__(self, db_path=None):
        self.db_path = str(db_path or app_config.DB_PATH)
        self._lock = threading.Lock()
        self._closed = False
        app_config.DATA_DIR.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        # WAL + 忙等超时：与小组模块的第二个连接并发读写时避免 SQLITE_BUSY
        try:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA busy_timeout=5000")
        except Exception:
            pass
        self._conn.executescript(SCHEMA)
        self._migrate()
        self._conn.commit()

    def close(self):
        """显式关闭连接（服务关闭时由 lifespan 调用，避免句柄悬挂）。"""
        with self._lock:
            if not self._closed:
                self._closed = True
                with contextlib.suppress(Exception):
                    self._conn.close()

    def lifetime_totals(self):
        """全量累计统计（SQL 聚合）。明细列表接口有 400 条上限，
        直接对其求和会让"累计"数字在会话变多后倒退，这里不受上限影响。"""
        base = ("SELECT COUNT(*), SUM(duration), SUM(avg_score * duration) "
                "FROM sessions WHERE duration IS NOT NULL AND avg_score IS NOT NULL")
        focus_sql = ("SELECT SUM(COALESCE(json_extract(summary, '$.state_time.focused'), 0.0)) "
                     "FROM sessions WHERE duration IS NOT NULL AND avg_score IS NOT NULL")
        with self._lock:
            n, total_dur, score_dur = self._conn.execute(base).fetchone()
            try:
                focus_s = float(self._conn.execute(focus_sql).fetchone()[0] or 0.0)
            except Exception:
                focus_s = None   # json1 扩展不可用等极端情况
        total_dur = float(total_dur or 0.0)
        return {
            "sessions": int(n or 0),
            "minutes": round(total_dur / 60.0, 1),
            "focus_minutes": round(focus_s / 60.0, 1) if focus_s is not None else None,
            "avg_score": round(float(score_dur) / total_dur, 1) if total_dur > 0 else None,
        }

    def _migrate(self):
        cur = self._conn.execute("PRAGMA table_info(records)")
        cols = {row[1] for row in cur.fetchall()}
        for name, typ in MIGRATION_COLS:
            if name not in cols:
                self._conn.execute(f"ALTER TABLE records ADD COLUMN {name} {typ}")

    # ------------------------------------------------------------------
    def new_session_id(self):
        return time.strftime("%Y%m%d-%H%M%S") + "-" + format(int(time.time() * 1000) % 1000, "03d")

    def create_session(self, sid, started_at, mode):
        with self._lock:
            self._conn.execute(
                "INSERT INTO sessions (id, started_at, ended_at, duration, mode, avg_score, summary) "
                "VALUES (?, ?, NULL, NULL, ?, NULL, NULL)",
                (sid, started_at, mode),
            )
            self._conn.commit()

    def insert_records(self, sid, records):
        if not records:
            return
        cols = ", ".join(RECORD_COLS)
        marks = ", ".join(["?"] * len(RECORD_COLS))
        rows = []
        for r in records:
            rows.append([sid] + [self._record_val(r, c) for c in RECORD_COLS])
        with self._lock:
            try:
                self._conn.executemany(
                    f"INSERT INTO records (session_id, {cols}) VALUES (?, {marks})", rows
                )
                self._conn.commit()
            except Exception:
                # 异常后回滚隐式事务：否则悬挂事务会在下一次 commit 时把半批数据提交
                with contextlib.suppress(Exception):
                    self._conn.rollback()
                raise

    @staticmethod
    def _record_val(r, col):
        if col in ("c_gaze", "c_head", "c_stability", "c_alertness",
                   "c_engagement", "c_expression", "c_posture"):
            src = r.get("components") or {}
            return _finite_or_zero(src.get(col[2:], 0.0))
        if col in ("present", "yawning"):
            return 1 if r.get(col) else 0
        if col in ("state", "phase", "expression", "app", "app_category"):
            return str(r.get(col) or "")
        v = r.get(col, 0.0)
        if col == "extra_faces":
            try:
                return int(v)
            except (TypeError, ValueError):
                return 0
        return _finite_or_zero(v)

    def insert_events(self, sid, events):
        if not events:
            return
        rows = [(sid, e.get("t", 0.0), e.get("etype", ""), e.get("msg", ""), e.get("level", "info"))
                for e in events]
        with self._lock:
            try:
                self._conn.executemany(
                    "INSERT INTO events (session_id, t, etype, msg, level) VALUES (?, ?, ?, ?, ?)",
                    rows,
                )
                self._conn.commit()
            except Exception:
                # 同 insert_records：异常后回滚隐式事务，避免悬挂事务被下次 commit 顺带提交
                with contextlib.suppress(Exception):
                    self._conn.rollback()
                raise

    def add_chapter(self, sid, t, title, course_pos=None):
        """课程章节打点：session 内时刻 t（秒）对应课程内容标题。

        course_pos 为第三方播放器的课程位置（秒，可为 None）；由播放器按进度换算，
        用于在报告中估算低谷片段的课程坐标。
        """
        with self._lock:
            self._conn.execute(
                "INSERT INTO chapters (session_id, t, course_pos, title) VALUES (?, ?, ?, ?)",
                (sid, float(t or 0.0),
                 float(course_pos) if course_pos is not None else None,
                 str(title or "")[:60]),
            )
            self._conn.commit()

    def get_chapters(self, sid):
        with self._lock:
            cur = self._conn.execute(
                "SELECT t, course_pos, title FROM chapters WHERE session_id=? ORDER BY t", (sid,))
            rows = cur.fetchall()
        return [{"t": r[0], "course_pos": r[1], "title": r[2]} for r in rows]

    def finish_session(self, sid, ended_at, duration, avg_score, summary):
        with self._lock:
            self._conn.execute(
                "UPDATE sessions SET ended_at=?, duration=?, avg_score=?, summary=? WHERE id=?",
                (ended_at, duration, avg_score, json.dumps(summary, ensure_ascii=False), sid),
            )
            self._conn.commit()

    # ------------------------------------------------------------------
    def get_session(self, sid):
        with self._lock:
            cur = self._conn.execute(
                "SELECT id, started_at, ended_at, duration, mode, avg_score, summary "
                "FROM sessions WHERE id=?", (sid,))
            row = cur.fetchone()
        if not row:
            return None
        # 与 list_sessions_with_summary 容错一致：坏 JSON 视作「无 summary」，
        # 否则单条损坏记录会让 /report/{sid}、previous_session、评价取数全部 500。
        try:
            summary = json.loads(row[6]) if row[6] else None
        except (TypeError, ValueError):
            summary = None
        return {
            "id": row[0],
            "started_at": row[1],
            "ended_at": row[2],
            "duration": row[3],
            "mode": row[4],
            "avg_score": row[5],
            "summary": summary,
        }

    def list_sessions(self, limit=50):
        with self._lock:
            cur = self._conn.execute(
                "SELECT id, started_at, ended_at, duration, mode, avg_score "
                "FROM sessions ORDER BY started_at DESC LIMIT ?", (limit,))
            rows = cur.fetchall()
        return [
            {"id": r[0], "started_at": r[1], "ended_at": r[2], "duration": r[3],
             "mode": r[4], "avg_score": r[5]}
            for r in rows
        ]

    def list_sessions_with_summary(self, limit=300):
        """返回含 summary JSON 的会话列表（按开始时间倒序），供跨会话分析使用。"""
        with self._lock:
            cur = self._conn.execute(
                "SELECT id, started_at, ended_at, duration, mode, avg_score, summary "
                "FROM sessions WHERE avg_score IS NOT NULL "
                "ORDER BY started_at DESC LIMIT ?", (limit,))
            rows = cur.fetchall()
        out = []
        for r in rows:
            try:
                summary = json.loads(r[6]) if r[6] else None
            except Exception:
                summary = None
            out.append({"id": r[0], "started_at": r[1], "ended_at": r[2], "duration": r[3],
                        "mode": r[4], "avg_score": r[5], "summary": summary})
        return out

    def previous_session(self, sid):
        """返回同一会话之前最近一次已完成会话（用于历史对比），无则 None。"""
        sess = self.get_session(sid)
        if sess is None or sess.get("started_at") is None:
            return None
        with self._lock:
            cur = self._conn.execute(
                "SELECT id FROM sessions WHERE avg_score IS NOT NULL AND started_at < ? "
                "ORDER BY started_at DESC LIMIT 1", (sess["started_at"],))
            row = cur.fetchone()
        return self.get_session(row[0]) if row else None

    def get_records(self, sid):
        with self._lock:
            cur = self._conn.execute(
                f"SELECT {', '.join(RECORD_COLS)} FROM records WHERE session_id=? ORDER BY t", (sid,))
            rows = cur.fetchall()
        out = []
        for row in rows:
            rec = dict(zip(RECORD_COLS, row))
            rec["components"] = {
                "gaze": rec.pop("c_gaze"), "head": rec.pop("c_head"),
                "stability": rec.pop("c_stability"), "alertness": rec.pop("c_alertness"),
                "engagement": rec.pop("c_engagement"), "expression": rec.pop("c_expression"),
                "posture": rec.pop("c_posture"),
            }
            out.append(rec)
        return out

    def get_events(self, sid):
        with self._lock:
            cur = self._conn.execute(
                "SELECT t, etype, msg, level FROM events WHERE session_id=? ORDER BY t", (sid,))
            rows = cur.fetchall()
        return [{"t": r[0], "etype": r[1], "msg": r[2], "level": r[3]} for r in rows]

    # ------------------------------------------------------------------
    # AI 学习评价（结构化 JSON 落盘，供仪表盘/报告页读取）
    # ------------------------------------------------------------------
    def save_evaluation(self, sid, payload):
        """保存（或覆盖）一次会话的 AI 评价。"""
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO evaluations(session_id, created_at, engine, payload) "
                "VALUES(?,?,?,?)",
                (sid, time.time(), str(payload.get("engine") or "rule"),
                 json.dumps(payload, ensure_ascii=False)))
            self._conn.commit()

    def get_evaluation(self, sid):
        """读取某次会话的 AI 评价；不存在返回 None。"""
        with self._lock:
            cur = self._conn.execute(
                "SELECT payload FROM evaluations WHERE session_id=?", (sid,))
            row = cur.fetchone()
        if not row:
            return None
        try:
            return json.loads(row[0])
        except Exception:
            return None

    def list_evaluations(self, limit=20):
        """最近的评价列表（按生成时间倒序）。"""
        with self._lock:
            cur = self._conn.execute(
                "SELECT session_id, created_at, engine, payload FROM evaluations "
                "ORDER BY created_at DESC LIMIT ?", (int(limit),))
            rows = cur.fetchall()
        out = []
        for sid, created, eng, payload in rows:
            try:
                d = json.loads(payload)
            except Exception:
                d = {}
            out.append({"session_id": sid, "created_at": created, "engine": eng,
                        "total_score": d.get("total_score"),
                        "grade_label": d.get("grade_label"),
                        "headline": d.get("headline"),
                        "stats": d.get("stats"),
                        # 六维分数（仅 key/label/score），评价页维度趋势与对比用
                        "dimensions": [
                            {"key": x.get("key"), "label": x.get("label"),
                             "score": x.get("score")}
                            for x in (d.get("dimensions") or [])
                            if isinstance(x, dict)]
                        })
        return out

    def delete_session(self, sid):
        with self._lock:
            self._conn.execute("DELETE FROM records WHERE session_id=?", (sid,))
            self._conn.execute("DELETE FROM events WHERE session_id=?", (sid,))
            self._conn.execute("DELETE FROM chapters WHERE session_id=?", (sid,))
            self._conn.execute("DELETE FROM evaluations WHERE session_id=?", (sid,))
            self._conn.execute("DELETE FROM sessions WHERE id=?", (sid,))
            self._conn.commit()
