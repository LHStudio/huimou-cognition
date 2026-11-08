"""慧眸认知 - 残留进程清理

用法:
    python stop.py                # 停止本机所有慧眸实例
    python stop.py --port 8012    # 只停止占用指定端口的实例
    python stop.py --dry-run      # 只列出会停哪些进程

背景:
    上一次运行的慧眸进程若未正常退出，会一直占着端口（典型表现：
    "端口 8012 已被占用"）。本脚本把这些残留实例一次性收干净。
"""
import argparse
import contextlib
import json
import os
import signal
import subprocess
import sys
import time

PROJECT_DIR = os.path.dirname(os.path.abspath(__file__))


def _norm(text):
    return (text or "").replace("\\", "/").lower()


def _list_processes():
    """列出候选进程：{'pid', 'parent', 'cmd'}。"""
    if sys.platform == "win32":
        ps = (
            "Get-CimInstance Win32_Process | ForEach-Object { "
            "[PSCustomObject]@{ pid=$_.ProcessId; parent=$_.ParentProcessId; cmd=$_.CommandLine } } "
            "| ConvertTo-Json -Compress"
        )
        try:
            raw = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                capture_output=True, timeout=60,
            ).stdout.decode("utf-8", "ignore").strip()
        except Exception:
            return []
        if not raw:
            return []
        try:
            data = json.loads(raw)
        except ValueError:
            return []
        if isinstance(data, dict):
            data = [data]
        return [
            {"pid": int(d.get("pid")), "parent": d.get("parent"), "cmd": d.get("cmd") or ""}
            for d in data if d.get("pid")
        ]

    out = []
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        try:
            with open("/proc/%s/cmdline" % entry, "rb") as fh:
                cmd = fh.read().replace(b"\x00", b" ").decode("utf-8", "ignore").strip()
        except OSError:
            continue
        if cmd:
            out.append({"pid": int(entry), "parent": None, "cmd": cmd})
    return out


def _parse_netstat(text, port):
    """从 netstat -ano 文本中找监听 port 的 PID（无匹配返回 None）。"""
    for line in text.splitlines():
        parts = line.split()
        if len(parts) < 5 or parts[0].upper() != "TCP":
            continue
        if parts[3].upper() not in ("LISTENING", "侦听"):
            continue
        if parts[1].rsplit(":", 1)[-1] == str(port):
            try:
                return int(parts[4])
            except ValueError:
                return None
    return None


def _listen_pid(port):
    """监听该端口的 PID（Windows 用 netstat，POSIX 用 ss/lsof）。"""
    if sys.platform == "win32":
        try:
            raw = subprocess.run(
                ["netstat", "-ano", "-p", "TCP"], capture_output=True, timeout=15
            ).stdout
        except Exception:
            return None
        # 中文系统状态列「侦听」是 GBK 字节，utf-8 解码会整行丢失导致永远找不到
        # 端口；照 run.py 的做法双解码重试（西文系统第一次即命中）。
        for enc in ("utf-8", "gbk"):
            pid = _parse_netstat(raw.decode(enc, "ignore"), port)
            if pid is not None:
                return pid
        return None

    for cmd in (["ss", "-ltnpH"], ["lsof", "-nP", "-iTCP:%d" % port, "-sTCP:LISTEN", "-t"]):
        try:
            raw = subprocess.run(cmd, capture_output=True, timeout=15).stdout.decode("utf-8", "ignore")
        except Exception:
            continue
        # ss 的 Recv-Q/Send-Q 也是纯数字，只有 users:(("proc",pid=1234,fd=5))
        # 里的 pid= 才是进程号；lsof -t 直接输出 PID 行。只认这两种形态，
        # 不把队列长度 0 误当 PID（旧实现 replace("pid="," ").split() 会踩）。
        for line in raw.splitlines():
            if "pid=" in line:
                for seg in line.split("pid=")[1:]:
                    digits = ""
                    for ch in seg:
                        if ch.isdigit():
                            digits += ch
                        else:
                            break
                    if digits:
                        return int(digits)
            elif line.strip().isdigit():
                return int(line.strip())
    return None


def _kill(pid):
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, timeout=30)
    else:
        with contextlib.suppress(OSError):
            os.kill(pid, signal.SIGTERM)


def _targets(port=None):
    """要停止的进程：优先按端口精确定位，否则按项目路径匹配本项目的实例。"""
    procs = _list_processes()
    if port:
        pid = _listen_pid(port)
        hits = [p for p in procs if p["pid"] == pid] if pid else []
        if hits:
            return hits
        return []

    marker = _norm(PROJECT_DIR)
    # 桌面应用启动器是 run_app.py（不含 "run.py" 子串）：无端口时也要能按路径
    # 停掉它，否则「关闭桌面应用」会留下僵尸壳进程占着浏览器配置目录。
    return [p for p in procs if marker in _norm(p["cmd"])
            and ("run.py" in _norm(p["cmd"]) or "run_app.py" in _norm(p["cmd"]))]


def main():
    ap = argparse.ArgumentParser(description="停止残留的慧眸实例")
    ap.add_argument("--port", type=int, default=None, help="只停止占用该端口的实例")
    ap.add_argument("--dry-run", action="store_true", help="只列出，不真正停止")
    args = ap.parse_args()

    hits = _targets(args.port)
    if not hits:
        print("[提示] 没有找到残留的慧眸实例。")
        return 0

    print("发现 %d 个残留实例：" % len(hits))
    for p in hits:
        print("  PID %-6s %s" % (p["pid"], p["cmd"]))

    if args.dry_run:
        return 0

    for p in hits:
        _kill(p["pid"])

    time.sleep(1.0)
    still = [p["pid"] for p in hits if any(q["pid"] == p["pid"] for q in _list_processes())]
    if still:
        print("[警告] 仍有进程未退出: %s（可稍后重试或手动结束）" % ", ".join(map(str, still)))
    else:
        print("[完成] 残留实例已全部停止。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
