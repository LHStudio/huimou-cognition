// 应用入口：挂载 Pinia 与根组件
import { createApp } from 'vue'
import { createPinia } from 'pinia'
import App from './App.vue'
import './styles/tokens.css'

createApp(App).use(createPinia()).mount('#app')
