// 慧眸认知 · AI 学习教练工作台 构建配置
// base 指向 /static/coach/，由后端 /coach 路由托管静态产物
import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

export default defineConfig({
  base: '/static/coach/',
  plugins: [vue()],
  server: {
    port: 5173,
    // 开发期把后端接口与品牌静态资源代理到本地服务（生产环境同源直连）
    proxy: {
      '/api': 'http://127.0.0.1:8012',
      '/static/img': 'http://127.0.0.1:8012',
      '/ws': { target: 'ws://127.0.0.1:8012', ws: true }
    }
  },
  build: {
    // 产物直接落到主站 static 目录，后端 /coach 路由托管
    outDir: '../static/coach',
    emptyOutDir: true
  }
})
