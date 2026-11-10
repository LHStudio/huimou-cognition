"""慧眸认知 - 启动入口

用法:
    python run.py                  # 摄像头模式（默认）
    python run.py --demo           # 演示模式（无需摄像头）
    python run.py --demo --demo-speed 10 --port 8012
"""
import argparse
import contextlib
import errno
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
import webbrowser

import config as app_config

# CREATE_NO_WINDOW：由桌面启动器（pythonw）拉起时，netstat/powershell/taskkill
# 等控制台子进程会新建可见 CMD 窗口，必须显式压制
_NOWIN = 0x08000000 if sys.platform == "win32" else 0


BANNER = r"""
  _   _ _   _ ___ __  __  ___  ____
 | | | | | | |_ _|  \/  |/ _ \|  _ \   慧眸认知
 | |_| | |_| || || |\/| | | | | | | |  HuiMou Cognition
 |  _  |  _  || || |  | | |_| | |_| |  基于视觉注意力估计与
 |_| |_|_| |_|___|_|  |_|\___/|____/   多模态行为分析的学习状态感知
"""


def parse_args():
    p = argparse.ArgumentParser(description="慧眸认知 · 智能学习状态感知系统")
    p.add_argument("--demo", action="store_true", help="演示模式（无需摄像头，生成模拟数据）")
    p.add_argument("--demo-speed", type=float, default=1.0, help="演示时间加速倍率（默认 1.0）")
    p.add_argument("--camera", type=int, default=0, help="摄像头索引（默认 0）")
    p.add_argument("--host", type=str, default="127.0.0.1",
                   help="监听地址（0.0.0.0 = 允许局域网内手机/平板访问）")
    p.add_argument("--port", type=int, default=8012, help="端口（默认 8012）")
    p.add_argument("--restart", action="store_true",
                   help="端口被旧的慧眸实例占用时，自动停止该实例后继续启动")
    p.add_argument("--no-browser", action="store_true", help="不自动打开浏览器")
    p.add_argument("--token", type=str, default="",
                   help="LAN 访问令牌（等价于环境变量 HM_LAN_TOKEN）："
                        "设置后局域网访问需 URL ?token=<令牌> 或 X-HM-Token 头")
    return p.parse_args()


def build_config(args):
    cfg = app_config.Config()
    cfg.demo = args.demo
    cfg.demo_speed = max(0.1, args.demo_speed)
    cfg.camera_index = args.camera
    cfg.host = args.host
    cfg.port = args.port
    if args.token:
        cfg.lan_token = args.token
    cfg.open_browser = not args.no_browser
    # 设置页保存的 LLM 配置优先于 .env（非空才覆盖；空值=未在界面设置，走 env 兜底）
    try:
        from backend import app_settings
        s = app_settings.get_settings()
        if s.get("llm_base_url"):
            cfg.llm_base_url = s["llm_base_url"]
        if s.get("llm_api_key"):
            cfg.llm_api_key = s["llm_api_key"]
        if s.get("llm_model"):
            cfg.llm_model = s["llm_model"]
    except Exception:
        pass
    return cfg


def _lan_ip():
    """探测本机局域网 IP（用于手机/平板访问，体现 B/S 网络化部署）。"""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return None


def _port_free(host, port):
    """端口预检：被占用时提前给出可操作提示，而不是等 uvicorn 打出英文堆栈。"""
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if sys.platform != "win32":
            # 与 asyncio 服务端行为一致，避免 TIME_WAIT 误报
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        probe.bind((host, port))
        return True
    except OSError:
        return False
    finally:
        probe.close()


def _listen_pid(port):
    """查出监听该端口的进程 PID（无依赖实现，失败返回 None）。"""
    if sys.platform == "win32":
        try:
            raw = subprocess.run(
                ["netstat", "-ano", "-p", "TCP"],
                capture_output=True, timeout=15, creationflags=_NOWIN,
            ).stdout
        except Exception:
            return None
        # 中文系统状态列输出「侦听」（GBK 字节）：utf-8 解码会变乱码导致整行
        # 匹配不上，--restart 的自动清理随之失效。先按 utf-8 试，找不到
        # LISTENING/侦听 行再用 GBK 重解一遍（西文系统第一次即命中）。
        for enc in ("utf-8", "gbk"):
            pid = _parse_netstat(raw.decode(enc, "ignore"), port)
            if pid is not None:
                return pid
        return None

    # Linux / macOS
    for cmd in (["ss", "-ltnpH"], ["lsof", "-nP", "-iTCP:%d" % port, "-sTCP:LISTEN", "-t"]):
        try:
            raw = subprocess.run(cmd, capture_output=True, timeout=15).stdout.decode("utf-8", "ignore")
        except Exception:
            continue
        # ss 输出里 Recv-Q/Send-Q 等列也是纯数字，只有 users:(("proc",pid=1234,fd=5))
        # 里的 pid= 才是进程号；先按 users: 过滤行再提取，避免把队列长度 0 当 PID
        for line in raw.splitlines():
            if "pid=" not in line:
                continue
            for seg in line.split("pid=")[1:]:
                digits = ""
                for ch in seg:
                    if ch.isdigit():
                        digits += ch
                    else:
                        break
                if digits:
                    return int(digits)
    return None


