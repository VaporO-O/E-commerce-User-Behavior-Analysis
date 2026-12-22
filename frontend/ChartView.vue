<script setup lang="ts">
import { ref, computed, watch, onMounted, onBeforeUnmount } from 'vue'
import { Download, ChartColumn, ChartLine, Table2, ChartPie, CalendarDays, Funnel } from 'lucide-vue-next'
import { init, option, png, type View } from './plot'
import { type Chart, num } from './data'

const props = defineProps<{ charts: Chart[] }>()
const index = ref(0)
const current = computed(() => props.charts[index.value])
const view = ref<View>(current.value.kind)
const box = ref<HTMLElement>()
const modes = computed(() => {
  const c = current.value
  const choices: { id: View; name: string; icon: typeof ChartLine }[] = []
  if (c.kind === 'funnel') choices.push({ id: 'funnel', name: '漏斗图', icon: Funnel })
  if (c.kind === 'donut') choices.push({ id: 'donut', name: '环形图', icon: ChartPie })
  if (c.kind === 'line') choices.push({ id: 'line', name: '折线图', icon: ChartLine })
  choices.push({ id: 'bar', name: '柱状图', icon: ChartColumn })
  if (
    c.kind === 'line' &&
    c.labels.every((d) => /^\d{4}-\d\d-\d\d$/.test(d)) &&
    Date.parse(c.labels.at(-1)!) - Date.parse(c.labels[0]) === (c.labels.length - 1) * 86400000
  )
    choices.push({ id: 'calendar', name: '日历热力图', icon: CalendarDays })
  choices.push({ id: 'table', name: '数据表', icon: Table2 })
  return choices
})
let instance: ReturnType<typeof init> | undefined
function render() {
  if (!box.value?.clientWidth || view.value === 'table') return
  if (!instance) instance = init(box.value)
  else instance.resize()
  instance.setOption(option(current.value, view.value, box.value.clientWidth < 580), true)
}
const observer = new ResizeObserver(render)
onMounted(() => observer.observe(box.value!))
onBeforeUnmount(() => {
  observer.disconnect()
  instance?.dispose()
})
watch(current, (c) => (view.value = c.kind))
watch([view, current], render, { flush: 'post' })
function save() {
  const a = document.createElement('a')
  a.download = current.value.title + '.png'
  a.href = png(current.value, view.value)
  a.click()
}
</script>
<template>
  <div class="plot">
    <div class="row wrap">
      <select v-if="charts.length > 1" aria-label="切换分析指标" v-model="index">
        <option v-for="(c, i) in charts" :value="i">{{ c.title }}</option>
      </select>
      <strong v-else>{{ current.title }}</strong>
      <div class="tools row">
        <button
          v-for="m in modes"
          :title="m.name"
          :aria-label="m.name"
          :aria-pressed="view === m.id"
          @click="view = m.id"
        >
          <component :is="m.icon" />
        </button>
        <button v-if="view !== 'table'" title="下载 PNG" aria-label="下载 PNG" @click="save">
          <Download />
        </button>
      </div>
    </div>
    <div
      v-show="view !== 'table'"
      ref="box"
      class="canvas"
      role="img"
      :aria-label="current.title + '，共 ' + current.values.length + ' 组，可切换数据表'"
    ></div>
    <div v-if="view === 'table'" class="sheet">
      <table>
        <thead>
          <tr>
            <th>分组</th>
            <th>{{ current.title }}</th>
            <th v-if="current.kind === 'donut'">占比</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="(key, i) in current.labels">
            <td>{{ key }} {{ current.flags.includes(key) ? ' · 待复核' : '' }}</td>
            <td>{{ num(current.values[i]) }}{{ current.unit }}</td>
            <td v-if="current.kind === 'donut'">
              {{ ((100 * current.values[i]) / current.values.reduce((a, b) => a + b, 0)).toFixed(2) }}%
            </td>
          </tr>
        </tbody>
      </table>
    </div>
    <div v-if="current.flags.length" class="warn">● 待复核日期　{{ current.flags.join('、') }}</div>
  </div>
</template>
