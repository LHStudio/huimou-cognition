// Pinia 状态：对话消息流 / 引擎状态 / 学习计划 / 线程与发送控制
import { defineStore } from 'pinia'
import {
  fetchStatus, chatStream, resetThread as apiReset,
  getPlan, generatePlan as apiGeneratePlan, putPlan, deletePlan
} from '../api/client'

const THREAD_KEY = 'hm-coach-thread'
const SILENCE_TIMEOUT_MS = 75 * 1000 // 流式响应无数据超时

function genThreadId() {
  return globalThis.crypto && crypto.randomUUID
    ? crypto.randomUUID()
    : `t-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`
}

function readThreadId() {
  try {
    const saved = localStorage.getItem(THREAD_KEY)
    if (saved) return saved
    const fresh = genThreadId()
    localStorage.setItem(THREAD_KEY, fresh)
    return fresh
  } catch {
    // 隐私模式下 localStorage 不可用时退化为内存内线程
    return genThreadId()
  }
}

function mkMsg(partial) {
  return {
    id: genThreadId(),
    role: 'assistant',
    text: '',
    tools: [],
    source: '',
    model: '',
    streaming: false,
    phase: '',
    fallback: '',
    error: '',
    ...partial
  }
}

export const useCoachStore = defineStore('coach', {
  state: () => ({
    messages: [],                       // {id, role, text, tools, source, model, streaming, phase, fallback, error}
    status: null,                       // /api/coach/status 结果，null=加载中
    plan: null,                         // {created_at, items:[{id,text,tag,done}]}
    planBusy: false,                    // 计划生成中
    threadId: readThreadId(),
    sending: false,
    genErr: '',                         // 全局级错误（init 静默，不进这里）
    toast: '',
    toastAt: 0
  }),

  getters: {
    lastMsg: (s) => s.messages[s.messages.length - 1] || null
  },

  actions: {
    // ---------- 初始化：并行拉取状态与计划，失败静默 ----------
    async init() {
      await Promise.all([
        fetchStatus()
          .then((s) => { if (s && s.engine) this.status = s })
          .catch(() => { /* 后端未起时保持 null，UI 显示连接中 */ }),
        this.loadPlan()
      ])
    },

    // ---------- 对话：流式 ----------
    async ask(question) {
      const q = String(question || '').trim()
      if (!q || this.sending) return
      this.genErr = ''
      const user = mkMsg({ role: 'user', text: q })
      const bot = mkMsg({ role: 'assistant', streaming: true, phase: 'thinking' })
      this.messages.push(user, bot)
      this.sending = true

      const ctl = new AbortController()
      this._ctl = ctl
      let acc = ''            // 已渲染文本
      let pending = ''        // 待合帧的增量文本
      let rafId = 0
      const flush = () => {
        rafId = 0
        if (pending) {
          acc += pending
          pending = ''
          bot.text = acc
        }
      }
      // 逐字符重排开销大：增量进缓冲，requestAnimationFrame 每帧合帧 flush（性能考核点）
      const schedule = () => { if (!rafId) rafId = requestAnimationFrame(flush) }
      // 无数据超时：每收到任何事件都重置计时
      let silence = 0
      const armSilence = () => {
        clearTimeout(silence)
        silence = setTimeout(() => {
          ctl.abort(new DOMException('无数据超时', 'TimeoutError'))
        }, SILENCE_TIMEOUT_MS)
      }

      armSilence()
      try {
        await chatStream({
          question: q,
          thread_id: this.threadId,
          signal: ctl.signal,
          onEvent: (ev) => {
            armSilence()
            if (ev.type === 'phase') {
              bot.phase = ev.phase || 'thinking'
            } else if (ev.type === 'text') {
              pending += ev.text || ''
              schedule()
            } else if (ev.type === 'tool') {
              if (ev.tool) bot.tools.push(ev.tool)
              if (bot.streaming && bot.phase) bot.phase = ''
            } else if (ev.type === 'fallback') {
              bot.fallback = `（云端 ${ev.error || '不可用'}，已切换本地引擎）`
            } else if (ev.type === 'final') {
              if (rafId) { cancelAnimationFrame(rafId); rafId = 0; pending = '' }
              // final 是权威结果：整体覆盖累积文本
              bot.text = ev.answer != null ? String(ev.answer) : acc
              bot.source = ev.source || ''
              bot.model = ev.model || ''
              bot.tools = Array.isArray(ev.tools) ? ev.tools : bot.tools
              bot.streaming = false
              bot.phase = ''
            } else if (ev.type === 'error') {
              bot.streaming = false
              bot.phase = ''
              bot.error = ev.error || '请求失败'
            }
          }
        })
        // 流关闭但仍挂起：以兜底态收尾
        if (bot.streaming) {
          flush()
          bot.streaming = false
          if (!bot.error && !bot.text) bot.error = '响应流提前结束'
        }
      } catch (e) {
        if (rafId) { cancelAnimationFrame(rafId); rafId = 0 }
        flush()
        bot.streaming = false
        bot.phase = ''
        const timedOut = ctl.signal.reason && ctl.signal.reason.name === 'TimeoutError'
        if (timedOut) bot.error = bot.error || '等待响应超时，已中断'
        else if (e.name === 'AbortError') bot.error = bot.error || (bot.text ? '' : '已停止')
        else bot.error = bot.error || `请求失败：${e.message}`
      } finally {
        clearTimeout(silence)
        if (rafId) cancelAnimationFrame(rafId)
        this.sending = false
        this._ctl = null
      }
    },

    stop() {
      if (this._ctl) this._ctl.abort()
    },

    // ---------- 线程：清空对话并换新 thread_id ----------
    async resetThread() {
      if (this.sending) this.stop()
      const old = this.threadId
      try {
        localStorage.removeItem(THREAD_KEY)
      } catch { /* 忽略 */ }
      this.threadId = genThreadId()
      try { localStorage.setItem(THREAD_KEY, this.threadId) } catch { /* 忽略 */ }
      if (old) await apiReset(old).catch(() => { /* 后端不可达也照常清空本地 */ })
      this.messages = []
      this.genErr = ''
    },

    // ---------- 学习计划 ----------
    async loadPlan() {
      try {
        const r = await getPlan()
        this.plan = r && r.plan ? r.plan : null
      } catch { /* 计划接口失败不阻塞工作台 */ }
    },

    async generatePlan() {
      if (this.planBusy) return
      this.planBusy = true
      try {
        const r = await apiGeneratePlan()
        const plan = r && r.plan ? r.plan : null
        this.plan = plan
        const n = plan && Array.isArray(plan.items) ? plan.items.length : 0
        this.notify(plan ? `已生成新计划（${n} 条）` : '生成失败，请稍后再试')
      } catch (e) {
        this.notify(`生成失败：${e.message}`)
      } finally {
        this.planBusy = false
      }
    },

    // 勾选即存：乐观更新，PUT 失败回滚到完成前状态
    async toggleItem(id) {
      if (!this.plan || !Array.isArray(this.plan.items)) return
      const it = this.plan.items.find((x) => x.id === id)
      if (!it) return
      const prev = !!it.done
      it.done = !prev
      try {
        const r = await putPlan(this.plan.items)
        if (r && r.plan) this.plan = r.plan
      } catch {
        it.done = prev
        this.notify('保存失败，已回滚')
      }
    },

    async clearPlan() {
      try {
        await deletePlan()
        this.plan = null
      } catch (e) {
        this.notify(`清空失败：${e.message}`)
      }
    },

    // ---------- 轻提示 ----------
    notify(text) {
      this.toast = String(text || '')
      this.toastAt = Date.now()
    },

    clearToast() {
      this.toast = ''
    }
  }
})
