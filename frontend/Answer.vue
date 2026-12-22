<script setup lang="ts">
import ChartView from './ChartView.vue'
import { type Turn, mode, sql, label, url } from './data'
import { Bot, FileText } from 'lucide-vue-next'
const props = defineProps<{ t: Turn }>()
defineEmits<{ report: [] }>()
const status: Record<string, string> = { ok: '完成', blocked: '暂停', skipped: '未执行', retry: '待纠错' }
const steps = props.t.analysis?.steps || []
const extra = new Set(steps.filter((s) => s.reason).map((s) => s.id)).size
const count = new Set(steps.map((s) => s.id)).size
const paragraphs = props.t.answer.split('\n\n')
const highlight = props.t.mode === 'analysis' && props.t.analysis?.status === 'complete'
</script>
<template>
  <article class="turn">
    <div class="message">{{ t.question }}</div>
    <div class="card reply">
      <div class="row">
        <Bot class="blue" /><strong>Data Agent</strong><small>{{ mode(t) }}</small>
        <button class="push" @click="$emit('report')"><FileText />本轮报告</button>
      </div>
      <p v-if="t.resolved_question && t.question !== t.resolved_question">
        实际查询 · {{ t.resolved_question }}
      </p>
      <p v-if="t.source">{{ label(t.source) }} · {{ t.source.created }}</p>
      <p v-if="t.fallback_reason">模型回退 · {{ t.fallback_reason }}</p>
      <details v-if="t.analysis" :open="t.analysis.status === 'blocked'" class="task-report">
        <summary>
          {{ t.analysis.status === 'complete' ? '分析完成' : '分析暂停' }} · {{ count }} 项任务
          <span v-if="extra"> · 追加 {{ extra }} 项复核</span>
          <span v-if="t.analysis.repairs"> · 纠错 {{ t.analysis.repairs }} 次</span>
        </summary>
        <ol>
          <li v-for="s in steps">
            {{ s.title }} · {{ s.attempt === 2 && s.status === 'ok' ? '纠错成功' : status[s.status] }}
            <p>
              {{ [s.tool, s.ms == null ? '' : s.ms + ' ms', s.reason, s.detail].filter(Boolean).join(' · ') }}
            </p>
          </li>
        </ol>
      </details>
      <div class="answer">
        <div v-if="highlight" class="prose lead">{{ paragraphs[0] }}</div>
        <div v-else v-for="text in paragraphs" class="prose">{{ text }}</div>
        <ChartView v-if="t.charts?.length" :charts="t.charts" />
        <template v-if="highlight">
          <div v-for="text in paragraphs.slice(1)" class="prose">{{ text }}</div>
        </template>
      </div>
      <details v-if="t.tool_trace?.length || t.workflow?.length || sql(t).length">
        <summary>执行过程与 SQL</summary>
        <p v-if="t.trace_id">Trace ID · {{ t.trace_id }}</p>
        <p>{{ t.tool_trace?.join(' → ') }}</p>
        <p v-for="s in t.workflow">
          {{
            [s.node, s.name, s.status, s.reason, s.detail, s.ms == null ? '' : s.ms + ' ms']
              .filter(Boolean)
              .join(' · ')
          }}
        </p>
        <pre v-for="statement in sql(t)">{{ statement }}</pre>
        <pre v-if="t.parameters?.length">绑定参数 · {{ JSON.stringify(t.parameters) }}</pre>
      </details>
      <details v-if="t.knowledge?.items.length">
        <summary>参考知识 · {{ t.knowledge.version }}</summary>
        <div v-for="k in t.knowledge.items">
          <a :href="url(k.source)" target="_blank" rel="noopener">{{ k.title }}</a>
          <p>{{ k.text }}</p>
          <pre v-if="k.sql">示例 SQL · {{ k.sql }}</pre>
        </div>
      </details>
      <details v-if="t.evidence?.length">
        <summary>证据与快照版本 · {{ t.evidence.length }}</summary>
        <p v-for="e in t.evidence">
          <a :href="url(e.path)" target="_blank" rel="noopener">{{ e.path }}</a> <br />{{
            [e.detail, e.status, e.metric_version, e.generated_at].filter(Boolean).join(' · ')
          }}
        </p>
      </details>
      <details v-if="t.results?.length">
        <summary>本轮工具数据</summary>
        <pre>{{ JSON.stringify(t.results, null, 2) }}</pre>
      </details>
    </div>
  </article>
</template>
