import { useEffect, useMemo, useRef, useState } from 'react'
import * as echarts from 'echarts/core'
import { BarChart, HeatmapChart, LineChart, ScatterChart } from 'echarts/charts'
import {
  DataZoomComponent,
  GridComponent,
  LegendComponent,
  MarkAreaComponent,
  MarkLineComponent,
  MarkPointComponent,
  TooltipComponent,
  VisualMapComponent,
} from 'echarts/components'
import { CanvasRenderer } from 'echarts/renderers'
import type { EChartsCoreOption } from 'echarts/core'
import { useStore } from '../store'

echarts.use([
  LineChart, BarChart, ScatterChart, HeatmapChart, GridComponent, TooltipComponent, LegendComponent,
  DataZoomComponent, MarkLineComponent, MarkPointComponent, MarkAreaComponent, VisualMapComponent, CanvasRenderer,
])

export type ChartOption = EChartsCoreOption

export interface Palette {
  text: string
  muted: string
  faint: string
  grid: string
  border: string
  panel: string
  accent: string
  accentSoft: string
  bench: string
  pos: string
  neg: string
  warn: string
  series: string[]
}

function read(): Palette {
  const s = getComputedStyle(document.documentElement)
  const v = (n: string) => s.getPropertyValue(n).trim()
  const dark = document.documentElement.dataset.theme !== 'light'
  return {
    text: v('--text'),
    muted: v('--muted'),
    faint: v('--faint'),
    grid: dark ? 'rgba(255,255,255,0.06)' : 'rgba(20,26,36,0.07)',
    border: v('--border'),
    panel: v('--panel'),
    accent: v('--accent'),
    accentSoft: v('--accent-soft'),
    bench: v('--bench'),
    pos: v('--pos'),
    neg: v('--neg'),
    warn: v('--warn'),
    series: dark
      ? ['#6b8afd', '#e3a43b', '#4cc3c9', '#c97ff0', '#f07fa8', '#9aa3b5']
      : ['#3559e0', '#b7780f', '#11878d', '#8a3fc0', '#c2366e', '#5a6376'],
  }
}

/** Colors for charts, re-read when the theme changes. */
export function usePalette(): Palette {
  const theme = useStore((s) => s.theme)
  // eslint-disable-next-line react-hooks/exhaustive-deps
  return useMemo(read, [theme])
}

export function useIsPhone(): boolean {
  const q = '(max-width: 639px)'
  const [m, setM] = useState(() => window.matchMedia(q).matches)
  useEffect(() => {
    const mq = window.matchMedia(q)
    const fn = () => setM(mq.matches)
    mq.addEventListener('change', fn)
    return () => mq.removeEventListener('change', fn)
  }, [])
  return m
}

/** Axis / tooltip defaults shared by every chart. */
export function baseOption(p: Palette, phone = false) {
  return {
    animationDuration: 300,
    textStyle: { fontFamily: getComputedStyle(document.body).fontFamily, color: p.muted, fontSize: phone ? 10 : 11 },
    grid: { left: 8, right: phone ? 8 : 16, top: 32, bottom: 8, containLabel: true },
    tooltip: {
      trigger: 'axis',
      backgroundColor: p.panel,
      borderColor: p.border,
      textStyle: { color: p.text, fontSize: 12 },
      extraCssText: 'box-shadow: 0 6px 20px rgba(0,0,0,.25); border-radius: 8px;',
      confine: true,
    },
    legend: {
      top: 0,
      right: 0,
      icon: 'roundRect',
      itemWidth: 12,
      itemHeight: 3,
      textStyle: { color: p.muted, fontSize: phone ? 10 : 11 },
    },
  }
}

export function axisStyle(p: Palette, phone = false) {
  return {
    ...(phone ? { splitNumber: 3 } : {}),
    axisLine: { lineStyle: { color: p.border } },
    axisTick: { show: false },
    axisLabel: { color: p.faint, hideOverlap: true },
    splitLine: { lineStyle: { color: p.grid } },
  }
}

export function EChart({
  option,
  height,
  group,
  onClick,
  className,
}: {
  option: ChartOption
  height: number
  group?: string
  onClick?: (params: { dataIndex: number; seriesIndex: number; value: unknown }) => void
  className?: string
}) {
  const el = useRef<HTMLDivElement>(null)
  const chart = useRef<echarts.ECharts | null>(null)
  const clickRef = useRef(onClick)
  clickRef.current = onClick

  useEffect(() => {
    if (!el.current) return
    const c = echarts.init(el.current, undefined, { renderer: 'canvas' })
    chart.current = c
    c.on('click', (params) => clickRef.current?.(params as never))
    const ro = new ResizeObserver(() => c.resize())
    ro.observe(el.current)
    return () => {
      ro.disconnect()
      c.dispose()
      chart.current = null
    }
  }, [])

  useEffect(() => {
    const c = chart.current
    if (!c) return
    c.setOption(option, { notMerge: true, lazyUpdate: true })
  }, [option])

  useEffect(() => {
    const c = chart.current
    if (!c || !group) return
    c.group = group
    echarts.connect(group)
  }, [group])

  return <div ref={el} className={className} style={{ height, width: '100%' }} />
}
