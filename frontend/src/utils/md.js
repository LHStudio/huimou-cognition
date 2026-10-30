// 受限 Markdown → 安全 HTML：先整体转义，再按序做白名单转换（≤80 行，无三方依赖）
function esc(s) {
  return String(s)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
}

export function renderMd(src) {
  if (!src) return ''
  let t = String(src)
  const blocks = []
  const codes = []
  // 1) 代码块先取走：内部内容不再参与后续规则（避免误转换）
  t = t.replace(/```(?:([\w+#.-]*)[^\S\n]*\n)?([\s\S]*?)```/g, (_, lang, code) => {
    blocks.push(
      `<pre><code${lang ? ` class="lang-${esc(lang)}"` : ''}>${esc(code.replace(/\n$/, ''))}</code></pre>`
    )
    return `\u0001B${blocks.length - 1}\u0001`
  })
  // 2) 整体转义后的文本才允许进 DOM
  t = esc(t)
  // 3) 行内 code：此时内容已转义，直接收进占位符
  t = t.replace(/`([^`\n]+)`/g, (_, c) => {
    codes.push(`<code class="md-inline">${c}</code>`)
    return `\u0001C${codes.length - 1}\u0001`
  })
  // 4) 粗体 → 链接（链接串里已无引号：原文引号在转义时变成了 &quot;）
  t = t.replace(/\*\*([^*\n]+)\*\*/g, '<strong>$1</strong>')
  t = t.replace(/https?:\/\/[^\s<>()\u0001]+/g, (m) => `<a href="${m}" target="_blank" rel="noopener">${m}</a>`)
  // 5) 行级：###/## 标题、"- "/"1)""-)" 列表分组、空行分段
  const lines = t.split('\n')
  let out = ''
  let mode = ''
  const close = () => {
    if (mode) out += mode === 'ul' ? '</ul>' : '</ol>'
    mode = ''
  }
  for (const raw of lines) {
    const s = raw.trim()
    let m
    if ((m = s.match(/^#{2,4}\s+(.+)$/))) {
      close()
      out += `<h${m[1].length + 1}>${m[2]}</h${m[1].length + 1}>`
    } else if ((m = s.match(/^(?:[-*])\s+(.+)$/))) {
      if (mode !== 'ul') { close(); out += '<ul>'; mode = 'ul' }
      out += `<li>${m[1]}</li>`
    } else if ((m = s.match(/^(?:\d{1,2}|-)[)、)]\s*(.+)$/))) {
      if (mode !== 'ol') { close(); out += '<ol>'; mode = 'ol' }
      out += `<li>${m[1]}</li>`
    } else if (!s) {
      close()
    } else {
      close()
      out += `<p>${s}</p>`
    }
  }
  close()
  // 6) 还原占位符
  return out
    .replace(/\u0001B(\d+)\u0001/g, (_, n) => blocks[+n] || '')
    .replace(/\u0001C(\d+)\u0001/g, (_, n) => codes[+n] || '')
}
