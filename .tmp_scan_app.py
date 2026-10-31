# -*- coding: utf-8 -*-
"""AST 侦察 create_app:路由装饰器真实写法 + 共享可变量引用统计。"""
import ast
import collections
import io


def dec_name(d):
    return ast.unparse(d).lstrip("@").split("(")[0]


def main():
    src = io.open("backend/app.py", encoding="utf-8").read()
    tree = ast.parse(src)
    ca = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "create_app")

    routes = []
    for n in ca.body:
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
            decs = [dec_name(d) for d in n.decorator_list]
            if any(d.startswith("app.") for d in decs):
                routes.append((n.lineno, n.name, [d for d in decs if d.startswith("app.")]))

    print(f"== routes ({len(routes)}):")
    for no, name, decs in routes:
        print(f"  {no}: {name}  {'|'.join(decs)}")

    # 每个路由函数引用的"create_app 顶层局部"计数(去 import)
    top_names = {"store", "manager", "classroom", "pipeline", "notifier", "group_store",
                 "group_history", "gstate", "app_state", "discovery", "lan_token", "cfg",
                 "app", "lifespan", "_discovery_info", "_local_stats", "_group_leave_internal",
                 "_board_payload", "_model_card_payload", "_agent_services", "_expr_analyzer",
                 "_expression_head_payload"}
    counter = collections.Counter()
    user = collections.defaultdict(list)
    for n in ca.body:
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and any(
                d.startswith("app.") for d in map(dec_name, n.decorator_list)):
            used = {m.id for m in ast.walk(n) if isinstance(m, ast.Name) and m.id in top_names}
            for u in used:
                counter[u] += 1
                user[u].append(n.name)

    print("\n== 跨路由共享引用计数:")
    for k, v in counter.most_common():
        print(f"  {k}: {v} 处路由引用  例: {user[k][:6]}")
    return None


if __name__ == "__main__":
    main()
