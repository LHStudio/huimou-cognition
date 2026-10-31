# -*- coding: utf-8 -*-
"""Tier A 页面迁移生成器(完整版)：8 页从后端 helper 生成 index.html + Vue 载体。

- topbar + HEARTBEAT 块替换为 <!--TOPBAR:{key}-->（vite transformIndexHtml 注入）
- css link / ver-chip 的 ?v=x.y.z 占位换 %%VERSION%%（构建期替换）
- group 页 INIT_CODE 由服务端注入改为前端解析 location.pathname
- App.vue/main.js 统一占位（settings 页带 /api/settings 回填）
"""
import io
import os
import re
import sys

sys.path.insert(0, os.path.abspath('.'))
from backend.version import __version__  # noqa: E402
from backend import app_settings  # noqa: E402
from backend.api import system  # noqa: E402
from backend.api.classroom import _classroom_html, _screen_html  # noqa: E402
from backend.api.group import _group_page_html  # noqa: E402

TOP_RE = re.compile(
    r'(?s)<header class="topbar">.*?if\(window\.__hmBeat\).*?\}\)\(\);</script>')


def transform(html, key):
    html = TOP_RE.sub('<!--TOPBAR:%s-->' % key, html, count=1)
    html = re.sub(r'v=\d+\.\d+\.\d+', 'v=%%VERSION%%', html)
    html = re.sub(r'>v\d+\.\d+\.\d+<', '>v%%VERSION%%<', html)
    return html


PAGES = {}
PAGES['settings'] = transform(
    system._settings_html(app_settings.get_settings(), demo_mode=False,
                          version=__version__), 'settings')
PAGES['about'] = transform(system._about_html(version=__version__), 'about')
PAGES['mobile'] = transform(system._mobile_html(), 'mobile')
PAGES['widget'] = transform(system._widget_html(), 'widget')
PAGES['embed'] = transform(system._embed_html(), 'embed')
PAGES['classroom'] = transform(_classroom_html(), 'classroom')
PAGES['screen'] = transform(_screen_html(), 'screen')
g = _group_page_html('')
g = g.replace(
    'const INIT_CODE = ""',
    'const INIT_CODE = decodeURIComponent((location.pathname.split("/").pop() || "").trim())'
    ' || ""')
PAGES['group'] = transform(g, 'group')

MOUNT = ('<div id="app" style="display:contents"></div>\n'
         '<script type="module" src="./main.js"></script>')

# settings 页需要在挂载后从 /api/settings 纠正开关初始态
SETTINGS_APP = '''<script setup>
import { onMounted } from 'vue'

// server 端不再注入开关初始态；此处按 /api/settings 纠正 UI（与保存逻辑一致）
onMounted(async () => {
  const r = await fetch('/api/settings').then((x) => x.json()).catch(() => null)
  if (!r) return
  const sync = (id, key) => {
    const el = document.getElementById(id)
    if (el) el.checked = !!r[key]
  }
  sync('demoPanel', 'demo_panel')
  sync('floatingWidget', 'floating')
  const llmUrl = document.getElementById('llmUrl')
  const llmModel = document.getElementById('llmModel')
  if (llmUrl) llmUrl.value = r.llm_base_url || ''
  if (llmModel) llmModel.value = r.llm_model || ''
})
</script>

<template>
  <div class="hm-vue-host" aria-hidden="true"></div>
</template>
'''

EMPTY_APP = '''<script setup>
// 页面骨架与内联脚本在 index.html（由构建期从原生 helper 迁入）；
// Vue 在此作为统一载体，空宿主挂载 #app（display:contents 不影响布局）。
</script>

<template>
  <div class="hm-vue-host" aria-hidden="true"></div>
</template>
'''

MAIN = """import App from './App.vue'
import { mountPage } from '../../src/mpa.js'

mountPage(App)
"""

for key, html in PAGES.items():
    # 统一补 Vue 载体：#app(display:contents) + MPA 入口 module script
    if 'id="app"' not in html:
        head, _, tail = html.rpartition('</body>')
        html = head.rstrip() + '\n' + MOUNT + '\n</body>' + tail
    p = 'frontend/pages/%s/index.html' % key
    os.makedirs(os.path.dirname(p), exist_ok=True)
    io.open(p, 'w', encoding='utf-8', newline='').write(html)
    app = SETTINGS_APP if key == 'settings' else EMPTY_APP
    io.open('frontend/pages/%s/App.vue' % key, 'w',
            encoding='utf-8', newline='').write(app)
    io.open('frontend/pages/%s/main.js' % key, 'w',
            encoding='utf-8', newline='').write(MAIN)
    print('%-9s %5d bytes' % (key, len(html)))

for key in PAGES:
    if key != 'widget':  # iframe 自包含卡片无顶栏
        assert 'TOPBAR:' + key in PAGES[key], key
        assert 'id="app"' in io.open(
            'frontend/pages/%s/index.html' % key, encoding='utf-8').read(), key
print('all pages seeded with TOPBAR placeholder and Vue mount')
