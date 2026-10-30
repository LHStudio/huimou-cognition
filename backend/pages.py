# -*- coding: utf-8 -*-
"""全站页面骨架：与首页仪表盘完全一致的顶栏与导航（服务端渲染子页面共用）。

所有服务端拼接的页面（小组/画像/模型卡片/历史报告/家长端/嵌入示例/
课堂模式/数据大屏/周报/单次学习报告）都通过 topbar() 输出顶部导航，
样式来自 static/css/pages.css，与首页 style.css 使用同一套深色风格；
新增页面只需选择 active 键即可获得一致的导航高亮。
"""
from config import Config

VERSION = Config().version

NAV_ITEMS = (
    ("/", "仪表盘", "dashboard"),
    ("/evaluation", "AI 评价", "evaluation"),
    ("/coach", "AI 教练", "coach"),
    ("/analytics", "学习画像", "analytics"),
    ("/reports", "历史报告", "reports"),
    ("/model", "模型卡片", "model"),
    ("/group", "学习小组", "group"),
    ("/classroom", "课堂模式", "classroom"),
    ("/weekly", "周报", "weekly"),
    ("/screen", "数据大屏", "screen"),
    ("/m", "家长端", "mobile"),
    ("/embed", "嵌入示例", "embed"),
    ("/settings", "设置", "settings"),
    ("/about", "关于", "about"),
)

CSS_LINK = f'<link rel="stylesheet" href="/static/css/pages.css?v={VERSION}">'

# 桌面应用心跳：① 每页一条静默 WS（不受后台标签页定时器节流影响，关窗即断）；
# ② sendBeacon 兜底。启动器据此判断「应用窗口是否仍有人在场」。
HEARTBEAT = (
    '<script>(function(){if(window.__hmBeat)return;window.__hmBeat=1;'
    'var b=function(){try{navigator.sendBeacon("/api/app-ping")}catch(e){}};'
    'setInterval(b,3000);b();'
    'try{var p=location.protocol==="https:"?"wss://":"ws://";'
    'new WebSocket(p+location.host+"/ws?quiet=1");}catch(e){}'
    '})();</script>'
)


def topbar(active=""):
    """统一顶栏：品牌（点击回首页）+ 胶囊导航（当前页高亮）+ 版本徽标。"""
    links = "".join(
        '<a%s href="%s">%s</a>' % (' class="active"' if key == active else "", href, label)
        for href, label, key in NAV_ITEMS)
    return (
        '<header class="topbar">'
        '<a class="brand" href="/" aria-label="回到仪表盘">'
        '<div class="logo"><img src="/static/img/logo.svg" alt="慧眸认知" width="44" height="44"></div>'
        '<div class="brand-text">'
        '<h1>慧眸认知</h1>'
        '<p>多模态学习状态感知系统</p>'
        '</div></a>'
        f'<nav class="topnav" aria-label="主导航">{links}</nav>'
        f'<div class="top-right"><span class="ver-chip">v{VERSION}</span></div>'
        '</header>'
        + HEARTBEAT
    )
