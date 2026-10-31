import App from './App.vue'
import { mountPage } from '../../src/mpa.js'

// 先挂 MVP 空宿主，再加载仪表盘逻辑（charts.js 由 dashboard.js 内部依赖）
mountPage(App)
import('./dashboard.js')