def _parse_netstat(text, port):
    """从 netstat -ano 文本中找监听 port 的 PID（无匹配返回 None）。"""
    for line in text.splitlines():
        parts = line.split()
        if len(parts) < 5 or parts[0].upper() != "TCP":
            continue
        # 状态列在中文系统上是“侦听”，英文是 LISTENING
        if parts[3].upper() not in ("LISTENING", "侦听"):
            continue
        local = parts[1].rsplit(":", 1)[-1]
        if local == str(port):
            try:
                return int(parts[4])
            except ValueError:
                return None
    return None


def _process_info(pid):
    """取进程的名称 / 命令行 / 启动时间，用于生成可执行的排障提示。"""
    info = {"pid": pid, "name": None, "cmdline": None, "started": None}
    if sys.platform == "win32":
        # 用 ForEach-Object 手工格式化 CreationDate，避免 PowerShell 5 的
        # ConvertTo-Json 把 DateTime 序列化成 /Date(...)/ 这种不可读形式
        ps = (
            "Get-CimInstance Win32_Process -Filter 'ProcessId=%d' | ForEach-Object { "
            "[PSCustomObject]@{ pid=$_.ProcessId; name=$_.Name; "
            "started=$_.CreationDate.ToString('yyyy-MM-dd HH:mm:ss'); cmd=$_.CommandLine } } "
            "| ConvertTo-Json -Compress" % pid
        )
        try:
            raw = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                capture_output=True, timeout=30, creationflags=_NOWIN,
            ).stdout.decode("utf-8", "ignore").strip()
            data = json.loads(raw) if raw else {}
            if isinstance(data, list):
                data = data[0] if data else {}
            info["name"] = data.get("name")
            info["cmdline"] = data.get("cmd")
            info["started"] = data.get("started")
        except Exception:
            pass
    else:
        try:
            with open("/proc/%d/cmdline" % pid, "rb") as fh:
                info["cmdline"] = fh.read().replace(b"\x00", b" ").decode("utf-8", "ignore").strip()
        except Exception:
            pass
    return info


def _port_owner(port):
    """端口占用者信息：{'pid', 'name', 'cmdline', 'started'}，取不到时返回 None。"""
    pid = _listen_pid(port)
    if not pid:
        return None
    return _process_info(pid)


def _probe_huimou(port, host="127.0.0.1"):
    """端口上的服务是否就是慧眸本身：用 /api/health 的返回体判定。"""
    try:
        import urllib.request
        with urllib.request.urlopen("http://%s:%d/api/health" % (host, port), timeout=3) as resp:
            if resp.status != 200:
                return False
            data = json.loads(resp.read().decode("utf-8", "ignore"))
        return isinstance(data, dict) and "ok" in data and ("version" in data or "mode" in data)
    except Exception:
        return False


def _probe_health_mode(port, host="127.0.0.1"):
    """查占用端口的慧眸实例运行模式：True=演示 / False=摄像头 / None=探测失败。

    用于识别「验证用 --demo 实例残留顶着默认端口、正常启动却被浏览器劫持成
    演示数据流」。token 鉴权开启时 /api/health 可能 401，此时保守返回 None。
    """
    try:
        import urllib.request
        with urllib.request.urlopen("http://%s:%d/api/health" % (host, port), timeout=3) as resp:
            if resp.status != 200:
                return None
            data = json.loads(resp.read().decode("utf-8", "ignore"))
        if isinstance(data, dict) and "demo" in data:
            return bool(data["demo"])
    except Exception:
        pass
    return None


def _stale_replace_reason(restart, old_demo, want_demo):
    """是否自动替换端口上的旧慧眸实例：返回原因字符串，None=不替换。

    restart：用户显式 --restart；old_demo：旧实例模式（True/False/None=未知）；
    want_demo：本次启动是否演示模式。模式不一致时自动替换，避免残留演示实例
    把正常启动的浏览器劫持成「演示模式 · 模拟数据流」，无需手动加 --restart。
    """
    if restart:
        return "--restart"
    if old_demo is not None and bool(old_demo) != bool(want_demo):
        old_name = "演示模式" if old_demo else "摄像头模式"
        new_name = "演示模式" if want_demo else "摄像头模式"
        return "模式不一致（旧实例%s / 本次%s）" % (old_name, new_name)
    return None


