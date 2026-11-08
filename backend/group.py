"""学习小组：同一 WiFi 下多人学习排名（无需公网、无需云端、无需手输地址）。

架构（后端到后端，隐私友好）：
- 组长在本机创建小组，得到 4 位小组码，本机成为"上报服务器"。
- 每位成员仍在自己的电脑上运行慧眸认知（自己的摄像头/演示模式），
  由成员端后台线程每 5 秒把"注意力分数 + 状态 + 专注时长"等数值
  上报到组长电脑（局域网 HTTP），不传输任何画面/视频/窗口内容。
- 组长端内存中汇总各成员数值，提供排行榜接口与页面。

局域网自动发现（免手输 IP/端口）：
- 每台运行中的系统都会在 UDP 端口（默认 45888）监听发现探针；
  已创建小组的机器收到探针后，回复 {小组码, 组长昵称, 在线人数, Web 端口}；
- 成员端向广播地址（255.255.255.255 / 各网段 .255 / 本机回环）发送探针，
  收齐回复即得到"附近所有可加入的小组"列表，一键加入；
- 探针只交换上述元数据，不包含任何学习数据、画面或个人信息。
"""
import contextlib
import json
import random
import socket
import sqlite3
import threading
import time
import uuid
from datetime import date, timedelta

import httpx

DISCOVERY_MAGIC = "HUIMOU-COGNITION-DISCOVERY-1"
DISCOVERY_APP_ID = "huimou-cognition"
DISCOVERY_PORT_DEFAULT = 45888

# 成员上报 stats 的字段白名单：只接受这些键并强转类型，
# 防止脏数据（如 score="abc"）打瘫排行榜排序，或借 stats 展开覆盖 name/online 等身份字段
_STATS_FLOAT_KEYS = ("score", "focus_streak", "study_time", "fun_time")
_STATS_STR_KEYS = ("state", "state_key")
_STATS_BOOL_KEYS = ("session_active", "demo")


def _finite_float(v, default=0.0):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return default
    if f != f or f in (float("inf"), float("-inf")):
        return default
    return f


def sanitize_stats(stats):
    """成员上报数值白名单过滤：仅保留已知字段并强转类型，其余一律丢弃。"""
    if not isinstance(stats, dict):
        return {}
    out = {k: round(_finite_float(stats.get(k)), 1) for k in _STATS_FLOAT_KEYS}
    out.update({k: str(stats.get(k) or "")[:24] for k in _STATS_STR_KEYS})
    out.update({k: bool(stats.get(k)) for k in _STATS_BOOL_KEYS})
    return out


def _now():
    return time.time()


def _coerce_name(v, default="同学", limit=12):
    """成员/组长昵称强转：非字符串（数字/对象/数组）一律安全转文本，防 API 500。"""
    if v is None:
        return default
    if isinstance(v, (dict, list, set, tuple)):
        return default
    try:
        s = str(v).strip()[:limit]
    except Exception:
        return default
    return s or default


def _coerce_member_id(v, limit=32):
    """成员 ID 强转：必须是可作字典键的标量；容器类型直接判无效。"""
    if v is None or isinstance(v, (dict, list, set, tuple)):
        return ""
    try:
        return str(v).strip()[:limit]
    except Exception:
        return ""


def local_ips():
    """本机所有非回环 IPv4 地址（用于识别"自己"和推导网段广播地址）。"""
    ips = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip and not ip.startswith("127."):
                ips.add(ip)
    except Exception:
        pass
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))  # UDP connect 不发包，仅让系统选路
        ips.add(s.getsockname()[0])
        s.close()
    except Exception:
        pass
    return ips


def _probe_targets(port):
    """广播目标：255.255.255.255 + 每个本机网段的 .255 + 回环（本机多实例演示）。"""
    targets = {"255.255.255.255", "127.0.0.1"}
    for ip in local_ips():
        parts = ip.split(".")
        if len(parts) == 4:
            targets.add(".".join(parts[:3] + ["255"]))
    return [(t, port) for t in targets]


