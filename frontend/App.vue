<script setup lang="ts">
import { ref, computed, nextTick, onMounted, onUnmounted } from 'vue'
import {
  Database,
  BookOpen,
  Activity,
  Plus,
  Trash2,
  MessageSquare,
  FileText,
  ArrowUp,
  ChartNoAxesCombined,
  PanelLeft,
  X,
  ArrowUpRight,
  Sparkles,
  Download,
  Search,
  CalendarRange,
  CircleCheck,
  Upload,
} from 'lucide-vue-next'
import {
  request,
  num,
  label,
  examples,
  url,
  kinds,
  type Source,
  type Chart,
  type Turn,
  type Session,
  type Knowledge,
} from './data'
import { report, download } from './report'
import Answer from './Answer.vue'
import Evaluation from './Evaluation.vue'
import ChartView from './ChartView.vue'

const active = ref<Session>()
const sessions = ref<Session[]>([])
const sources = ref<Source[]>([])
const sourceId = ref(''),
  table = ref(''),
  allowModel = ref(false)
const source = computed(() => sources.value.find((s) => s.id === sourceId.value))
const turns = computed(() => active.value?.turns || [])
const dash = ref<{
  charts: Chart[]
  results: { result: Record<string, number | string> }[]
  manifest: { metric_version: string }
}>()
const kpis = computed(() => {
  const d = dash.value?.results[0].result
  if (!d || d.status !== 'snapshot') return []
  return [
    ['成交总额 GMV', 'gmv'],
    ['付费用户', 'paying_users'],
    ['客单价', 'aov'],
    ['复购率', 'repurchase_rate'],
  ].map(([name, key]) => [
    name,
    typeof d[key] !== 'number'
      ? '—'
      : key === 'repurchase_rate'
        ? (d[key] * 100).toFixed(2) + '%'
        : num(d[key]),
  ])
})
const daily = computed(() => dash.value?.charts.find((c) => c.kind === 'line'))
const context = computed(() => {
  const c = active.value?.context
  if (sourceId.value) return '本地只读查询 · 最多返回 50 行'
  const q = c?.query
  return (
    [
      c?.pending ? '待澄清' : '',
      c?.metric,
      c?.comparison?.join(' → ') || q?.date || (q?.start_date && q.start_date + ' 至 ' + q.end_date),
      c?.rank && c.rank.direction + '前 ' + c.rank.n + ' 天',
    ]
      .filter(Boolean)
      .join(' · ') || '支持多轮追问'
  )
})
const prompts = [
  ['增长诊断', '分析 11 月销售额增长的原因，并判断增长是否健康。'],
  ['品牌排行', '购买用户数最多的前 5 个品牌是哪些？'],
  ['转化漏斗', '严格漏斗各阶段有多少人？'],
  ['用户分群', 'RFM 各分群的消费金额占比如何？'],
]
const busy = ref(false),
  error = ref(''),
  pending = ref(''),
  preview = ref(''),
  question = ref('')
const nav = ref(window.innerWidth > 850),
  llm = ref(false)
const mobile = window.matchMedia('(max-width: 850px)')
const adjustNav = () => { nav.value = !mobile.matches }
mobile.addEventListener('change', adjustNav)
onUnmounted(() => mobile.removeEventListener('change', adjustNav))
const dialog = ref<HTMLDialogElement>(),
  panel = ref(''),
  content = ref('')
const input = ref<HTMLTextAreaElement>(),
  feed = ref<HTMLElement>()
const profiles = ref<{ name: string; kind: string }[]>([]),
  profile = ref('')
const file = ref<HTMLInputElement>()
const search = ref(''),
  kind = ref(''),
  library = ref<{ items: Knowledge[]; version: string; counts: Record<string, number> }>()

