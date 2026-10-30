// 后端接口薄封装：统一 JSON 处理与错误语义（不引第三方请求库）
const JSON_HDR = { 'Content-Type': 'application/json' }

async function req(url, opts = {}) {
  let res
  try {
    res = await fetch(url, { cache: 'no-store', ...opts })
  } catch (e) {
    // 网络层失败（含 DNS/拒绝连接/中止）
    throw new Error(e && e.name === 'AbortError' ? '请求已中止' : '网络异常，请确认后端服务已启动')
  }
  if (!res.ok) {
    let detail = `HTTP ${res.status}`
    try {
      const j = await res.json()
      if (j && (j.error || j.detail)) detail = j.error || j.detail
    } catch { /* 非 JSON 响应体，忽略 */ }
    throw new Error(detail)
  }
  if (res.status === 204) return {}
  return res.json().catch(() => ({}))
}

export const fetchStatus = () => req('/api/coach/status')
export const fetchLive = () => req('/api/live')
export const resetThread = (thread_id) =>
  req('/api/coach/reset', { method: 'POST', headers: JSON_HDR, body: JSON.stringify({ thread_id }) })
export const getPlan = () => req('/api/coach/plan')
export const generatePlan = () =>
  req('/api/coach/plan/generate', { method: 'POST', headers: JSON_HDR, body: '{}' })
export const putPlan = (items) =>
  req('/api/coach/plan', { method: 'PUT', headers: JSON_HDR, body: JSON.stringify({ items }) })
export const deletePlan = () => req('/api/coach/plan', { method: 'DELETE' })

// NDJSON 流式聊天：每行一个 JSON 事件，onEvent 逐事件回调；signal 支持中断
export async function chatStream({ question, thread_id, session_id, signal, onEvent }) {
  const body = session_id
    ? { question, thread_id, session_id }
    : { question, thread_id }
  const res = await fetch('/api/coach/chat/stream', {
    method: 'POST',
    headers: JSON_HDR,
    cache: 'no-store',
    signal,
    body: JSON.stringify(body)
  })
  if (!res.ok) {
    let detail = `HTTP ${res.status}`
    try {
      const j = await res.json()
      if (j && (j.error || j.detail)) detail = j.error || j.detail
    } catch { /* 忽略 */ }
    throw new Error(detail)
  }
  const reader = res.body.getReader()
  const dec = new TextDecoder()
  let buf = ''
  for (;;) {
    const { value, done } = await reader.read()
    if (value) {
      buf += dec.decode(value, { stream: true })
      let idx
      // 完整行才解析分发，残行留在缓冲
      while ((idx = buf.indexOf('\n')) >= 0) {
        const line = buf.slice(0, idx).trim()
        buf = buf.slice(idx + 1)
        if (!line) continue
        try {
          onEvent(JSON.parse(line))
        } catch { /* 丢弃解析失败的行，不打断流 */ }
      }
    }
    if (done) break
  }
  // 冲刷末尾未换行的残行
  buf += dec.decode()
  const tail = buf.trim()
  if (tail) {
    try { onEvent(JSON.parse(tail)) } catch { /* 忽略 */ }
  }
}
