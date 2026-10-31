import { createApp } from 'vue'
import { createPinia } from 'pinia'

/** MPA 页面统一挂载入口：每个页面 main.js 调一次。 */
export function mountPage(App) {
  createApp(App).use(createPinia()).mount('#app')
}
