export interface Chart {
  title: string
  labels: string[]
  values: number[]
  flags: string[]
  kind: 'bar' | 'line' | 'donut' | 'funnel'
  unit: string
}
export interface Source {
  id: string
  name: string
  version: string
  kind: string
  created: string
  tables: {
    name: string
    rows: number
    columns: { name: string; type: string; primary: boolean }[]
    relations: { column: string; target: string; field: string }[]
  }[]
}
export interface Knowledge {
  title: string
  kind: string
  source: string
  text: string
  sql?: string
  scope?: string
  aliases?: string[]
}
export interface Step {
  id?: string
  node?: string
  name?: string
  title?: string
  status: string
  reason?: string
  detail?: string
  tool?: string
  ms?: number
  attempt?: number
}
export interface Turn {
  trace_id?: string
  question: string
  resolved_question?: string
  mode: string
  answer: string
  fallback_reason?: string
  charts?: Chart[]
  tool_trace?: string[]
  workflow?: Step[]
  parameters?: unknown[]
  sql?: string[]
  results?: { tool: string; result: { sql?: string } }[]
  analysis?: { steps: Step[]; status: string; repairs: number; error?: string }
  evidence?: {
    path: string
    detail: string
    status: string
    generated_at?: string
    metric_version?: string
  }[]
  knowledge?: { items: Knowledge[]; version: string }
  source?: Source
  choices?: string[]
}
export interface Session {
  id: string
  title: string
  revision: number
  turns: Turn[]
  context: {
    metric?: string
    query?: { date?: string; start_date?: string; end_date?: string }
    comparison?: string[]
    rank?: { direction: string; n: number }
    pending?: { choices?: string[] }
    source_id?: string
    table?: string
  }
}
export async function request(path: string, options?: RequestInit) {
  const response = await fetch('/api/' + path, options)
  if (response.status === 204) return
  const body = await response.json()
  if (!response.ok) throw Error(body.error || '请求失败，请刷新重试')
  return body
}

export const num = (v: number) => v.toLocaleString('zh-CN', { maximumFractionDigits: 6 })
export const url = (path: string) => '/evidence/' + path.split('/').map(encodeURIComponent).join('/')
export const sql = (t: Turn) => t.sql || t.results?.flatMap((i) => (i.result.sql ? [i.result.sql] : [])) || []
export const label = (s: Source) => s.name + ' · ' + s.version.slice(0, 8)
export const mode = (t: Turn) =>
  t.analysis?.status === 'blocked'
    ? '分析暂停'
    : (
        {
          source_model: '模型规划 · 本地查询',
          source_local: '本地查询',
          analysis: '多步分析',
          clarification: '待澄清',
          knowledge: '业务知识库',
          llm: '模型分析',
          cached_plan: '复用计划 · 重新取数',
          deterministic: '规则回答',
        } as Record<string, string>
      )[t.mode] || t.mode
export const kinds: Record<string, string> = {
  metric: '指标',
  term: '术语',
  document: '文档',
  sql: 'SQL 示例',
}

export function examples(s: Source, table: string) {
  const selected = s.tables.find((t) => t.name === table) || s.tables[0]
  const number = selected.columns.find(
    (c) => ['INTEGER', 'REAL'].includes(c.type) && !c.primary && !/(^id$|_id$|编号)/i.test(c.name),
  )
  const dimension = selected.columns.find((c) => c.type === 'TEXT' && !c.primary)
  const date = selected.columns.find((c) => c.type === 'DATE')
  const prefix = s.tables.length > 1 && !table ? selected.name + '表 ' : ''
  const list = ['共有多少行']
  if (dimension) list.push('按' + dimension.name + '统计记录数')
  if (number) {
    list.push(number.name + '平均值')
    if (dimension)
      list.push(
        '按' + dimension.name + '汇总' + number.name + '前3名',
        '按' + dimension.name + '汇总' + number.name + '并计算占比',
      )
    if (date) list.push('按月汇总' + number.name, '按月汇总' + number.name + '并分析环比')
  }
  return list.map((q) => prefix + q)
}
