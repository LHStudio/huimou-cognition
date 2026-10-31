# -*- coding: utf-8 -*-
import io
p = 'frontend/pages/dashboard/dashboard.js'
t = io.open(p, encoding='utf-8').read()
anchor = '/* 慧眸认知 - 仪表盘逻辑：WebSocket 实时数据 + Canvas 图表更新 + 视频流管理 */'
assert t.startswith(anchor), t[:80]
t = t.replace(anchor, anchor + "\n// charts.js 作为副作用模块导入：挂载全局 HMCharts（与原生 <script> 行为一致）。")
t = t.replace('(function () {\n  "use strict";', "import './charts.js';\n\n(function () {\n  \"use strict\";", 1)
io.open(p, 'w', encoding='utf-8', newline='').write(t)
print('import-injected:', "import './charts.js';" in t)
