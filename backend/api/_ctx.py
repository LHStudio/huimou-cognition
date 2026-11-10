"""AppContext：backend/api 各域路由共享资源的注入对象。

由 backend/app.py create_app 持有并构造；域文件 register(ctx) 内解构同名变量。
原来 create_app 内的四个跨域闭包 helper 上沉为方法：
  _discovery_info → discovery_info
  _group_leave_internal → leave_group
  _expr_analyzer → expr_analyzer
  _expression_head_payload → expression_head_payload
"""
from contextlib import suppress


class AppContext:
    """各域路由共享资源的轻量持有者（共享引用 + 上沉的跨域 helper）。"""

    def __init__(self, cfg, store, manager, classroom, pipeline, notifier,
                 group_store, group_history, gstate, app_state):
        self.cfg = cfg
        self.store = store
        self.manager = manager
        self.classroom = classroom
        self.pipeline = pipeline
        self.notifier = notifier
        self.group_store = group_store
        self.group_history = group_history
        self.gstate = gstate
        self.app_state = app_state
        # GroupDiscoveryResponder 实例（create_app 构建 discovery 后注入，
        # 供 group 域 discover_groups 防自答使用）
        self.discovery = None

    def discovery_info(self):
        """局域网发现应答内容：仅小组元数据（码/组长昵称/人数/端口）。"""
        if self.gstate.get("role") != "host" or not self.gstate.get("code"):
            return {"code": None}
        b = self.group_store.board(self.gstate["code"])
        return {"code": self.gstate["code"], "name": self.gstate.get("name") or "组长",
                "members": (b or {}).get("member_count") or 0, "port": self.cfg.port}

    def leave_group(self):
        """退出小组：停掉上报线程并复位组员/组长状态。"""
        rep = self.gstate.get("reporter")
        if rep is not None:
            with suppress(Exception):
                rep.stop()
        self.gstate.update({"role": None, "code": None, "host": None,
                            "member_id": None, "reporter": None, "joined_at": None})

    def agent_services(self):
        """智能体/评价可用的服务（实时状态、动作执行、模型卡片）。"""
        return {
            "live": self.manager.snapshot,
            "start_pomodoro": self.manager.start_pomodoro,
            "model_card": self.manager.predictor.card,
        }

    def expr_analyzer(self):
        """取当前摄像头模式下的表情分析器（演示模式无 analyzer，返回 None）。"""
        analyzer = getattr(self.pipeline, "analyzer", None)
        return getattr(analyzer, "expr", None) if analyzer is not None else None

    def expression_head_payload(self):
        """表情分类头状态：摄像头模式取分析器，演示模式直接读已训练权重文件。"""
        expr = self.expr_analyzer()
        if expr is not None:
            return expr.head_status()
        try:
            import json as _json

            from backend.vision import expression_head as head_mod
            meta = {}
            try:
                with open(head_mod.HEAD_PATH, encoding="utf-8") as f:
                    meta = (_json.load(f) or {}).get("meta") or {}
            except Exception:
                meta = {}
            stats = head_mod.SampleStore().stats()
            fields = ("val_acc", "balanced_acc", "macro_f1", "majority_baseline",
                      "per_class", "confusion", "real_eval", "distill_eval", "human_eval",
                      "public_eval", "public_samples", "public_train_clips",
                      "public_dataset", "rule_dropped", "rule_cap_per_class",
                      "epochs", "human_samples", "real_samples", "trained_at")
            out = {"enabled": bool(getattr(self.cfg, "expression_head_enabled", True)),
                   "ready": bool(meta), "source": meta.get("source", ""),
                   "samples": stats.get("total", 0), "human": stats.get("human", 0),
                   "by_label": stats.get("by_label", {}),
                   "human_by_label": stats.get("human_by_label", {}),
                   "labels": list(head_mod.LABELS),
                   "note": "演示模式无摄像头：不采样、不做人工标注，已训练权重仍可查看"}
            for key in fields:
                out[key] = meta.get(key, ({} if key == "per_class" else None))
            return out
        except Exception:
            return {}
