"""每日学习日报：汇总当天专注数据，支持 SMTP 邮件 / Webhook 推送与定时调度。

配置（环境变量优先，见 config.py）：
  HM_DAILY_ENABLED / HM_DAILY_HOUR / HM_DAILY_MINUTE
  HM_SMTP_HOST / HM_SMTP_PORT / HM_SMTP_USER / HM_SMTP_PASS / HM_SMTP_TO
  HM_WEBHOOK
"""
import contextlib
import smtplib
import threading
import time
from email.header import Header
from email.mime.text import MIMEText

import httpx

from . import achievements


def _date_str(ts):
    return time.strftime("%Y-%m-%d", time.localtime(ts))


def _fmt_min(minutes):
    minutes = max(0, int(round(minutes)))
    if minutes >= 60:
        return "%d 小时 %d 分钟" % (minutes // 60, minutes % 60)
    return "%d 分钟" % minutes


class DailyNotifier:
    def __init__(self, cfg, store):
        self.cfg = cfg
        self.store = store
        self._stop = threading.Event()
        self._thread = None
        self.last_sent = None          # 最近一次成功发送（status 展示用）
        self.last_daily_sent = None    # 日报去重键（YYYY-MM-DD），与周报 "YYYY-Wxx" 分离
        self._last_error = None

    # ------------------------------------------------------------------
    def configured(self):
        has_mail = bool(self.cfg.smtp_host and self.cfg.smtp_to)
        return has_mail or bool(self.cfg.webhook_url)

    def start(self):
        if self._thread is not None or not self.cfg.daily_report_enabled:
            return False
        self._thread = threading.Thread(target=self._loop, name="daily-notifier", daemon=True)
        self._thread.start()
        return True

    def stop(self):
        self._stop.set()

    def _loop(self):
        while not self._stop.wait(30.0):
            if not self.cfg.daily_report_enabled:
                continue
            lt = time.localtime()
            today = _date_str(time.time())
            if lt.tm_hour < int(self.cfg.daily_report_hour):
                continue
            if lt.tm_hour == int(self.cfg.daily_report_hour) and lt.tm_min < int(self.cfg.daily_report_minute):
                continue
            if self.last_daily_sent == today:
                continue
            # build_report 同样可能因 DB 抖动抛错：必须兜住，否则调度线程
            # 静默死亡，此后每日日报永久停发且无任何状态暴露
            try:
                # 当天没有任何专注数据则跳过
                report = self.build_report(today)
                if report["sessions"] <= 0:
                    self.last_daily_sent = today
                    continue
                self.send(report=report)
                self.last_daily_sent = today
            except Exception as exc:
                self._last_error = "%s" % exc

    # ------------------------------------------------------------------
    def build_report(self, day=None, now=None):
        now = now or time.time()
        day = day or _date_str(now)
        sessions = []
        for s in self.store.list_sessions_with_summary(400):
            if not s.get("started_at") or not s.get("summary"):
                continue
            if _date_str(float(s["started_at"])) != day:
                continue
            sessions.append(s)

        focus_min = 0.0
        distracted_min = 0.0
        scores = []
        best = None
        total_fun = 0.0
        confusion_events = 0
        risk_events = 0
        for s in sessions:
            summary = s.get("summary") or {}
            states = summary.get("state_time") or {}
            focus_min += float(states.get("focused", 0.0)) / 60.0
            distracted_min += float(states.get("distracted", 0.0)) / 60.0
            if s.get("avg_score") is not None:
                scores.append(float(s["avg_score"]))
            total_fun += float((summary.get("desktop") or {}).get("fun_time", 0.0)) / 60.0
            confusion_events += int(summary.get("confused_events") or 0)
            risk_events += int(summary.get("risk_events") or 0)
            if best is None or float(s.get("avg_score") or 0.0) > float(best.get("avg_score") or 0.0):
                best = s

        ach = achievements.overview(self.store, self.cfg, now=now)
        avg_score = round(sum(scores) / len(scores), 1) if scores else None
        lines = [
            "慧眸认知 · 每日学习日报（%s）" % day,
            "",
            "学习时长：%s（专注 %s）" % (_fmt_min(sum(s.get("duration") or 0.0 for s in sessions) / 60.0), _fmt_min(focus_min)),
            "有效会话：%d 次" % len(sessions),
            "平均专注分：%s" % ("%.1f 分" % avg_score if avg_score is not None else "暂无"),
            "分心时长：%s" % _fmt_min(distracted_min),
            "娱乐时长：%s" % _fmt_min(total_fun),
            "困惑提醒：%d 次" % confusion_events,
            "分心预警：%d 次" % risk_events,
            "连续学习：%d 天" % ach["streak_days"],
            "本周目标：%s / %s（%d%%）" % (
                _fmt_min(ach["week"]["focus_minutes"]),
                _fmt_min(ach["week"]["goal_minutes"]),
                int(round(ach["week"]["progress"] * 100)),
            ),
            "成就徽章：%d / %d" % (ach["earned"], ach["total"]),
        ]
        if best is not None:
            lines.append("最佳会话：%s，平均 %.1f 分" % (best["id"], float(best["avg_score"] or 0.0)))
        unearned = [b["name"] for b in ach["badges"] if not b["earned"]]
        if unearned:
            lines.append("待解锁：%s" % "、".join(unearned[:3]))
            lines.append("")
            lines.append("建议：明天优先完成一次 25 分钟深度专注，离新徽章更近一步。")
        text = "\n".join(lines)
        return {
            "day": day,
            "sessions": len(sessions),
            "duration_minutes": round(sum(s.get("duration") or 0.0 for s in sessions) / 60.0, 1),
            "focus_minutes": round(focus_min, 1),
            "distracted_minutes": round(distracted_min, 1),
            "fun_minutes": round(total_fun, 1),
            "avg_score": avg_score,
            "confusion_events": confusion_events,
            "risk_events": risk_events,
            "achievements": {
                "earned": ach["earned"], "total": ach["total"],
                "streak_days": ach["streak_days"], "week": ach["week"],
            },
            "text": text,
            "subject": "慧眸认知日报 %s：专注 %s，均分 %s" % (
                day, _fmt_min(focus_min),
                "%.0f" % avg_score if avg_score is not None else "--"),
        }

    # ------------------------------------------------------------------
    def build_weekly_report(self, now=None):
        """注意力周报（近 7 天 vs 上一周）纯文本版：复用 weekly.build_weekly，
        供 /weekly 页「发送到邮箱/Webhook」使用。"""
        from .report import weekly as weekly_mod

        payload = weekly_mod.build_weekly(self.store, now=now)
        wk = payload.get("week") or {}
        pv = payload.get("prev") or {}

        def plain(html):
            return html.replace("<b>", "").replace("</b>", "")

        lines = ["慧眸认知 · 注意力周报（近 7 天 vs 上一周）", ""]
        lines.append("本周学习：%s（专注 %s）" % (_fmt_min(wk.get("minutes", 0.0)),
                                                _fmt_min(wk.get("focus_minutes", 0.0))))
        if pv.get("minutes"):
            d = float(wk.get("minutes", 0.0)) - float(pv.get("minutes", 0.0))
            lines.append("时长对比：较上周%s%s" % ("增加" if d >= 0 else "减少", _fmt_min(abs(d))))
        if wk.get("avg_score") is not None:
            lines.append("平均注意力：%.1f 分" % float(wk["avg_score"]))
        lines.append("学习天数：%d 天 · 连续学习 %d 天" % (wk.get("active_days", 0),
                                                        payload.get("streak_days", 0)))
        lines.append("")
        lines.append("—— 本周总结 ——")
        for s in payload.get("sentences", []):
            lines.append("· " + plain(s))
        tips = payload.get("tips") or []
        if tips:
            lines.append("")
            lines.append("—— 行动建议 ——")
            for _tone, msg in tips[:3]:
                lines.append("· " + msg)
        best_hour = payload.get("best_hour")
        if best_hour is not None:
            lines.append("")
            lines.append("黄金时段：%02d:00 前后，重要任务可安排在此。" % int(best_hour))
        lines.append("")
        lines.append("详细图表：http://localhost:%d/weekly" % int(getattr(self.cfg, "port", 8012)))
        text = "\n".join(lines)
        focus_min = float(wk.get("focus_minutes", 0.0))
        return {
            "day": time.strftime("%Y-W%W", time.localtime(now or time.time())),
            "sessions": int(wk.get("active_days", 0)),
            "focus_minutes": round(focus_min, 1),
            "text": text,
            "subject": "慧眸认知周报：本周专注 %s" % _fmt_min(focus_min),
        }

    # ------------------------------------------------------------------
    def send(self, report=None, channel="auto"):
        report = report or self.build_report()
        channels = []
        if channel in ("auto", "mail") and self.cfg.smtp_host and self.cfg.smtp_to:
            self._send_mail(report)
            channels.append("mail")
        if channel in ("auto", "webhook") and self.cfg.webhook_url:
            self._send_webhook(report)
            channels.append("webhook")
        if not channels:
            raise RuntimeError("未配置 SMTP 或 Webhook（见 README 环境变量）")
        day = report.get("day")
        self.last_sent = day
        # 只有日报（YYYY-MM-DD）推进日报去重键；周报的 "YYYY-Wxx" 不能写进
        # 同一个字段，否则 _loop 的 `last_sent == today` 永不成立，日报当天重发。
        if isinstance(day, str) and "-W" not in day:
            self.last_daily_sent = day
        self._last_error = None
        return {"ok": True, "channels": channels, "day": self.last_sent}

    def _send_mail(self, report):
        msg = MIMEText(report["text"], "plain", "utf-8")
        msg["Subject"] = Header(report["subject"], "utf-8")
        msg["From"] = self.cfg.smtp_user or self.cfg.smtp_to
        msg["To"] = self.cfg.smtp_to
        host, port = self.cfg.smtp_host, int(self.cfg.smtp_port)
        if port == 465:
            server = smtplib.SMTP_SSL(host, port, timeout=15)
        else:
            server = smtplib.SMTP(host, port, timeout=15)
            try:
                server.starttls()
            except Exception as exc:
                # STARTTLS 失败后继续明文连接会把口令明文出网：带账号时直接报错
                if self.cfg.smtp_user:
                    raise RuntimeError(
                        "SMTP 服务器不支持 STARTTLS（端口 %s），拒绝明文发送登录口令：%s"
                        % (port, exc)) from exc
        try:
            if self.cfg.smtp_user:
                server.login(self.cfg.smtp_user, self.cfg.smtp_pass)
            server.sendmail(msg["From"], [self.cfg.smtp_to], msg.as_string())
        finally:
            with contextlib.suppress(Exception):
                server.quit()

    def _send_webhook(self, report):
        payload = {k: v for k, v in report.items() if k != "text"}
        payload["text"] = report["text"]
        httpx.post(self.cfg.webhook_url, json=payload,
                   headers={"Content-Type": "application/json; charset=utf-8"},
                   timeout=15).raise_for_status()

    # ------------------------------------------------------------------
    def status(self):
        return {
            "configured": self.configured(),
            "enabled": bool(self.cfg.daily_report_enabled),
            "schedule": "%02d:%02d" % (int(self.cfg.daily_report_hour), int(self.cfg.daily_report_minute)),
            "mail": bool(self.cfg.smtp_host and self.cfg.smtp_to),
            "webhook": bool(self.cfg.webhook_url),
            "last_sent": self.last_sent,
            "last_error": self._last_error,
        }

