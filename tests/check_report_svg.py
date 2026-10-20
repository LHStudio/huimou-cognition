# -*- coding: utf-8 -*-
"""报告 SVG 良构性校验（开发用）"""
import re
import sys
import xml.etree.ElementTree as ET

sys.path.insert(0, ".")
from backend.storage.session_store import SessionStore  # noqa: E402
from backend.report import generator  # noqa: E402

store = SessionStore()
sessions = store.list_sessions(1)
if not sessions:
    print("no sessions")
    sys.exit(1)
sess = store.get_session(sessions[0]["id"])
html = generator.build_report(sess)
svgs = re.findall(r"<svg.*?</svg>", html, re.S)
print("svg count:", len(svgs))
for i, s in enumerate(svgs):
    ET.fromstring(s)
    polylines = re.findall(r'<polyline points="([^"]+)"', s)
    pts = len(polylines[0].split()) if polylines else 0
    rects = s.count("<rect")
    paths = s.count("<path")
    print(f"  svg[{i}] well-formed  polylines={len(polylines)} first-pts={pts} rects={rects} paths={paths}")
print("report html size: %.1f KB" % (len(html) / 1024))
print("all SVGs well-formed OK")
