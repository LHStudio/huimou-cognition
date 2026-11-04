// 慧眸认知 · 统一前端工程（Vue3 + Vite MPA）
// 所有页面独立入口（MPA）+ 顶栏构建期注入；构建产物落在 static/app/
// 由 FastAPI 页面路由 FileResponse 托管。
import { readFileSync, existsSync } from 'node:fs'
import { resolve } from 'node:path'
import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'
import { topbarHtml, cssLink, THEME_BOOT, THEME_SCRIPT, FALLBACK_VERSION } from './src/topbar.mjs'

// 版本号单一来源：backend/version.py（构建期读取；缺失时回退 FALLBACK_VERSION）
function readBackendVersion() {
  const candidates = ['../backend/version.py', 'backend/version.py']
  for (const p of candidates) {
    try {
      const t = readFileSync(resolve(__dirname, p), 'utf-8')
      const m = t.match(/__version__\s*=\s*["']([^"']+)["']/)
      if (m) return m[1]
    } catch { /* 路径不可读则尝试下一个 */ }
  }
  return null
}

// 页面入口清单：与后端页面路由一一对应（键 = 输出 html 文件名）
export const pageEntries = [
  'dashboard',   // /            仪表盘
  'coach',       // /coach       AI 学习教练
  'evaluation',  // /evaluation  AI 学习评价
  'reports',     // /reports     历史报告
  'analytics',   // /analytics   统计分析
  'model',       // /model       模型卡片
  'group',       // /group       学习小组
  'classroom',   // /classroom   课堂模式
  'screen',      // /screen      数据大屏
  'settings',    // /settings    设置
  'about',       // /about       关于
  'mobile',      // /m           手机简版
  'widget',      // /widget      状态挂件
  'embed'        // /embed       嵌入卡片
]

const BACKEND_VERSION = readBackendVersion() || FALLBACK_VERSION

// ---------------------------------------------------------------
// ① 顶栏注入：index.html 中 <!--TOPBAR:activeKey--> 占位 → topbarHtml(activeKey, version)
//    顺带把页面里 `?v=%%VERSION%%` 占位替换为真实版本（style.css 链接等）。
// ② CSS_LINK 同步注入（与原 pages.py CSS_LINK 行为一致）。
// ---------------------------------------------------------------
const topbarPlugin = {
  name: 'hm-topbar-inject',
  enforce: 'pre',
  transformIndexHtml(html) {
    let out = html.replaceAll('%%VERSION%%', BACKEND_VERSION)
    // pages.css 只注入一次，且必须排在页面自己的 <style> 之前——
    // 否则同特指度下后者胜出，pages.css 会反压页面自定义（历史缺陷：
    // 曾经把 cssLink 拼进顶栏占位里，注入结果落在 <style> 之后）。
    // 现在 14 个页面都在 <head> 自带 pages.css，这里只在缺失时补到 <head> 开头。
    if (!/\/static\/css\/pages\.css/.test(out)) {
      out = out.replace(/<head([^>]*)>/i, (s) => s + '\n' + cssLink(BACKEND_VERSION))
    }
    const m = out.match(/<!--\s*TOPBAR:([a-z]+)\s*-->/)
    if (m) {
      out = out.replace(m[0], topbarHtml(m[1], BACKEND_VERSION))
    }
    // 主题预载脚本进 <head>（在任何样式生效前设置 data-theme，防首帧闪色）
    out = out.replace('</head>', THEME_BOOT + '\n</head>')
    // 主题切换逻辑进 <body> 尾（所有页面统一注入，含自有顶栏的 dashboard / coach）
    out = out.replace('</body>', THEME_SCRIPT + '\n</body>')
    return out
  }
}

const input = {}
for (const p of pageEntries) input[p] = resolve(__dirname, `pages/${p}/index.html`)

export default defineConfig({
  base: '/static/app/',
  plugins: [vue(), topbarPlugin],
  server: {
    port: 5173,
    // 开发期代理后端接口与品牌静态资源（生产同源直连）
    proxy: {
      '/api': 'http://127.0.0.1:8012',
      '/static/img': 'http://127.0.0.1:8012',
      '/static/css': 'http://127.0.0.1:8012',
      '/ws': { target: 'ws://127.0.0.1:8012', ws: true },
      '/video_feed': 'http://127.0.0.1:8012'
    }
  },
  build: {
    outDir: '../static/app',
    emptyOutDir: true,
    rollupOptions: { input }
  }
})
