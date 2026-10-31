// 全站页面骨架：与 backend/pages.py 完全一致的顶栏与导航（前端编译期注入）。
// 由 vite 构建插件在每个 pages/<key>/index.html 的 <!--TOPBAR--> 处注入
// topbarHtml(activeKey, version) 的输出；e2e 断言依赖这里的字面量：
//   'class="topnav"'、'/static/css/pages.css'、'class="active" href="{active}"'。
// 版本号由 vite.config.mjs 在构建期从 backend/version.py 读取后传入。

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
    `<div class="top-right"><span class="ver-chip">v${version}</span></div>` +
    `</header>` +
    HEARTBEAT
  );
}
