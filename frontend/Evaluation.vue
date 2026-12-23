<script setup lang="ts">
import { computed, ref, onMounted } from 'vue'
import { Play, RefreshCw, Activity, ClipboardCheck, History } from 'lucide-vue-next'
import { request, num } from './data'
import Benchmark from './Benchmark.vue'

interface Suite {
  name: string
  unavailable?: boolean
  date?: string
  passed: number
  total: number
  tokens?: number
  fallbacks?: number
  p50_ms: number | null
  p95_ms: number | null
  cases: {
    question: string; id: string; status: string; ms: number | null
    checks: {status: string; category: string; detail: string}[]
  }[]
}
interface Evaluation {
  archive: Suite[]
  running: boolean
  offline?: {
    date: string
    version: string
    suites: Suite[]
    retrieval: {
      top1_hits: number; cases: number; negatives: number; abstained: number; 'macro_recall@3': number
      misses: {question: string; expected: string[]; actual: string[]}[]
    }
  }
  runtime: {
    requests: number; p50_ms: number | null; p95_ms: number | null; tokens: number
    cache_hits: number; model_calls: number; fallbacks: number; errors: number; blocked: number
    langfuse: {state: string; sent: number; failed: number; dropped: number}
    recent: {
      id: string; start_ms: number; ms: number; mode: string; outcome: string; http: number; tokens: number
      spans: {name: string; ms: number; failed: boolean}[]
    }[]
  }
}
const tabs = [
  {text:'问答监控',icon:Activity},
  {text:'离线回归',icon:ClipboardCheck},
  {text:'历史模型评测',icon:History},
  {text:'实验与错题',icon:ClipboardCheck},
]
const tab = ref(0)
const revision = ref(0)
const waiting = ref(false)
const message = ref('')
const data = ref<Evaluation>()
const runtime = computed(() => data.value?.runtime)
const exporter = computed(() => runtime.value?.langfuse)
const retrieval = computed(() => data.value?.offline?.retrieval)
const suites = computed(() => tab.value === 2 ? data.value?.archive : data.value?.offline?.suites)
const failuresOnly = ref(false)
const names:Record<string,string> = {
  disabled:'未启用', invalid:'请检查配置', enabled:'已启用', error:'错误', blocked:'暂停', ok:'完成',
  clarification:'待澄清', deterministic:'规则问答', llm:'模型问答', analysis:'多步分析', cached_plan:'复用计划',
  source_model:'模型规划', source_local:'本地查询', knowledge:'知识查询', other:'其他',
  answer:'完整处理', model:'模型请求', retrieve:'知识检索', query_source:'快照 SQL', query_sql:'内置 SQL',
  get_kpis:'指标查询', get_data_quality:'质量检查', get_rfm:'用户分群', get_funnel:'漏斗查询',
}
const duration = (ms: number | null) => ms == null ? '—' : ms < 1000 ? num(ms)+' ms' : (ms/1000).toFixed(2)+' s'
const metrics = computed(() => {
  const r = runtime.value
  if (!r) return []
  return [
    ['问答请求',r.requests], ['中位耗时',duration(r.p50_ms)], ['P95 耗时',duration(r.p95_ms)],
    ['已报告 Tokens',num(r.tokens)], ['模型调用',r.model_calls], ['计划复用',r.cache_hits],
    ['模型回退',r.fallbacks], ['错误 / 暂停',r.errors+' / '+r.blocked]
  ]
})
async function load(run = false) {
  if (waiting.value) return
  if (tab.value === 3) {
    revision.value++
    return
  }
  message.value = ''
  waiting.value = true
  try {
    if (run) await request('evaluations/offline',{method:'POST',headers:{'x-evaluate':'offline'}})
    data.value = await request('evaluations')
  } catch (e) {
    message.value = (e as Error).message
  } finally { waiting.value = false }
}
onMounted(() => load())
</script>
<template>
  <section class="evaluation">
    <div class="row wrap tabs">
      <button v-for="(t,i) in tabs" :aria-pressed="tab === i" @click="tab=i;failuresOnly=false">
        <component :is="t.icon"/>{{t.text}}
      </button>
      <button class="push" :disabled="waiting" @click="load()"><RefreshCw/>刷新</button>
    </div>
    <p class="warn" v-if="message">{{message}}</p>
    <template v-if="tab===0 && runtime && exporter">
      <p>当前浏览器 · 本进程最近 500 次问答中属于你的记录。耗时为服务端处理时间，不含预览和离线回归。</p>
      <div class="kpis">
        <div v-for="[title,value] in metrics" class="card"><small>{{title}}</small><b>{{value}}</b></div>
      </div>
      <div class="row wrap integration">
        <b>Langfuse · {{names[exporter.state]}}</b>
        <small v-if="exporter.state==='enabled'">服务累计送达 {{exporter.sent}} · 失败 {{exporter.failed}} · 队列丢弃 {{exporter.dropped}}</small>
        <small v-else>仅记录本地耗时与调用统计</small>
      </div>
      <h3>最近链路 <small>最多 25 条</small></h3>
      <p v-if="!runtime.recent.length">发送一条问题后，可在这里查看本轮耗时和工具调用。</p>
      <details v-for="r in runtime.recent" :key="r.id" class="trace">
        <summary>{{new Date(r.start_ms).toLocaleTimeString()}}　{{names[r.mode]}} · {{names[r.outcome]}}　{{duration(r.ms)}}　{{r.tokens}} tokens</summary>
        <small>Trace ID　{{r.id}}　HTTP {{r.http}}</small>
        <div class="row span" v-for="s in r.spans">
          <span>{{names[s.name]||s.name}}</span>
          <div><i :class="{bad:s.failed}" :style="{width:Math.min(100,100*s.ms/(r.ms||1))+'%'}"></i></div>
          <small>{{s.failed?'失败 · ':''}}{{duration(s.ms)}}</small>
        </div>
      </details>
    </template>
    <template v-if="tab===1">
      <div class="row wrap">
        <p>固定题库 · 20 道业务题、5 道 SQL 题和 33 道检索题。仅用本地规则，不调用模型。</p>
        <button class="primary push" :disabled="waiting || data?.running" @click="load(true)">
          <Play/>{{waiting || data?.running ? '运行中…' : '运行离线评测'}}
        </button>
      </div>
      <template v-if="data?.offline && retrieval">
        <p>{{new Date(data.offline.date).toLocaleString()}} · {{data.offline.version}} · 耗时包含回答和图表生成，不含评分</p>
        <div class="card retrieval">
          <strong>知识检索</strong>
          <div class="row wrap">
            <span>首位命中 {{retrieval.top1_hits}} / {{retrieval.cases}}</span>
            <span>前三条宏平均召回率 {{num(retrieval['macro_recall@3']*100)}}%</span>
            <span>无关问题正确拒答 {{retrieval.abstained}} / {{retrieval.negatives}}</span>
          </div>
          <p v-for="m in retrieval.misses">{{m.question}} · 预期 {{m.expected.join('、')}} · 返回 {{m.actual.join('、')}}</p>
        </div>
      </template>
      <p v-else>尚无评测结果。运行后保留本次服务启动以来最近一轮成绩。</p>
    </template>
    <p v-if="tab===2">历史真实模型记录 · 固定题曾用于调试，成绩仅反映该题集。未记录逐题耗时的批次显示为「—」。</p>
    <Benchmark v-if="tab===3" :key="revision" />
    <div v-if="(tab===1 || tab===2) && suites">
      <label class="filter"><input type="checkbox" v-model="failuresOnly"/> 仅看未通过题目</label>
      <div class="card suite" v-for="s in suites" :key="s.name">
        <b>{{s.name}}</b>
        <p v-if="s.unavailable">历史文件不可用</p>
        <template v-else>
          <div class="row wrap">
            <strong>{{s.passed}} / {{s.total}} 通过</strong>
            <span>中位耗时 {{duration(s.p50_ms)}}</span><span>P95 {{duration(s.p95_ms)}}</span>
            <span v-if="s.tokens!=null">{{num(s.tokens)}} tokens · {{s.fallbacks}} 次回退</span>
          </div>
          <p v-if="s.date">{{new Date(s.date).toLocaleString()}}</p>
          <details>
            <summary>逐题结果 · {{s.total-s.passed}} 道未通过</summary>
            <div v-for="c in s.cases.filter(c=>!failuresOnly || c.status!=='pass')" class="case">
              <div class="row wrap">
                <b :class="{bad:c.status!=='pass'}">{{c.id}} · {{c.status==='pass'?'通过':'未通过'}}</b>
                <span>{{c.question}}</span><small class="push">{{duration(c.ms)}}</small>
              </div>
              <p v-for="check in c.checks">{{check.status==='skip'?'跳过':'未通过'}} · {{check.category}} · {{check.detail}}</p>
            </div>
          </details>
        </template>
      </div>
    </div>
  </section>
