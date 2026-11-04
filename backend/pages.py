"""全站页面骨架：与首页仪表盘完全一致的顶栏与导航（服务端渲染子页面共用）。

所有服务端拼接的页面（小组/画像/模型卡片/历史报告/家长端/嵌入示例/
课堂模式/数据大屏/周报/单次学习报告）都通过 topbar() 输出顶部导航，
样式来自 static/css/pages.css，与首页 style.css 使用同一套主题令牌；
新增页面只需选择 active 键即可获得一致的导航高亮。

明暗主题：THEME_BOOT 必须放进页面 <head>（CSS_LINK 之后）——在任何样式
生效前设置 html[data-theme]；THEME_SCRIPT 随顶栏 body 首个元素输出。
切换按钮 .theme-btn 固定在 .top-right 最左侧，全站同位。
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

# 主题预载：在任何样式生效前把 data-theme 设置到 <html> 上，避免首帧闪错主题。
# 优先取 localStorage('hm-theme')；再取 URL ?theme=light|dark（仅本次生效，便于测试/embed 钉住）；
# 都没有则跟随系统 prefers-color-scheme。
# 用法：<head> 里 CSS_LINK 之后插入 THEME_BOOT（须放在样式链接之后、内容渲染之前）。
# 同步 meta[name=theme-color]，让桌面窗口标题栏边框颜色跟主题一致。
_SETMETA = (
    'function setMeta(t){var m=document.querySelector("meta[name=\\"theme-color\\"]");'
    'if(!m){m=document.createElement("meta");m.setAttribute("name","theme-color");'
    '(document.head||document.documentElement).appendChild(m)}'
    'm.setAttribute("content",t==="light"?"#f5f6f8":"#09090b")}'
)

THEME_BOOT = (
    '<script>(function(){var t=null,q=null;'
    'try{t=localStorage.getItem("hm-theme")}catch(e){}'
    'try{q=new URLSearchParams(location.search).get("theme");if(q!=="light"&&q!=="dark")q=null}catch(_){}'
    'if(q){t=q}else if(t!=="light"&&t!=="dark"){try{t=window.matchMedia&&matchMedia("(prefers-color-scheme: light)").matches?"light":"dark"}catch(_){t="dark"}}'
    'document.documentElement.setAttribute("data-theme",t);'
    + _SETMETA +
    'setMeta(t);})();</script>'
)

# 切换逻辑：事件委托挂在 document 上，[data-theme-toggle] 命中即翻转并广播
# hm-theme 事件（canvas 图表监听它触发重绘）。随 topbar() 一并输出。
THEME_SCRIPT = (
    '<script>(function(){'
    + _SETMETA +
    'function set(t){var h=document.documentElement;'
    'h.setAttribute("data-theme",t);try{localStorage.setItem("hm-theme",t)}catch(e){}'
    'setMeta(t);'
    'document.dispatchEvent(new CustomEvent("hm-theme",{detail:t}))}'
    'document.addEventListener("click",function(e){var b=e.target&&e.target.closest?e.target.closest("[data-theme-toggle]"):null;'
    'if(!b)return;set(document.documentElement.getAttribute("data-theme")==="light"?"dark":"light")});'
    # 窄屏导航是横向滑动条：把当前页滚到中间，避免 14 个入口里高亮项在屏幕外
    # 脚本在 <head> 里执行时 .topnav 还不存在，必须等 DOM 解析完再居中
    'function hmNavCenter(){var nv=document.querySelector(".topnav");if(!nv)return;var ac=nv.querySelector("a.active");'
    'if(ac&&nv.scrollWidth>nv.clientWidth){nv.scrollLeft=Math.max(0,ac.offsetLeft-nv.clientWidth/2+ac.offsetWidth/2)}}'
    'if(document.readyState==="loading"){document.addEventListener("DOMContentLoaded",hmNavCenter)}else{hmNavCenter()}'
    '})();</script>'
)

_THEME_BTN = (
    '<button class="theme-btn" type="button" data-theme-toggle title="切换浅色 / 深色模式" aria-label="切换浅色 / 深色模式">'
    '<svg class="i-sun" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" aria-hidden="true">'
    '<circle cx="12" cy="12" r="4"/>'
    '<path d="M12 2.5v2M12 19.5v2M2.5 12h2M19.5 12h2M5.1 5.1l1.4 1.4M17.5 17.5l1.4 1.4M18.9 5.1l-1.4 1.4M6.5 17.5l-1.4 1.4"/>'
    '</svg>'
    '<svg class="i-moon" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">'
    '<path d="M20.7 13.4A8.5 8.5 0 0 1 10.6 3.3 8.5 8.5 0 1 0 20.7 13.4Z"/>'
    '</svg>'
    '</button>'
)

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
    """统一顶栏：品牌（点击回首页）+ 胶囊导航（当前页高亮）+ 主题切换 + 版本徽标。"""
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
        f'<div class="top-right">{_THEME_BTN}<span class="ver-chip">v{VERSION}</span></div>'
        '</header>'
        + THEME_SCRIPT
        + HEARTBEAT
    )