async function run(action: () => Promise<void>) {
  if (busy.value) return
  busy.value = true
  error.value = ''
  try {
    await action()
  } catch (e) {
    error.value = (e as Error).message
  } finally {
    busy.value = false
  }
}
async function list() {
  sessions.value = await request('sessions')
}
async function readSources() {
  sources.value = (await request('sources')).items
}
function remember(id?: string) {
  if (id) localStorage.setItem('commerce.active', id)
  else localStorage.removeItem('commerce.active')
}
function scroll() {
  nextTick(() => feed.value?.querySelector('article:last-child')?.scrollIntoView({ block: 'start' }))
}
function close() {
  dialog.value?.close()
  panel.value = ''
  content.value = ''
}
function reset(id = '') {
  close()
  if (window.innerWidth <= 850) nav.value = false
  active.value = undefined
  remember()
  question.value = ''
  sourceId.value = id
  table.value = ''
  allowModel.value = false
  error.value = ''
  if (feed.value) feed.value.scrollTop = 0
}
async function select(id: string) {
  const state: Session = await request('sessions/' + id)
  await readSources()
  reset(state.context.source_id)
  table.value = state.context.table || ''
  active.value = state
  remember(id)
  scroll()
}
function remove() {
  if (!active.value || !confirm('确定删除当前会话及所有回答？')) return
  run(async () => {
    await request('sessions/' + active.value!.id, { method: 'DELETE' })
    reset(source.value?.id)
    await list()
  })
}
onMounted(() =>
  run(async () => {
    const health = await request('health')
    llm.value = health.llm_enabled
    await Promise.all([readSources(), list(), request('dashboard').then((d) => (dash.value = d))])
    const id = localStorage.getItem('commerce.active')
    if (id && sessions.value.some((s) => s.id === id)) await select(id)
  }),
)
function ask(q: string) {
  q = q.trim()
  if (!q || (sourceId.value && !source.value)) return
  run(async () => {
    if (!active.value) active.value = await request('sessions', { method: 'POST' })
    const state = active.value!
    remember(state.id)
    const options = {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        question: q,
        session_id: state.id,
        revision: state.revision,
        source_id: sourceId.value || null,
        table: table.value || null,
        use_model: !!sourceId.value && allowModel.value,
      }),
    }
    pending.value = q
    question.value = ''
    scroll()
    const controller = new AbortController()
    const timer = setTimeout(async () => {
      if (sourceId.value) return
      try {
        const result = await request('preview', { ...options, signal: controller.signal })
        if (!controller.signal.aborted) preview.value = result.answer
      } catch {
        /* A preview can expire before the final response. */
      }
    }, 2000)
    try {
      const answer = await request('ask', options)
      state.revision = answer.revision
      state.context = answer.context
      state.turns.push(answer)
    } catch (e) {
      question.value = q
      throw e
    } finally {
      clearTimeout(timer)
      controller.abort()
      pending.value = preview.value = ''
      scroll()
    }
    await list()
  })
}

function open(name: string) {
  panel.value = name
  error.value = ''
  dialog.value!.showModal()
}
function manager() {
  open('数据源管理')
  run(async () => {
    await readSources()
    profiles.value = await request('source-profiles')
    profile.value = profiles.value[0]?.name || ''
  })
}
function load(demo = false, sync = false) {
  run(async () => {
    let item: Source
    if (sync)
      item = await request('sources/sync?profile=' + encodeURIComponent(profile.value), {
        method: 'POST',
        headers: { 'x-source-sync': '1' },
      })
    else {
      const selected = demo
        ? new File(
            [
              '日期,地区,类别,金额\n2025-01-02,华东,办公,380\n2025-01-12,华南,数码,520\n2025-02-03,华东,数码,660\n2025-02-14,华北,办公,260\n2025-02-19,华南,办公,120\n',
            ],
            '示例销售.csv',
            { type: 'text/csv' },
          )
        : file.value?.files?.[0]
      if (!selected?.size || selected.size > 10485760) throw Error('请选择 10 MiB 以内的非空文件。')
      const body = new FormData()
      body.append('file', selected)
      item = await request('sources', { method: 'POST', body })
    }
    await readSources()
    reset(item.id)
  })
}
function forget(s: Source) {
  if (confirm('删除「' + s.name + '」的本地快照？历史回答和图表会保留。'))
    run(async () => {
      await request('sources/' + s.id, { method: 'DELETE' })
      await readSources()
      if (sourceId.value === s.id) reset()
    })
}
function browse() {
  open('业务知识库')
  lookup('')
}
function lookup(category: string) {
  run(async () => {
    kind.value = category
    library.value = await request(
      'knowledge?' + new URLSearchParams({ q: search.value, kind: category, limit: '50' }),
    )
  })
}
function fill(k: Knowledge) {
  resetIfMobile()
  question.value = k.title + (k.kind === 'sql' ? '' : k.kind === 'metric' ? '的定义是什么？' : '是什么意思？')
  close()
  input.value?.focus()
}
function resetIfMobile() {
  if (window.innerWidth <= 850) nav.value = false
}
function showReport(items: Turn[]) {
  run(async () => {
    content.value = report(items)
    open('分析报告')
  })
}
</script>