def _is_huimou_instance(info, port):
    """只认自家 run.py 实例，避免误杀无关程序。

    监听进程的命令行可能只写着 "python.exe run.py"（不含项目路径），
    这时改用 /api/health 探测端口上的服务是否就是慧眸。
    """
    cmd = (info.get("cmdline") or "").lower()
    if "run.py" not in cmd:
        return False
    if "huimou" in cmd:
        return True
    return _probe_huimou(port)


def _terminate(pid):
    """停止进程（Windows 用 taskkill 连带子进程）。"""
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True,
                       timeout=30, creationflags=_NOWIN)
    else:
        with contextlib.suppress(OSError):
            os.kill(pid, signal.SIGTERM)


def _wait_port_free(host, port, timeout=10.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if _port_free(host, port):
            return True
        time.sleep(0.4)
    return _port_free(host, port)


def _kill_hint(pid):
    return "taskkill /PID %d /T /F" % pid if sys.platform == "win32" else "kill %d" % pid


def main():
    args = parse_args()
    cfg = build_config(args)
    cfg.ensure_dirs()

    try:
        print(BANNER)
    except UnicodeEncodeError:  # 老终端编码兜底
        print("HuiMou Cognition v%s" % cfg.version)

    mode = "演示模式（模拟数据）" if cfg.demo else "摄像头模式"
    url = f"http://{cfg.host}:{cfg.port}"
    print(f"  版本 v{cfg.version} · {mode}")
    print(f"  仪表盘地址: {url}")
    lan = _lan_ip()
    if lan:
        if cfg.host in ("0.0.0.0", "::"):
            print(f"  局域网访问: http://{lan}:{cfg.port} （同一网络下手机/平板可直接打开）")
        elif cfg.host in ("127.0.0.1", "localhost"):
            print(f"  局域网共享: 加 --host 0.0.0.0 后可用 http://{lan}:{cfg.port} 多设备访问")
    if cfg.demo:
        print(f"  演示倍速: x{cfg.demo_speed}")
    print(f"  学习小组: {url}/group 创建小组后，同 WiFi 的同学打开该页自动发现、一键加入（只同步数值）")
    print("  按 Ctrl+C 停止服务\n")

    if cfg.open_browser:
        def _open():
            time.sleep(1.2)
            with contextlib.suppress(Exception):
                webbrowser.open(url)
        threading.Thread(target=_open, daemon=True).start()

    try:
        import uvicorn
    except ImportError:
        print("[错误] 缺少依赖 uvicorn/fastapi，请先执行: pip install -r requirements.txt")
        sys.exit(1)

    if not _port_free(cfg.host, cfg.port):
        owner = _port_owner(cfg.port)
        print(f"[错误] 端口 {cfg.port} 已被占用（常见原因：上次运行的慧眸进程尚未退出）。")
        if owner:
            detail = " | ".join(x for x in (owner.get("name"), owner.get("cmdline")) if x)
            if owner.get("started"):
                detail = (detail + " | 启动于 " + owner["started"]).strip(" |")
            print(f"       占用进程: PID {owner['pid']}" + (f" · {detail}" if detail else ""))
        # 旧实例若是遗留的演示模式而本次要正常启动（或反之），直接自动替换，
        # 否则浏览器会被旧实例劫持成「演示模式 · 模拟数据流」。
        old_demo = _probe_health_mode(cfg.port)
        reason = _stale_replace_reason(args.restart, old_demo, cfg.demo) if owner else None
        if reason and owner and _is_huimou_instance(owner, cfg.port):
            print(f"       {reason}：正在停止旧的慧眸进程 PID {owner['pid']} ...")
            _terminate(owner["pid"])
            if _wait_port_free(cfg.host, cfg.port):
                print("       端口已释放，继续启动。\n")
            else:
                print(f"[错误] 停止旧进程后端口 {cfg.port} 仍被占用，请手动处理后重试。")
                sys.exit(1)
        else:
            if owner:
                print(f"       停止命令: {_kill_hint(owner['pid'])}")
            print(f"       关闭旧进程后重试，或换端口启动：python run.py --port {cfg.port + 1}")
            if not args.restart:
                print("       或加 --restart 让程序自动停止旧的慧眸实例后重启")
            sys.exit(1)

    from backend.app import create_app

    app = create_app(cfg)
    try:
        uvicorn.run(app, host=cfg.host, port=cfg.port, log_level="info")
    except KeyboardInterrupt:
        pass
    except OSError as exc:  # 兜底：预检通过后端口被抢等竞态
        code = getattr(exc, "winerror", None) or exc.errno
        if code in (errno.EADDRINUSE, errno.EACCES, 10013, 10048):
            print(f"[错误] 端口 {cfg.port} 被占用，请换端口启动：python run.py --port {cfg.port + 1}")
            sys.exit(1)
        raise


if __name__ == "__main__":
    main()
