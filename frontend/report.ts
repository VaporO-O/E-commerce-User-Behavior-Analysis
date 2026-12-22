import { type Turn, mode, sql, num } from './data'
import { png } from './plot'

// Keep all untrusted text in text nodes, including user-supplied filenames and SQL.
export function report(turns: Turn[]) {
  const doc = document.implementation.createHTMLDocument('Data Agent · 分析报告')
  const add = (parent: HTMLElement, tag: string, text = '') => {
    const element = doc.createElement(tag)
    element.textContent = text
    parent.appendChild(element)
    return element
  }
  doc.documentElement.lang = 'zh-CN'
  doc.head.insertAdjacentHTML(
    'afterbegin',
    '<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">',
  )
  add(
    doc.head,
    'style',
    `
    body{max-width:900px;margin:32px auto;padding:0 5%;color:#1a2c4d;font:15px/1.8 "Microsoft YaHei",sans-serif;overflow-wrap:anywhere}
    header{border-bottom:3px solid #3556ce;padding-bottom:18px}h1,h2,h3,p{margin:10px 0}
    h1{font-size:28px}h2{font-size:19px}h3{font-size:16px;color:#3556ce}
    aside{background:#eef4ff;padding:16px;border-radius:9px;font-weight:bold}
    small{display:block;color:#536782}section{padding:20px 0;border-bottom:1px solid #ced9ee}
    figure{margin:22px 0;break-inside:avoid}img{display:block;width:100%}
    pre,p,aside{white-space:pre-wrap}pre{background:#f3f6fc;font-size:13px;padding:10px}
    summary{cursor:pointer}table{width:100%;border-collapse:collapse}td{border-bottom:1px solid #ced9ee}
    @media print{body{font-size:12px;margin:0;padding:0}details{display:none}h2,h3{break-after:avoid}}
  `,
  )
  const header = add(doc.body, 'header')
  add(header, 'small', 'DATA AGENT    /    分析报告')
  add(header, 'h1', turns[0].question)
  add(
    header,
    'small',
    '导出于 ' +
      new Date().toLocaleString('zh-CN') +
      ' · ' +
      turns.length +
      ' 轮对话 · 数据时间以各轮快照为准',
  )
  for (const [index, t] of turns.entries()) {
    const block = add(doc.body, 'section')
    add(block, 'small', '第 ' + (index + 1) + ' 轮 · ' + mode(t))
    if (t.fallback_reason) add(block, 'small', '模型回退 · ' + t.fallback_reason)
    if (index) add(block, 'h2', t.question)
    if (t.resolved_question && t.resolved_question !== t.question)
      add(block, 'p', '实际查询 · ' + t.resolved_question)
    if (t.source) add(block, 'small', [t.source.name, t.source.version, t.source.created].join(' · '))
    const [lead, ...paragraphs] = t.answer.split('\n\n')
    add(block, 'aside', lead)
    for (const paragraph of paragraphs) add(block, 'p', paragraph)
    for (const chart of t.charts || []) {
      const figure = add(block, 'figure')
      add(figure, 'h3', chart.title)
      const image = doc.createElement('img')
      image.src = png(chart)
      image.alt = chart.title
      figure.appendChild(image)
      if (chart.flags.length) add(figure, 'small', '待复核日期 · ' + chart.flags.join('、'))
      const detail = add(figure, 'details')
      add(detail, 'summary', '查看聚合数据')
      const table = add(detail, 'table')
      chart.labels.forEach((key, i) => {
        const tr = add(table, 'tr')
        add(tr, 'td', key)
        add(tr, 'td', num(chart.values[i]) + chart.unit)
      })
    }
    if (t.analysis) {
      add(block, 'h3', '分析过程')
      for (const s of t.analysis.steps)
        add(block, 'small', [s.title, s.status, s.reason, s.detail].filter(Boolean).join(' · '))
    }
    if (t.evidence?.length || t.knowledge?.items.length) add(block, 'h3', '来源与版本')
    for (const e of t.evidence || [])
      add(block, 'small', [e.path, e.status, e.metric_version, e.generated_at].filter(Boolean).join(' · '))
    for (const k of t.knowledge?.items || [])
      add(block, 'small', [k.title, k.source, t.knowledge?.version].join(' · '))
    if (sql(t).length) {
      const detail = add(block, 'details')
      add(detail, 'summary', '执行 SQL 与参数')
      for (const statement of sql(t)) add(detail, 'pre', statement)
      if (t.parameters?.length) add(detail, 'pre', JSON.stringify(t.parameters))
    }
  }
  return '<!doctype html>' + doc.documentElement.outerHTML
}

export function download(content: string) {
  const a = document.createElement('a')
  a.download = 'Data-Agent-分析报告.html'
  a.href = URL.createObjectURL(new Blob([content], { type: 'text/html;charset=utf-8' }))
  a.click()
  setTimeout(() => URL.revokeObjectURL(a.href), 30000)
}
