# -*- coding: utf-8 -*-
"""慧眸认知 - AI 学习评价单元测试（规则评价 + 智能体合并 + 存储）

运行：
    .venv\\Scripts\\python tests\\test_evaluation.py
"""
import json
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from backend import evaluation  # noqa: E402
from backend.storage.session_store import SessionStore  # noqa: E402

PASS = []
FAIL = []


def check(name, cond, detail=""):
    if cond:
        PASS.append(name)
        print("  [PASS] %s %s" % (name, detail))
    else:
        FAIL.append(name)
        print("  [FAIL] %s %s" % (name, detail))


def make_summary(**over):
    """构造一份典型会话统计（各字段与 session_manager 的 summary 口径一致）。"""
    s = {
        "empty": False,
        "duration": 1800.0,
        "avg_score": 78.0,
        "p50_score": 80.0,
        "max_score": 96.0,
        "score_std": 12.0,
        "trend_slope": 0.8,
        "focus_ratio": 0.52,
        "on_screen_ratio": 0.88,
        "distracted_ratio": 0.12,
        "perclos_avg": 0.07,
        "blink_rate_avg": 16.0,
        "yawn_count": 1,
        "longest_focus_s": 780.0,
        "state_time": {"focused": 900.0, "normal": 500.0, "distracted": 220.0,
                       "fatigued": 80.0, "away": 100.0},
        "distracted_events": 6,
        "risk_events": 1,
        "risk_max": 0.71,
        "extra_face_events": 1,
        "confused_events": 2,
        "low_light_ratio": 0.05,
        "brightness_avg": 140.0,
        "input_rate_avg": 42.0,
        "study_time": 1500.0,
        "break_time": 300.0,
        "expression_time": {"confused": 120.0, "bored": 60.0, "happy": 300.0},
        "desktop": {"category_time": {"study": 1200.0, "fun": 200.0, "neutral": 100.0},
                    "fun_time": 200.0, "switches": 8,
                    "top_apps": [{"app": "wps", "s": 900.0}, {"app": "bilibili", "s": 200.0}]},
        "goal": {"target_s": 1500.0, "target_score": 70.0, "achieved_s": 1500.0,
                 "ratio": 1.0, "reached": True},
        "events": [{"t": 300.0, "etype": "distracted_enter", "level": "warn", "msg": "x"}],
        "per_minute": [{"minute": 0, "avg_score": 80.0, "distracted_s": 10.0}],
    }
    s.update(over)
    return s


def fake_store(summary):
    """内存假 store：只需满足 evaluation 用到的接口。"""
    class S:
        def __init__(self):
            self.saved = {}

        def list_sessions_with_summary(self, limit=100):
            return [{"id": "sid-1", "duration": summary.get("duration"),
                     "avg_score": summary.get("avg_score"), "started_at": 1000.0}]

        def get_session(self, sid):
            return {"id": sid, "started_at": 1000.0, "duration": summary.get("duration"),
                    "mode": "demo", "avg_score": summary.get("avg_score"),
                    "summary": summary}

        def save_evaluation(self, sid, payload):
            self.saved[sid] = payload

        def get_evaluation(self, sid):
            return self.saved.get(sid)

        def list_evaluations(self, limit=20):
            return [{"session_id": k, "created_at": 1.0, "engine": v.get("engine"),
                     "total_score": v.get("total_score"),
                     "grade_label": v.get("grade_label"),
                     "headline": v.get("headline")} for k, v in self.saved.items()]
    return S()


def test_rule_evaluation():
    print("[1] 规则评价（六维评分 / 等级 / 亮点 / 问题 / 建议）...")
    store = fake_store(make_summary())
    ev = evaluation.build_rule_evaluation(store, "sid-1")
    check("评价生成成功", ev is not None)
    check("引擎标记为 rule", ev.get("engine") == "rule")
    check("六个维度", len(ev.get("dimensions") or []) == 6,
          str([d["label"] for d in (ev.get("dimensions") or [])]))
    check("维度分数在 0-100", all(0 <= float(d["score"]) <= 100
                                  for d in (ev.get("dimensions") or [])))
    check("维度带解读", all(d.get("detail") for d in (ev.get("dimensions") or [])))
    check("总分在 0-100", 0 <= float(ev["total_score"]) <= 100, str(ev["total_score"]))
    check("等级标签", ev.get("grade_label") in ("优秀", "良好", "待提升", "需改进"),
          str(ev.get("grade_label")))
    check("有总评文案", bool(ev.get("headline")))
    check("亮点非空", len(ev.get("highlights") or []) > 0)
    check("问题非空", len(ev.get("issues") or []) > 0)
    check("建议非空", len(ev.get("actions") or []) > 0)
    check("统计快照", "avg_score" in (ev.get("stats") or {}))
    # 目标达成 → 目标维度应得高分
    goal_dim = next(d for d in ev["dimensions"] if d["key"] == "goal")
    check("目标达成维度高分", float(goal_dim["score"]) >= 90, str(goal_dim["score"]))


