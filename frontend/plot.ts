import { init, use, graphic } from 'echarts/core'
import { LineChart, BarChart, PieChart, FunnelChart, HeatmapChart } from 'echarts/charts'
import {
  GridComponent,
  TooltipComponent,
  LegendComponent,
  VisualMapComponent,
  CalendarComponent,
} from 'echarts/components'
import { CanvasRenderer } from 'echarts/renderers'
import type { Chart } from './data'

use([
  LineChart,
  BarChart,
  PieChart,
  FunnelChart,
  HeatmapChart,
  GridComponent,
  TooltipComponent,
  CalendarComponent,
  VisualMapComponent,
  LegendComponent,
  CanvasRenderer,
])
export { init }
export type View = Chart['kind'] | 'calendar' | 'table'
const blue = '#3859db'
const gold = '#ec852c'
const colors = [blue, '#18a795', '#ef9d42', '#8966d8', '#e2617f', '#52a8e1', '#96c35c', '#476980']
const axis = { color: '#697990', fontSize: 11 }
export function option(c: Chart, view: View, narrow: boolean) {
  const data = c.labels.map((name, i) => ({ name, value: c.values[i] }))
  const base = {
    animation: false,
    color: colors,
    backgroundColor: '#fff',
    textStyle: { fontFamily: 'Microsoft YaHei, sans-serif', color: '#273553' },
    tooltip: {
      renderMode: 'richText',
      confine: true,
      backgroundColor: '#182844',
      borderWidth: 0,
      textStyle: { color: '#fff', fontSize: 12 },
    },
    animationDurationUpdate: 0,
  }
  if (view === 'calendar') {
    return {
      ...base,
      visualMap: {
        min: Math.min(...c.values),
        max: Math.max(...c.values),
        orient: 'horizontal',
        left: 'center',
        bottom: 0,
        inRange: { color: ['#eaf2ff', '#91b8ff', blue] },
        text: ['高', '低'],
      },
      calendar: {
        top: 25,
        bottom: 48,
        left: 42,
        right: 16,
        range: [c.labels[0], c.labels.at(-1)],
        dayLabel: { nameMap: 'ZH', firstDay: 1 },
        monthLabel: { nameMap: 'ZH' },
        yearLabel: { show: false },
        splitLine: { lineStyle: { color: 'white', width: 2 } },
        itemStyle: { borderWidth: 3, borderColor: '#fff' },
      },
      series: [
        {
          name: c.title,
          type: 'heatmap',
          coordinateSystem: 'calendar',
          data: data.map((d) => [d.name, d.value]),
        },
      ],
    }
  }
  if (view === 'donut')
    return {
      ...base,
      legend: { type: 'scroll', bottom: 0, icon: 'circle', itemWidth: 9, itemHeight: 9 },
      series: [
        {
          type: 'pie',
          radius: ['41%', '68%'],
          center: ['50%', '44%'],
          data,
          label: { show: !narrow, formatter: '{b}  {d}%', overflow: 'truncate', width: 145 },
          itemStyle: { borderWidth: 2, borderColor: 'white', borderRadius: 5 },
        },
      ],
    }
  if (view === 'funnel')
    return {
      ...base,
      series: [
        {
          type: 'funnel',
          sort: 'none',
          minSize: '0%',
          left: '4%',
          right: narrow ? '48%' : '36%',
          top: 12,
          bottom: 10,
          gap: 4,
          data,
          label: { position: 'rightTop', formatter: '{b}\n{c} 人', lineHeight: 19 },
          labelLine: { length: 12 },
        },
      ],
    }
  const line = view === 'line'
  const fade = new graphic.LinearGradient(0, 0, 0, 1, [
    { offset: 0, color: '#547fff4d' },
    { offset: 1, color: '#547fff03' },
  ])
  return {
    ...base,
    tooltip: {
      ...base.tooltip,
      trigger: 'axis',
      axisPointer: { type: line ? 'line' : 'shadow' },
      valueFormatter: (value: number) => value.toLocaleString('zh-CN', { maximumFractionDigits: 6 }) + c.unit,
    },
    grid: { left: 8, right: 24, top: 20, bottom: 6, containLabel: true },
    xAxis: {
      type: 'category',
      boundaryGap: !line,
      data: c.labels,
      axisLine: { show: false },
      axisTick: { show: false },
      axisLabel: {
        ...axis,
        margin: 13,
        hideOverlap: true,
        width: narrow ? 65 : 108,
        overflow: 'truncate',
        formatter: (v: string) => (/^\d{4}-\d\d-\d\d$/.test(v) ? v.slice(5).replace('-', '/') : v),
      },
    },
    yAxis: {
      type: 'value',
      splitNumber: 4,
      axisLabel: {
        ...axis,
        formatter: (v: number) => (Math.abs(v) >= 10000 ? +(v / 10000).toFixed(2) + '万' : v) + c.unit,
      },
      splitLine: { lineStyle: { color: '#e6ebf3', type: 'dashed' } },
    },
    series: [
      {
        type: view,
        name: c.title,
        barMaxWidth: 64,
        label: {
          show: !line && data.length <= (narrow ? 3 : 6) && c.values.every((v) => v >= 0),
          position: 'top',
          formatter: ({ value }: { value: number }) =>
            value.toLocaleString('zh-CN', { maximumFractionDigits: 2 }) + c.unit,
        },
        showAllSymbol: true,
        symbol: 'circle',
        symbolSize: data.length < 15 ? 7 : 0,
        lineStyle: { width: 2.5 },
        areaStyle: line ? { color: fade } : undefined,
        itemStyle: { borderRadius: [5, 5, 0, 0] },
        data: data.map((d) =>
          c.flags.includes(d.name)
            ? { ...d, symbolSize: 9, itemStyle: { color: gold, borderWidth: 1, borderColor: 'white' } }
            : d,
        ),
      },
    ],
  }
}

export function png(c: Chart, view: View = c.kind) {
  const plot = init(document.createElement('div'), undefined, {
    width: 900,
    height: 355,
    devicePixelRatio: 2,
  })
  try {
    plot.setOption(option(c, view, false))
    return plot.getDataURL({ type: 'png', pixelRatio: 2 })
  } finally {
    plot.dispose()
  }
}