class GroupDiscoveryResponder(threading.Thread):
    """组长（或任意实例）的发现应答线程：已建组时响应探针。"""

    def __init__(self, port=DISCOVERY_PORT_DEFAULT, info_fn=None):
        super().__init__(name="huimou-discovery", daemon=True)
        self.port = int(port or DISCOVERY_PORT_DEFAULT)
        self.info_fn = info_fn or (dict)
        self.instance_id = uuid.uuid4().hex[:12]
        self._stop = threading.Event()
        self.sock = None
        self.ready = False

    def stop(self):
        self._stop.set()
        try:
            if self.sock is not None:
                self.sock.close()
        except Exception:
            pass

    def run(self):
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            s.settimeout(0.5)
            s.bind(("", self.port))
            self.sock = s
            self.ready = True
        except Exception:
            return
        probe = DISCOVERY_MAGIC.encode("utf-8")
        while not self._stop.is_set():
            try:
                data, addr = s.recvfrom(1024)
            except TimeoutError:
                continue
            except Exception:
                break
            if data.strip() != probe:
                continue
            try:
                info = self.info_fn() or {}
                code = str(info.get("code") or "").upper()
                if len(code) != 4:
                    continue  # 未创建小组的机器不应答
                payload = {
                    "app": DISCOVERY_APP_ID,
                    "v": 1,
                    "instance": self.instance_id,
                    "name": str(info.get("name") or "组长")[:12],
                    "code": code,
                    "members": int(info.get("members") or 0),
                    "port": int(info.get("port") or 0),
                }
                s.sendto(json.dumps(payload, ensure_ascii=False).encode("utf-8"), addr)
            except Exception:
                continue


def discover_groups(timeout=1.6, port=DISCOVERY_PORT_DEFAULT, my_instance=""):
    """广播探针并收集附近的小组；标记 self 项（本机实例）。"""
    timeout = max(0.4, min(4.0, float(timeout or 1.6)))
    port = int(port or DISCOVERY_PORT_DEFAULT)
    results = []
    s = None
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        s.settimeout(0.25)
        probe = DISCOVERY_MAGIC.encode("utf-8")
        for target in _probe_targets(port):
            for _ in range(2):  # 发两遍，降低丢包概率
                with contextlib.suppress(Exception):
                    s.sendto(probe, target)
        best = {}
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                data, addr = s.recvfrom(2048)
            except TimeoutError:
                continue
            except Exception:
                break
            try:
                obj = json.loads(data.decode("utf-8"))
            except Exception:
                continue
            if not isinstance(obj, dict) or obj.get("app") != DISCOVERY_APP_ID:
                continue
            ip = addr[0]
            inst = str(obj.get("instance") or "")
            # 单条畸形回复（如 members/port 为非数字）只跳过该条，
            # 不能连带清空已收集结果（旧版整函数 except -> results=[]）
            try:
                member_count = int(_finite_float(obj.get("members"), 0))
                web_port = int(_finite_float(obj.get("port"), 0))
            except Exception:
                continue
            # 同一实例可能经多个网卡/回环各回一次，按实例去重
            key = inst or "%s|%s|%s" % (ip, obj.get("code") or "", obj.get("name") or "")
            candidate = {
                "name": str(obj.get("name") or "组长")[:12],
                "code": str(obj.get("code") or "").upper(),
                "members": member_count,
                "ip": ip,
                "port": web_port,
                "host": "%s:%d" % (ip, web_port),
                # 仅按实例号识别"自己"：同机再起一个实例（演示兜底）依然可互相入组
                "self": bool(my_instance) and inst == my_instance,
            }
            prev = best.get(key)
            if prev is None or (prev["ip"].startswith("127.") and not ip.startswith("127.")):
                best[key] = candidate
        results = sorted(best.values(), key=lambda e: (e["self"], e["name"]))
    except Exception:
        results = []
    finally:
        try:
            if s is not None:
                s.close()
        except Exception:
            pass
    return results