def test_poor_session():
    print("[2] 差状态会话（问题项与建议应被触发）...")
    sm = make_summary(avg_score=38.0, focus_ratio=0.12, perclos_avg=0.33,
                      longest_focus_s=40.0, low_light_ratio=0.4, extra_face_events=4,
                      goal={"target_s": 1500.0, "target_score": 70.0, "achieved_s": 300.0,
                            "ratio": 0.2, "reached": False},
                      expression_time={"confused": 400.0, "bored": 500.0, "happy": 0.0})
    store = fake_store(sm)
    ev = evaluation.build_rule_evaluation(store, "sid-1")
    check("总分更低", float(ev["total_score"]) < 60, str(ev["total_score"]))
    joined = " ".join(ev["issues"])
    check("问题提到分心/疲劳/干扰",
          any(k in joined for k in ("分心", "疲劳", "他人")), joined[:60])
    check("问题提到目标未达成", "目标" in joined, joined[:60])
    check("建议给出动作", len(ev["actions"]) >= 2)


def test_expression_seconds():
    print("[3] 表情时长口径（秒 -> 占比）...")
    sm = make_summary(expression_time={"confused": 0.0, "bored": 600.0, "happy": 0.0})
    ev = evaluation.build_rule_evaluation(fake_store(sm), "sid-1")
    emo = next(d for d in ev["dimensions"] if d["key"] == "emotion")
    check("无聊时长换算为分钟", "10.0" in emo["detail"], emo["detail"])
    check("情绪维度被扣分", float(emo["score"]) < 70, str(emo["score"]))


def test_merge_agent():
    print("[4] 智能体评价合并 ...")
    store = fake_store(make_summary())
    rule = evaluation.build_rule_evaluation(store, "sid-1")
    agent = {
        "headline": "专注度不错但易被应用打断",
        "summary": "本次学习整体稳定，分心集中在娱乐应用切换后。",
        "highlights": ["专注片段完整", "目标达成"],
        "issues": ["娱乐应用占用 200 秒"],
        "actions": ["把哔哩哔哩加入专注期屏蔽列表", "每 25 分钟起身一次", "固定学习时段"],
        "encouragement": "明天继续加油",
    }
    merged = evaluation.merge_agent(rule, agent, [{"name": "get_session_detail", "ok": True}])
    check("引擎标记为 llm", merged.get("engine") == "llm")
    check("采用智能体总评", merged["headline"] == agent["headline"])
    check("采用智能体总结", merged["summary"] == agent["summary"])
    check("采用智能体亮点", merged["highlights"] == agent["highlights"])
    check("采用智能体建议", len(merged["actions"]) == 3)
    check("记录工具调用", len(merged.get("agent_tools") or []) == 1)
    check("维度分数仍来自规则",
          [d["score"] for d in merged["dimensions"]] ==
          [d["score"] for d in rule["dimensions"]])
    # 智能体缺字段时回落到规则内容
    merged2 = evaluation.merge_agent(rule, {"headline": "只有总评"}, [])
    check("缺字段回落规则", len(merged2["highlights"]) == len(rule["highlights"]))
    check("无智能体时返回原值", evaluation.merge_agent(rule, None, []) is rule)


def test_parse_json():
    print("[5] 模型输出 JSON 解析容错 ...")
    check("纯 JSON", evaluation._parse_json('{"a": 1}') == {"a": 1})
    check("代码块包裹", evaluation._parse_json('```json\n{"a": 2}\n```') == {"a": 2})
    check("前后多余文字", evaluation._parse_json('好的：{"a": 3} 以上') == {"a": 3})
    check("非法输出返回 None", evaluation._parse_json("not json") is None)
    check("空输入返回 None", evaluation._parse_json("") is None)


def test_store_persistence():
    print("[6] 评价落库与读取 ...")
    tmp = Path(tempfile.mkdtemp(prefix="huimou-eval-store-"))
    try:
        store = SessionStore(str(tmp / "t.db"))
        sm = make_summary()
        sess = store.create_session("s-persist", 1000.0, "demo")
        store.insert_records("s-persist", [
            {"t": 0.5, "score": 80, "state": "focused", "yaw": 0, "pitch": 0, "roll": 0,
             "gaze_h": 0, "gaze_v": 0, "combined_h": 0, "combined_v": 0, "ear": 0.3,
             "perclos": 0.1, "blink_rate": 15, "mar": 0.1, "fidget": 0.1,
             "closeness": 1.0, "present": 1, "phase": "focus"}])
        store.finish_session("s-persist", 1280.0, 1800.0, 78.0, sm)
        ev = evaluation.build_rule_evaluation(store, "s-persist")
        check("从真实库生成评价", ev is not None)
        store.save_evaluation("s-persist", ev)
        got = store.get_evaluation("s-persist")
        check("评价可回读", got is not None and got.get("total_score") == ev["total_score"])
        lst = store.list_evaluations(10)
        check("评价列表可读", len(lst) == 1 and lst[0]["session_id"] == "s-persist")
        store.delete_session("s-persist")
        check("删除会话连带清理评价", store.get_evaluation("s-persist") is None)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main():
    print("== 慧眸认知 AI 学习评价测试 ==")
    test_rule_evaluation()
    test_poor_session()
    test_expression_seconds()
    test_merge_agent()
    test_parse_json()
    test_store_persistence()
    print("\n== 结果: %d 通过, %d 失败 ==" % (len(PASS), len(FAIL)))
    if FAIL:
        for f in FAIL:
            print("  失败: %s" % f)
        sys.exit(1)
    print("全部通过")



def test_all():
    "pytest 统一入口：等价于 python tests/test_evaluation.py 直跑。"
    rc = main()
    assert (rc or 0) == 0, "自检含失败项，详见测试输出"

if __name__ == "__main__":
    main()
