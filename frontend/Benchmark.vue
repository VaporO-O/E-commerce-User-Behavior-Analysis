<script setup lang="ts">
import {computed, onMounted, ref} from 'vue'
import {num, request} from './data'

interface Score {
  passed: number
  total: number
  p95_ms: number
  recall3?: number
}
interface Archive {
  created: string
  dataset: string
  turns: number
  summary: Score
  before: Score
  development: Score
  delta: {fixed:string[], regressed:string[]}
  suites: Record<string,Score>
  splits: Record<string,Score>
  model: Score & {model:string, tokens:number}
  experiments: Record<string,Record<string,Score>>
  failures: {
    id: string
    engine: string
    split: string
    trace_id: string
    failures: string[]
    turns: {question:string, expected:unknown, answer:string, hits:string[], tools:string[], sql:string[]}[]
  }[]
}
const report = ref<Archive>()
const error = ref('')
const filter = ref('')
const names: Record<string,string> = {
  dev:'开发集', validation:'验证集', test:'预留测试集', model_plan:'模型抽测',
  business:'业务指标', memory:'多轮记忆', planning:'任务规划', rag:'知识检索', robustness:'异常处理',
  sql:'SQL 查询', performance:'快照缓存', baseline:'原检索', current:'当前', bm25:'BM25',
  tfidf:'TF-IDF', hybrid:'词法融合', no_memory:'关闭记忆', single:'单步', no_alias:'关闭字段别名',
  uncached:'关闭缓存', routing:'工具路由', evidence:'证据缺失', boundary:'口径边界',
  retrieval:'检索漏召回', metric:'指标选择', execution_accuracy:'执行结果', answer:'回答数值'
}
const label = (k:string) => names[k] || k
const score = (s:Score) => s.passed+' / '+s.total
const tags = computed(()=> [...new Set(report.value?.failures.flatMap(c=>c.failures))])
const failures = computed(()=>report.value?.failures.filter(c=>!filter.value || c.failures.includes(filter.value)))
onMounted(async()=>{
  try { report.value = await request('evaluations/benchmark') }
  catch(e) { error.value = (e as Error).message }
})
</script>

<template>
  <div class="benchmark" v-if="report">
    <div class="row wrap heading">
      <strong>评测归档 · {{report.turns}} 轮</strong>
      <small>AI 合成题，待人工复核</small>
      <small class="push">{{new Date(report.created).toLocaleDateString()}} · {{report.dataset.slice(0,8)}}</small>
    </div>
    <div class="kpis">
      <div class="card"><small>离线全量</small><b>{{score(report.summary)}}</b>包含开发与验证集</div>
      <div class="card"><small>开发与验证</small><b>{{report.before.passed}} → {{report.development.passed}}</b>
        共 {{report.before.total}} 题 · 回退 {{report.delta.regressed.length}} 题</div>
      <div class="card"><small>预留测试集</small><b>{{score(report.splits.test)}}</b>仅离线运行</div>
      <div class="card"><small>真实模型规划</small><b>{{score(report.model)}}</b>SQL 开发题抽测</div>
    </div>
    <div class="card breakdown">
      <div v-for="(s,k) in report.suites" :key="k">
        <div class="row">{{label(k)}}<strong class="push">{{score(s)}}</strong></div>
        <div class="track"><i :style="{width:100*s.passed/s.total+'%'}"/></div>
      </div>
    </div>
    <h3>消融实验 <small>仅开发与验证集 · {{score(report.splits.dev)}} 和 {{score(report.splits.validation)}}</small></h3>
    <div class="card comparisons">
      <div class="row wrap" v-for="(variants,k) in report.experiments" :key="k">
        <strong>{{label(k)}}</strong>
        <span v-for="(s,v) in variants" :key="v" :class="{current:v==='current'}">
          {{label(v)}} {{k==='performance'?'P95 '+s.p95_ms+' ms':score(s)}}
        </span>
      </div>
    </div>
    <div class="row heading wrap">
      <h3>未通过用例 · {{failures?.length}}</h3>
      <select v-model="filter" aria-label="筛选错题类型" class="push">
        <option value="">全部类型</option>
        <option v-for="tag in tags" :value="tag">{{label(tag)}}</option>
      </select>
    </div>
    <details v-for="c in failures" :key="c.trace_id" class="case">
      <summary><b>{{c.id}} · {{label(c.engine==='offline'?c.split:c.engine)}}</b>
        {{c.turns[0].question}} <small>{{c.failures.map(label).join(' · ')}}</small>
      </summary>
      <div v-for="(t,i) in c.turns" :key="i">
        <p v-if="i">{{t.question}}</p>
        <p>预期 <code>{{JSON.stringify(t.expected)}}</code></p>
        <p>实际 {{t.answer || t.hits.join('、') || '没有返回结果'}}</p>
        <p v-if="t.tools.length">调用 {{t.tools.join(' → ')}}</p>
        <code v-for="sql in t.sql">{{sql}}</code>
      </div>
      <small>Trace ID · {{c.trace_id}}</small>
    </details>
    <p>模型抽测使用 {{report.model.model}}，共报告 {{num(report.model.tokens)}} tokens。刷新只读取归档，不调用模型。</p>
  </div>
  <p v-else>{{error || '正在读取评测归档…'}}</p>
</template>

<style scoped>
.heading{margin:14px 0;gap:10px}
.heading h3{margin:0}
.kpis{gap:10px;margin-bottom:12px}
.kpis .card{font-size:12px;color:#5f708b;padding:14px}
.kpis b{font-size:22px;margin:5px 0;color:#183259}
.breakdown{display:grid;grid-template-columns:repeat(3,1fr);gap:16px 26px;font-size:13px;padding:16px}
.track{margin-top:7px;background:#edf1f8;border-radius:4px;overflow:hidden}
.track i{display:block;height:5px;background:#4668d7}
.comparisons{padding:4px 16px;font-size:13px}
.comparisons .row{padding:9px 0;gap:5px 16px}
.comparisons .row+.row{border-top:1px solid var(--edge)}
.comparisons strong{min-width:66px}
.current{color:#087661;font-weight:600}
.case{background:white;border:1px solid var(--edge);border-radius:10px;margin:7px 0;padding:12px;font-size:13px}
.case b{margin-right:10px;color:#a8461a}
.case summary small{margin-left:6px}
.case code{white-space:pre-wrap;font-size:12px;color:#344995}
.case>small{display:block;margin-top:10px}
@media(max-width:760px){.kpis,.breakdown{grid-template-columns:repeat(2,minmax(0,1fr))}.breakdown{gap:12px}.kpis b{font-size:17px}}
</style>
