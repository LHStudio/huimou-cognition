// 全站页面骨架：与 backend/pages.py 完全一致的顶栏与导航（前端编译期注入）。
// 由 vite 构建插件在每个 pages/<key>/index.html 的 <!--TOPBAR--> 处注入
// topbarHtml(activeKey, version) 的输出；e2e 断言依赖这里的字面量：
//   'class="topnav"'、'/static/css/pages.css'、'class="active" href="{active}"'。
// 版本号由 vite.config.mjs 在构建期从 backend/version.py 读取后传入。
// 明暗主题：THEME_BOOT 在 <head> 内预载（防闪烁，localStorage hm-theme）；
// 顶栏右侧 .theme-btn 统一切换，写回 localStorage 并广播 hm-theme 事件。

export const NAV_ITEMS = [
  ['/', '仪表盘', 'dashboard'],
  ['/evaluation', 'AI 评价', 'evaluation'],
  ['/coach', 'AI 教练', 'coach'],
  ['/analytics', '学习画像', 'analytics'],
  ['/reports', '历史报告', 'reports'],
  ['/model', '模型卡片', 'model'],
  ['/group', '学习小组', 'group'],
  ['/classroom', '课堂模式', 'classroom'],
  ['/weekly', '周报', 'weekly'],
  ['/screen', '数据大屏', 'screen'],
  ['/m', '家长端', 'mobile'],
  ['/embed', '嵌入示例', 'embed'],
  ['/settings', '设置', 'settings'],
  ['/about', '关于', 'about'],
];

export const cssLink = (version) =>
  `<link rel="stylesheet" href="/static/css/pages.css?v=${version}">`;

export const FALLBACK_VERSION = '0.0.0';

// 主题预载：在任何样式生效前把 data-theme 设置到 <html> 上，避免首帧闪错主题。
// 优先取 localStorage('hm-theme')；再取 URL ?theme=light|dark（仅本次生效，便于测试/embed 钉住）；
// 都没有则跟随系统 prefers-color-scheme。
// 同时同步 meta[name=theme-color]，让桌面窗口标题栏边框颜色跟主题一致。
export const THEME_SCRIPT_SHARED =
  'function setMeta(t){var m=document.querySelector("meta[name=\\"theme-color\\"]");' +
  'if(!m){m=document.createElement("meta");m.setAttribute("name","theme-color");' +
  '(document.head||document.documentElement).appendChild(m)}' +
  'm.setAttribute("content",t==="light"?"#f3f6fa":"#0b1018")}';

export const THEME_BOOT =
  '<script>(function(){var t=null,q=null;' +
  'try{t=localStorage.getItem("hm-theme")}catch(e){}' +
  'try{q=new URLSearchParams(location.search).get("theme");if(q!=="light"&&q!=="dark")q=null}catch(_){}' +
  'if(q){t=q}else if(t!=="light"&&t!=="dark"){try{t=window.matchMedia&&matchMedia("(prefers-color-scheme: light)").matches?"light":"dark"}catch(_){t="dark"}}' +
  'document.documentElement.setAttribute("data-theme",t);' +
  THEME_SCRIPT_SHARED +
  'setMeta(t);})();</script>';

// 切换逻辑：事件委托挂在 document 上，[data-theme-toggle] 命中即翻转并广播
// hm-theme 事件（canvas 图表监听它触发重绘）。
export const THEME_SCRIPT =
  '<script>(function(){' +
  THEME_SCRIPT_SHARED +
  'function set(t){var h=document.documentElement;' +
  'h.setAttribute("data-theme",t);try{localStorage.setItem("hm-theme",t)}catch(e){}' +
  'setMeta(t);' +
  'document.dispatchEvent(new CustomEvent("hm-theme",{detail:t}))}' +
  'document.addEventListener("click",function(e){var b=e.target&&e.target.closest?e.target.closest("[data-theme-toggle]"):null;' +
  'if(!b)return;set(document.documentElement.getAttribute("data-theme")==="light"?"dark":"light")});' +
  // 导航空间不足时，仅滚动到刚好露出当前页，保留尽可能多的前序入口
  // 脚本在 <head> 里执行时 .topnav 还不存在，必须等 DOM 解析完再居中
  'function hmNavCenter(){var nv=document.querySelector(".topnav");if(!nv)return;var ac=nv.querySelector("a.active");' +
  'if(ac&&nv.scrollWidth>nv.clientWidth){var l=ac.offsetLeft,r=l+ac.offsetWidth,s=nv.scrollLeft;' +
  'if(l<s)nv.scrollLeft=l;else if(r>s+nv.clientWidth)nv.scrollLeft=r-nv.clientWidth}}' +
  'if(document.readyState==="loading"){document.addEventListener("DOMContentLoaded",hmNavCenter)}else{hmNavCenter()}' +
  '})();</script>';

const ICON_SUN =
  '<svg class="i-sun" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" aria-hidden="true">' +
  '<circle cx="12" cy="12" r="4"/>' +
  '<path d="M12 2.5v2M12 19.5v2M2.5 12h2M19.5 12h2M5.1 5.1l1.4 1.4M17.5 17.5l1.4 1.4M18.9 5.1l-1.4 1.4M6.5 17.5l-1.4 1.4"/>' +
  '</svg>';
const ICON_MOON =
  '<svg class="i-moon" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">' +
  '<path d="M20.7 13.4A8.5 8.5 0 0 1 10.6 3.3 8.5 8.5 0 1 0 20.7 13.4Z"/>' +
  '</svg>';
const THEME_BTN =
  '<button class="theme-btn" type="button" data-theme-toggle title="切换浅色 / 深色模式" aria-label="切换浅色 / 深色模式">' +
  ICON_SUN + ICON_MOON +
  '</button>';

// 桌面应用心跳：① 每页一条静默 WS（关窗即断）；② sendBeacon 兜底。
const HEARTBEAT =
  '<script>(function(){if(window.__hmBeat)return;window.__hmBeat=1;' +
  'var b=function(){try{navigator.sendBeacon("/api/app-ping")}catch(e){}};' +
  'setInterval(b,3000);b();' +
  'try{var p=location.protocol==="https:"?"wss://":"ws://";' +
  'new WebSocket(p+location.host+"/ws?quiet=1");}catch(e){}' +
  '})();</script>';

export function topbarHtml(active = '', version = FALLBACK_VERSION) {
  const links = NAV_ITEMS.map(
    ([href, label, key]) =>
      `<a${key === active ? ' class="active"' : ''} href="${href}">${label}</a>`,
  ).join('');
  return (
    `<header class="topbar">` +
    `<a class="brand" href="/" aria-label="回到仪表盘">` +
    `<div class="logo"><img src="/static/img/logo.svg" alt="慧眸认知" width="44" height="44"></div>` +
    `<div class="brand-text">` +
    `<h1>慧眸认知</h1>` +
    `<p>多模态学习状态感知系统</p>` +
    `</div></a>` +
    `<nav class="topnav" aria-label="主导航">${links}</nav>` +
    `<div class="top-right">${THEME_BTN}<span class="ver-chip">v${version}</span></div>` +
    `</header>` +
    HEARTBEAT
  );
}