def normalize_host(host):
    """把 10.0.0.2:8000 / http://10.0.0.2:8000 / http://10.0.0.2:8000/ 统一为 http://10.0.0.2:8000"""
    if not isinstance(host, str):
        return ""   # 非字符串（数字/对象/数组）一律视为无效，避免后续 strip 崩溃
    h = host.strip().rstrip("/")
    if not h:
        return ""
    if not h.lower().startswith(("http://", "https://")):
        h = "http://" + h
    return h


class GroupStore:
    """组长端的成员/数值汇总（纯内存，进程退出即清空）。"""

    MEMBER_TTL = 60.0      # 超过该时长未上报视为离线并剔除
    GROUP_TTL = 2 * 3600.0

    def __init__(self):
        self.lock = threading.Lock()
        self.groups = {}

    def create(self, host_name):
        with self.lock:
            self._cleanup_locked()
            for _ in range(20):
                code = "".join(random.choice("ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(4))
                if code not in self.groups:
                    break
            self.groups[code] = {
                "code": code,
                "host_name": _coerce_name(host_name, default="组长"),
                "created": _now(),
                "members": {},
            }
            return code

    def exists(self, code):
        with self.lock:
            return (code or "").upper() in self.groups

    def join(self, code, member_id, name):
        code = (code or "").upper()
        name = _coerce_name(name)
        with self.lock:
            g = self.groups.get(code)
            if g is None:
                return False
            mid = _coerce_member_id(member_id) or uuid.uuid4().hex[:8]
            g["members"][mid] = {
                "member_id": mid,
                "name": name,
                "last_seen": _now(),
                "joined": _now(),
                "stats": {},
            }
            return mid

    def report(self, code, member_id, name, stats):
        code = (code or "").upper()
        mid = _coerce_member_id(member_id)
        if not mid:
            return False
        name = _coerce_name(name, default="")
        with self.lock:
            g = self.groups.get(code)
            if g is None:
                return False
            m = g["members"].get(mid)
            if m is None:
                m = g["members"][mid] = {
                    "member_id": mid, "name": name or "同学",
                    "joined": _now(), "stats": {},
                }
            m["last_seen"] = _now()
            if name:
                m["name"] = name
            m["stats"] = sanitize_stats(stats)
            return True

    def board(self, code, local=None):
        """排行榜；local=(name, stats) 时把组长自己也算作成员。"""
        code = (code or "").upper()
        with self.lock:
            self._cleanup_locked()
            g = self.groups.get(code)
            if g is None:
                return None
            now = _now()
            entries = []
            for m in g["members"].values():
                online = (now - m["last_seen"]) <= 15.0
                entries.append({
                    "name": m["name"],
                    "online": online,
                    "age": round(now - m["last_seen"], 1),
                    **(m.get("stats") or {}),
                })
            if local:
                entries.append({
                    "name": local[0], "online": True, "age": 0.0, **(local[1] or {}),
                })
            entries.sort(key=lambda e: (-float(e.get("score") or 0.0),
                                        -float(e.get("study_time") or 0.0)))
            for i, e in enumerate(entries):
                e["rank"] = i + 1
            return {
                "code": code,
                "host_name": g["host_name"],
                "updated": now,
                "member_count": len(entries),
                "members": entries,
            }

    def _cleanup_locked(self):
        now = _now()
        dead_groups = []
        for code, g in self.groups.items():
            dead = [mid for mid, m in g["members"].items()
                    if now - m["last_seen"] > self.MEMBER_TTL]
            for mid in dead:
                del g["members"][mid]
            if now - g["created"] > self.GROUP_TTL:
                dead_groups.append(code)
        for code in dead_groups:
            del self.groups[code]


class GroupHistory:
    """小组周榜与打卡持久化：按 (小组码, 成员, 自然日) 聚合专注秒数。

    组长端收到成员上报（5s 一次）时，若该成员会话进行中，按距上次上报的
    真实间隔累计当日专注秒数——在 60 秒离线剔除的"实时榜"之外，多一份
    不受在线状态影响的长期记录（周榜 / 连续打卡天数）。
    """

    CHECKIN_S = 600.0   # 单日专注满 10 分钟记一次打卡
    MEMBER_TTL = 60.0   # _last_seen 去重表过期阈值（原 record() 误引用未定义的 self.MEMBER_TTL）

    SCHEMA = """
    CREATE TABLE IF NOT EXISTS group_member_days (
        code TEXT, member_id TEXT, name TEXT, day TEXT,
        focus_s REAL DEFAULT 0, score_sum REAL DEFAULT 0, score_n INTEGER DEFAULT 0,
        last_ts REAL,
        PRIMARY KEY (code, member_id, day)
    );
    CREATE INDEX IF NOT EXISTS idx_group_days ON group_member_days(code, day);
    """

    def __init__(self, db_path):
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False)
        # 与主库同一文件的两个连接并发写时避免 SQLITE_BUSY（WAL 已由主连接开启）
        with contextlib.suppress(sqlite3.Error):
            self._conn.execute("PRAGMA busy_timeout=5000")
        self._conn.executescript(self.SCHEMA)
        self._conn.commit()
        self._last_seen = {}   # (code, member_id) -> (ts, active)：累计真实间隔并防重复上报

    def close(self):
        """关闭本类自持的 SQLite 连接（服务 lifespan 收尾时调用）。

        GroupHistory 与 SessionStore 连的是同一个 DB_PATH、各持一条连接；
        此前 lifespan 只关 store，这条常开连接要等进程退出才释放，反复
        create_app（热重载/测试）会累积句柄。
        """
        with self._lock, contextlib.suppress(Exception):
            self._conn.close()

    def record(self, code, member_id, name, stats, interval=5.0):
        code = (code or "").upper()
        member_id = str(member_id or "")
        if not code or not member_id:
            return
        stats = stats if isinstance(stats, dict) else {}
        active = bool(stats.get("session_active"))
        now = _now()
        # _last_seen 的读-累计-清理与下方 DB 写入共用同一把锁：GroupReporter
        # 后台线程与 join/leave 请求会并发进 record()，无锁读写会丢更新/误读 prev。
        with self._lock:
            prev = self._last_seen.get((code, member_id))
            self._last_seen[(code, member_id)] = (now, active)
            # 顺手清理过期的上次上报记录：成员换名/重启会换 member_id，
            # 只增不减会让该字典在长挂机进程里持续膨胀
            if len(self._last_seen) > 64:
                self._last_seen = {k: v for k, v in self._last_seen.items()
                                   if now - v[0] < self.MEMBER_TTL}
        add_s = 0.0
        if active:
            if prev is None or not prev[1]:
                # 首次上报 / 由非学习转为学习：无法得知会话确切起点，按一个上报周期估算
                add_s = interval
            else:
                gap = now - prev[0]
                add_s = 0.0 if gap < 2.0 else min(30.0, gap)
        score = _finite_float(stats.get("score"))
        counted = active and add_s > 0
        day = time.strftime("%Y-%m-%d")
        with self._lock:
            self._conn.execute(
                "INSERT INTO group_member_days "
                "(code, member_id, name, day, focus_s, score_sum, score_n, last_ts) "
                "VALUES (?,?,?,?,?,?,?,?) "
                "ON CONFLICT(code, member_id, day) DO UPDATE SET "
                "name=excluded.name, "
                "focus_s=group_member_days.focus_s + excluded.focus_s, "
                "score_sum=group_member_days.score_sum + excluded.score_sum, "
                "score_n=group_member_days.score_n + excluded.score_n, "
                "last_ts=excluded.last_ts",
                (code, member_id, _coerce_name(name)[:12], day, add_s,
                 score if counted else 0.0, 1 if counted else 0, now))
            self._conn.commit()

    def weekly_board(self, code, days=7, now=None):
        """近 N 天周榜：成员维度聚合专注分钟 + 连续打卡天数 + 每日分布。"""
        code = (code or "").upper()
        now = now if now is not None else _now()
        today = date.fromtimestamp(now)
        day_list = [(today - timedelta(days=i)).isoformat() for i in range(days - 1, -1, -1)]
        with self._lock:
            cur = self._conn.execute(
                "SELECT member_id, name, day, focus_s, score_sum, score_n, last_ts "
                "FROM group_member_days WHERE code=? AND day>=?", (code, day_list[0]))
            rows = cur.fetchall()
        members = {}
        for mid, name, day, focus_s, score_sum, score_n, _last_ts in rows:
            m = members.setdefault(mid, {"member_id": mid, "name": name or "同学",
                                         "days": {}, "focus_s": 0.0,
                                         "score_sum": 0.0, "score_n": 0})
            m["name"] = name or m["name"]
            m["days"][day] = m["days"].get(day, 0.0) + float(focus_s or 0.0)
            m["focus_s"] += float(focus_s or 0.0)
            m["score_sum"] += float(score_sum or 0.0)
            m["score_n"] += int(score_n or 0)
        out = []
        for m in members.values():
            today_s = m["days"].get(today.isoformat(), 0.0)
            out.append({
                "member_id": m["member_id"],
                "name": m["name"],
                "week_focus_min": round(m["focus_s"] / 60.0, 1),
                "today_focus_min": round(today_s / 60.0, 1),
                "avg_score": round(m["score_sum"] / m["score_n"], 1) if m["score_n"] else None,
                "streak_days": self._streak(m["days"], today),
                "checked_in_today": today_s >= self.CHECKIN_S,
                "days": [{"date": d, "label": d[5:],
                          "minutes": round(m["days"].get(d, 0.0) / 60.0, 1)}
                         for d in day_list],
            })
        out.sort(key=lambda x: (-x["week_focus_min"], -x["streak_days"], x["name"]))
        for i, e in enumerate(out):
            e["week_rank"] = i + 1
        return {"code": code, "days": days, "checkin_min": self.CHECKIN_S / 60.0,
                "rows": out}

    def _streak(self, days_map, today):
        """连续打卡天数；今天还没学不算断签（从昨天起算）。"""
        checkin = self.CHECKIN_S
        cur = today
        if days_map.get(cur.isoformat(), 0.0) < checkin:
            cur = cur - timedelta(days=1)
        n = 0
        while n < 366 and days_map.get(cur.isoformat(), 0.0) >= checkin:
            n += 1
            cur = cur - timedelta(days=1)
        return n


class GroupReporter(threading.Thread):
    """成员端上报线程：每 interval 秒把本机数值 POST 到组长。"""

    def __init__(self, host_url, code, member_id, name, stats_fn, interval=5.0):
        super().__init__(name="huimou-group", daemon=True)
        self.host_url = normalize_host(host_url)
        self.code = code
        self.member_id = member_id
        self.name = name
        self.stats_fn = stats_fn
        self.interval = interval
        self._stop = threading.Event()
        self.last_error = ""
        self.last_ok = 0.0

    def _post(self, path, payload, timeout=4.0):
        resp = httpx.post(self.host_url + path,
                          json=payload,
                          headers={"Content-Type": "application/json"},
                          timeout=timeout)
        return resp.json()

    def join_now(self):
        """立即上报一次入组请求（同步，抛异常表示失败）。"""
        self._post("/api/group/%s/join" % self.code,
                   {"member_id": self.member_id, "name": self.name})
        self.last_ok = _now()

    def fetch_board(self):
        try:
            resp = httpx.get(self.host_url + "/api/group/%s/board" % self.code, timeout=4.0)
            return resp.json()
        except Exception as e:
            self.last_error = "无法连接组长: %s" % e
            return None

    def stop(self):
        self._stop.set()

    def run(self):
        while not self._stop.is_set():
            try:
                stats = {}
                try:
                    stats = self.stats_fn() or {}
                except Exception:
                    stats = {}
                self._post("/api/group/%s/report" % self.code,
                           {"member_id": self.member_id, "name": self.name, "stats": stats})
                self.last_ok = _now()
                self.last_error = ""
            except Exception as e:
                self.last_error = "上报失败: %s" % e
            for _ in range(int(self.interval * 10)):
                if self._stop.is_set():
                    return
                time.sleep(0.1)
