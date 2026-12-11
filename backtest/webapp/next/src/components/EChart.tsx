import { useEffect, useRef, useState } from 'react'
import * as echarts from 'echarts/core'
import { BarChart, LineChart, ScatterChart } from 'echarts/charts'
import {
  GridComponent, LegendComponent, MarkAreaComponent, MarkLineComponent, MarkPointComponent, TooltipComponent,
} from 'echarts/components'
import { CanvasRenderer } from 'echarts/renderers'
import type { EChartsCoreOption } from 'echarts/core'

echarts.use([
  LineChart, BarChart, ScatterChart, GridComponent, TooltipComponent, LegendComponent, MarkLineComponent,
  MarkPointComponent, MarkAreaComponent, CanvasRenderer,
])

export type ChartOption = EChartsCoreOption

/** Ledgerlight chart colors (same values as the CSS tokens). */
export const C = {
  ink: '#0b1f3a',
  muted: '#4b5b73',
  rule: '#e6eaf0',
  soft: '#f3f5f9',
  accent: '#4f55f1',
  accentSoft: 'rgba(79,85,241,0.10)',
  gain: '#0f7a4f',
  loss: '#c0344b',
  lossSoft: 'rgba(192,52,75,0.10)',
  warn: '#8a5300',
  spy: '#9c6515',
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

export function baseOption(phone = false) {
  return {
    animationDuration: 300,
    textStyle: { fontFamily: "'Instrument Sans', system-ui, sans-serif", color: C.muted, fontSize: phone ? 11 : 12 },
    grid: { left: 8, right: phone ? 10 : 18, top: 36, bottom: 8, containLabel: true },
    tooltip: {
      trigger: 'axis',
      backgroundColor: '#ffffff',
      borderColor: C.rule,
      textStyle: { color: C.ink, fontSize: 12 },
      extraCssText: 'box-shadow: 0 6px 20px rgba(11,31,58,.12); border-radius: 8px;',
      confine: true,
    },
    legend: {
      top: 0,
      left: 0,
      icon: 'roundRect',
      itemWidth: 14,
      itemHeight: 4,
      textStyle: { color: C.muted, fontSize: phone ? 11 : 12 },
    },
  }
}

export function axis(phone = false) {
  return {
    ...(phone ? { splitNumber: 3 } : {}),
    axisLine: { lineStyle: { color: C.rule } },
    axisTick: { show: false },
    axisLabel: { color: C.muted, hideOverlap: true },
    splitLine: { lineStyle: { color: C.rule } },
  }
}

export function EChart({
  option,
  height,
  label,
  onClick,
}: {
  option: ChartOption
  height: number
  /** accessible description of the chart (role="img") */
  label: string
  onClick?: (params: { dataIndex: number; seriesIndex: number; value: unknown; data: unknown }) => void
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
    chart.current?.setOption(option, { notMerge: true, lazyUpdate: true })
  }, [option])

  return <div ref={el} role="img" aria-label={label} style={{ height, width: '100%' }} />
}
