# -*- coding: utf-8 -*-
"""恢复旧 coach 工作台(vue 源)到统一 MPA 工程 pages/coach/ 下。"""
import io, os, re, subprocess

os.makedirs('frontend/pages/coach', exist_ok=True)

# 1) App.vue:恢复旧根组件并修正相对导入
app = subprocess.run(['git', 'show', 'HEAD:frontend/src/App.vue'],
                     capture_output=True).stdout.decode('utf-8')
for name in ['ChatThread', 'Composer', 'LiveStrip', 'SuggestionChips']:
    app = app.replace(f'./components/{name}.vue', f'../../src/components/{name}.vue')
app = app.replace('./store/coach', '../../src/store/coach')
io.open('frontend/pages/coach/App.vue', 'w', encoding='utf-8', newline='').write(app)

# 2) index.html:标准 MPA 入口(顶栏由 App.vue 自包含 coach 版顶栏,不注入全站 nav)
io.open('frontend/pages/coach/index.html', 'w', encoding='utf-8', newline='').write(
    '''<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="theme-color" content="#09090b">
  <title>慧眸认知 · AI 学习教练</title>
  <link rel="icon" href="/static/img/favicon.ico">
</head>
<body>
  <div id="app"></div>
  <script type="module" src="./main.js"></script>
</body>
</html>
''')

# 3) main.js:统一 mountPage(内部已 createPinia)
io.open('frontend/pages/coach/main.js', 'w', encoding='utf-8', newline='').write(
    "import App from './App.vue'\nimport { mountPage } from '../../src/mpa.js'\n\nmountPage(App)\n")
print('coach page restored')