<template>
  <div class="shell" :class="{ expanded: nav }">
    <div v-if="nav" class="shade" @click="nav = false"></div>
    <aside v-show="nav">
      <div class="brand row">
        <span><ChartNoAxesCombined /></span>Data Agent<button
          class="push mobile"
          @click="nav = false"
          aria-label="关闭菜单"
        >
          <X />
        </button>
      </div>
      <button class="primary" :disabled="busy" @click="reset(source?.id)"><Plus />新建分析</button>
      <button id="source-open" :disabled="busy" @click="manager"><Database />数据源管理</button>
      <button
        id="browse"
        :disabled="busy || !!sourceId"
        @click="browse"
      >
        <BookOpen />业务知识库
      </button>
      <button id="evaluation" :disabled="busy" @click="open('评测中心')"><Activity />评测中心</button>
      <small class="caption">历史会话</small>
      <div class="sessions">
        <button
          v-for="s in sessions"
          :key="s.id"
          :disabled="busy"
          :aria-current="active?.id === s.id"
          @click="run(() => select(s.id))"
        >
          <MessageSquare /><span>{{ s.title || '新会话' }}</span
          ><small>{{ s.revision }}</small>
        </button>
        <small v-if="!sessions.length">提问后会在这里保存记录</small>
      </div>
      <div class="status row"><i></i>{{ llm ? '模型已配置' : '本地规则模式' }}<small>FastAPI</small></div>
    </aside>
    <main>
      <header class="row">
        <button aria-label="切换菜单" @click="nav = !nav"><PanelLeft /></button>
        <b class="desktop">分析工作台</b><span class="divider desktop"></span>
        <Database class="desktop" />
        <select
          id="source-picker"
          aria-label="分析数据源"
          :value="sourceId"
          :disabled="busy"
          @change="reset(($event.target as HTMLSelectElement).value)"
        >
          <option value="">电商经营快照</option>
          <option v-for="s in sources" :value="s.id">{{ label(s) }}</option>
          <option v-if="sourceId && !source" :value="sourceId">已删除的快照</option>
        </select>
        <button class="push" :disabled="busy" v-if="turns.length" @click="showReport(turns)">
          <FileText />会话报告
        </button>
        <button class="push" v-else :disabled="busy" @click="manager"><Upload />导入数据</button>
        <button v-if="active" title="删除会话" :disabled="busy" @click="remove"><Trash2 /></button>
      </header>
      <div class="feed" ref="feed">
        <div class="width">
          <template v-if="!turns.length && !pending && !sourceId">
            <div class="heading row wrap">
              <h1>经营概览</h1>
              <small v-if="daily" class="row"
                ><CalendarRange />{{ daily.labels[0] }} 至 {{ daily.labels.at(-1) }}</small
              >
            </div>
            <div class="kpis">
              <div v-for="[key, value] in kpis" class="card">
                <small>{{ key }}</small
                ><b>{{ value }}</b>
              </div>
            </div>
            <div class="overview">
              <div class="card">
                <ChartView v-if="dash?.charts.length" :charts="dash.charts" />
                <p v-else>{{ busy ? '正在加载经营数据…' : '暂时没有可用的快照图表' }}</p>
              </div>
              <div class="card prompts">
                <strong class="row"><Sparkles class="blue" />推荐分析</strong>
                <button
                  v-for="([name, q], i) in prompts"
                  :class="{ diagnose: i === 0 }"
                  :disabled="busy"
                  @click="ask(q)"
                >
                  <span
                    ><b>{{ name }}</b
                    >{{ q }}</span
                  ><ArrowUpRight />
                </button>
              </div>
            </div>
            <small v-if="dash" class="row hint"
              ><CircleCheck />口径版本 {{ dash.manifest.metric_version }} ·
              标记日期需核对订单与采集记录</small
            >
          </template>
          <div v-if="source" id="source-info" class="card">
            <strong>{{ label(source) }}</strong>
            <p>{{ source.kind }} · {{ source.created }}</p>
            <details
              v-for="t in source.tables"
              :open="!turns.length && (t.name === table || source.tables.length === 1)"
            >
              <summary>{{ t.name }} · {{ num(t.rows) }} 行</summary>
              <div class="row wrap">
                <code v-for="c in t.columns">{{ c.name }} · {{ c.primary ? 'PK ' : '' }}{{ c.type }}</code>
              </div>
              <p v-for="r in t.relations">{{ r.column }} → {{ r.target }}.{{ r.field || '主键' }}</p>
            </details>
            <div id="external-examples" class="row wrap">
              <button v-for="q in examples(source, table)" :disabled="busy" @click="ask(q)">{{ q }}</button>
            </div>
          </div>
          <p v-if="sourceId && !source">原始快照已删除，仅可查看历史分析。</p>
          <Answer v-for="(t, i) in turns" :key="active!.id + i" :t="t" @report="showReport([t])" />
          <article v-if="pending">
            <div class="message">{{ pending }}</div>
            <div class="card">
              <strong>{{ preview ? '本地预览 · 等待最终结果' : '正在查询工具证据…' }}</strong>
              <div class="answer">{{ preview }}</div>
            </div>
          </article>
        </div>
      </div>
      <footer class="width">
        <p class="warn" v-if="error && !panel" role="alert">{{ error }}</p>
        <div class="row wrap choices">
          <button v-for="c in active?.context.pending?.choices" :disabled="busy" @click="ask(c)">
            {{ c }}
          </button>
        </div>
        <div v-if="source" class="row wrap ext">
          <select aria-label="选择数据表" v-model="table" :disabled="busy">
            <option value="">自动选表</option>
            <option v-for="t in source.tables" :value="t.name">{{ t.name }}</option>
          </select>
          <label
            ><input type="checkbox" v-model="allowModel" :disabled="busy || !llm" />
            允许发送问题与表结构给模型</label
          >
        </div>
        <form class="composer" @submit.prevent="ask(question)">
          <textarea
            id="question"
            ref="input"
            rows="2"
            maxlength="4000"
            v-model="question"
            :disabled="busy || (!!sourceId && !source)"
            aria-label="输入问题"
            :placeholder="
              sourceId
                ? '输入问题，例如按地区汇总金额…'
                : '输入问题，例如 11 月 17 日 GMV 暴涨，能写成活动增长吗？'
            "
            @keydown.enter.exact="
              (e) => {
                if (!e.isComposing) {
                  e.preventDefault()
                  ask(question)
                }
              }
            "
          ></textarea>
          <div class="row">
            <small>{{ context }}</small
            ><small class="push desktop">Shift + Enter 换行</small>
            <button id="ask" class="primary" :disabled="busy || !question.trim() || (!!sourceId && !source)">
              <ArrowUp />{{ pending ? '分析中' : '发送' }}
            </button>
          </div>
        </form>
      </footer>
    </main>
  </div>
  <dialog ref="dialog" :class="{ wide: panel === '分析报告' || panel === '评测中心' }" @cancel="close">
    <div class="row modal-title">
      <strong>{{ panel }}</strong>
      <button v-if="content" class="primary push" @click="download(content)"><Download />下载 HTML</button>
      <button :class="{ push: !content }" @click="close" aria-label="关闭"><X /></button>
    </div>
    <p v-if="error" role="alert" class="warn">{{ error }}</p>
    <Evaluation v-if="panel === '评测中心'" />
    <div class="body" v-if="panel === '数据源管理'">
      <strong>上传本地文件</strong>
      <p>CSV、Excel (.xlsx) 或 SQLite，最大 10 MiB。切换快照将开启新会话。</p>
      <input type="file" ref="file" accept=".csv,.xlsx,.sqlite,.sqlite3,.db" />
      <div class="row wrap">
        <button class="primary" :disabled="busy" @click="load()">导入文件</button>
        <button id="file-demo" :disabled="busy" @click="load(true)">载入示例销售表</button>
      </div>
      <h3>数据库同步</h3>
      <p v-if="!profiles.length">未配置 MySQL 或 PostgreSQL。可在服务端设置 AGENT_SOURCES_FILE 后重启。</p>
      <div v-else class="row wrap">
        <select v-model="profile">
          <option v-for="p in profiles" :value="p.name">{{ p.name }} · {{ p.kind }}</option>
        </select>
        <button :disabled="busy" @click="load(false, true)">同步为新快照</button>
      </div>
      <h3>已有快照</h3>
      <div v-for="s in sources" class="card">
        <b>{{ label(s) }}</b>
        <p>{{ s.tables.length }} 张表 · {{ s.created }}</p>
        <div class="row">
          <button :disabled="busy" @click="reset(s.id)">新会话中使用</button
          ><button :disabled="busy" @click="forget(s)">删除快照</button>
        </div>
      </div>
      <small v-if="!sources.length">暂无导入记录</small>
    </div>
    <div v-if="panel === '业务知识库'" class="body">
      <form class="row" @submit.prevent="lookup(kind)">
        <input type="search" placeholder="搜索指标、术语或 SQL" maxlength="300" v-model="search" />
        <button class="primary" :disabled="busy"><Search />检索</button>
      </form>
      <div class="row wrap categories">
        <button
          v-for="(v, k) in { '': '全部', ...kinds }"
          :aria-pressed="k === kind"
          :disabled="busy"
          @click="lookup(String(k))"
        >
          {{ v }} {{ library?.counts[k] }}
        </button>
      </div>
      <small>{{ library?.items.length }} 条结果 · {{ library?.version }}</small>
      <div v-for="k in library?.items" class="card">
        <b>{{ k.title }}</b>
        <p>{{ k.text }}</p>
        <p>{{ k.aliases?.join(' · ') }} {{ k.scope }}</p>
        <pre v-if="k.sql">{{ k.sql }}</pre>
        <a target="_blank" rel="noopener" :href="url(k.source)">{{ k.source }}</a>
        <button v-if="k.kind !== 'document'" @click="fill(k)">填入问题</button>
      </div>
    </div>
    <iframe v-if="content" title="分析报告预览" sandbox="" :srcdoc="content"></iframe>
  </dialog>
</template>
