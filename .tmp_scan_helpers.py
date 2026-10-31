# -*- coding: utf-8 -*-
"""模块级 helper → 被路由引用关系扫描（为 app.py 拆域搜集搬移清单）。"""
import ast
import io

SOURCE = io.open("backend/app.py", encoding="utf-8").read()
TREE = ast.parse(SOURCE)


def main():
    # 模块级 def/class/assign 名单
    module_defs = {}
    for n in TREE.body:
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
            module_defs[n.name] = (n.lineno, n.end_lineno)
        elif isinstance(n, ast.Assign):
            for t in n.targets:
                if isinstance(t, ast.Name):
                    module_defs[t.id] = (n.lineno, n.end_lineno)

    create_app = next(n for n in TREE.body if isinstance(n, ast.FunctionDef) and n.name == "create_app")

    # create_app 内所有函数引用的模块级名字
    referenced = set()
    for n in ast.walk(create_app):
        if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load) and n.id in module_defs:
            referenced.add(n.id)

    print("== 模块级 helper（被 create_app 内引用）:")
    for name in sorted(referenced):
        lo, hi = module_defs[name]
        print(f"  {name}: lines {lo}-{hi} ({hi - lo + 1} 行)")

    print("\n== 模块级 helper（无人引用 = 死代码候选）:")
    for name, (lo, hi) in module_defs.items():
        if name not in referenced and not name.startswith("_"):
            print(f"  {name}: lines {lo}-{hi}")
    return None


if __name__ == "__main__":
    main()