</template>
<style scoped>
.evaluation{padding:18px 24px 30px;background:#f6f8fc;min-height:450px;overflow-wrap:anywhere}
.tabs{margin-bottom:18px;gap:5px}
.tabs button{background:white;color:#445573}
.tabs button[aria-pressed=true]{background:#3558d6;color:white}
.kpis{margin-top:16px;gap:10px}
.kpis b{font-size:21px}
.integration,.trace,.retrieval{background:#eef3ff;padding:12px 16px;border-radius:10px}
.trace{background:white;margin:8px 0;border:1px solid var(--edge)}
.span{margin-top:10px;font-size:12px}
.span span{min-width:90px}
.span div{flex:1;background:#edf1f9;border-radius:4px}
.span i{display:block;background:#4368de;height:7px;min-width:3px;border-radius:4px}
.span i.bad{background:#c45e20}
.suite{margin-top:12px}
.suite .row,.retrieval .row{margin:9px 0;gap:10px 22px;font-size:13px}
.suite strong{font-size:18px;color:var(--blue)}
.case{border-top:1px solid var(--edge);padding:3px 0}
.case b{color:#137764}
.case b.bad{color:#af4b17}
.filter{display:block;text-align:right;margin-top:12px;font-size:13px}
@media(max-width:600px){.evaluation{padding:12px}.tabs button{padding:6px;font-size:12px}.kpis b{font-size:16px}}
</style>
