import * as echarts from 'echarts/core'
import { CustomChart } from 'echarts/charts'
import type { Palette } from '../EChart'
import { MONTHS, shortDate } from '../../lib/format'

// the timelines draw their bars with a custom series; EChart.tsx registers the common charts, this adds one more
echarts.use([CustomChart])

/** One color per underlying: the app's series colors, then a second set, then a muted gray. */
export function symColor(p: Palette, i: number): string {
  const dark = document.documentElement.dataset.theme !== 'light'
  const more = dark
    ? ['#86c46e', '#e07a5f', '#5fb3e0', '#d9c45a', '#a98ae8', '#5fd0a8']
    : ['#4a8a2c', '#b4502f', '#1f74a8', '#8f7a12', '#6a4cc2', '#16805f']
  const all = [...p.series.slice(0, 5), ...more]
  return i < all.length ? all[i] : p.bench
}

/** A date axis (time) with the app's axis style. */
export function timeAxis(p: Palette, min?: string | null, max?: string | null) {
  return {
    type: 'time' as const,
    min: min ?? undefined,
    max: max ?? undefined,
    axisLine: { lineStyle: { color: p.border } },
    axisTick: { show: false },
    splitLine: { show: true, lineStyle: { color: p.grid } },
    axisLabel: {
      color: p.faint,
      hideOverlap: true,
      formatter: (v: number) => {
        const d = new Date(v)
        return d.getDate() <= 1 || d.getMonth() === 0 ? `${MONTHS[d.getMonth()]} '${String(d.getFullYear()).slice(2)}` : shortDate(ymd(v))
      },
    },
  }
}

/** YYYY-MM-DD of a local epoch ms. */
export function ymd(ms: number): string {
  const d = new Date(ms)
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`
}

export const DAY = 86400000

/** Local-midnight epoch ms of a YYYY-MM-DD date (what ECharts' time axis uses for the string). */
export function ts(d: string): number {
  const [y, m, dd] = d.split('-').map(Number)
  return new Date(y, m - 1, dd).getTime()
}

/** HTML-escape a string for a tooltip. */
export function esc(s: string | null | undefined): string {
  return (s ?? '').replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' })[c] as string)
}

/** Greedy interval packing: track index per item so that bars in one lane never overlap. */
export function pack<T>(items: T[], start: (t: T) => number, end: (t: T) => number): { track: Map<T, number>; tracks: number } {
  const sorted = [...items].sort((a, b) => start(a) - start(b) || end(a) - end(b))
  const ends: number[] = []
  const track = new Map<T, number>()
  for (const it of sorted) {
    let k = ends.findIndex((e) => e < start(it))
    if (k < 0) {
      k = ends.length
      ends.push(end(it))
    } else ends[k] = end(it)
    track.set(it, k)
  }
  return { track, tracks: Math.max(ends.length, 1) }
}

/** Minimal shapes of the custom-series renderItem arguments we use. */
export type RenderApi = {
  value: (i: number) => number
  coord: (v: [number, number]) => [number, number]
  size: (v: [number, number]) => [number, number]
  style?: (o?: Record<string, unknown>) => Record<string, unknown>
}
export type RenderParams = {
  dataIndex: number
  coordSys: { x: number; y: number; width: number; height: number }
}
