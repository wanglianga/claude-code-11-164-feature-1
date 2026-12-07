// 请假表单的坐标构造：与后端整数分钟坐标（锚点 2026-12-07 周一 00:00）一致。
import { fmtHM } from './format'

export const DAY_MIN = 1440

export function hmToMin(hm: string): number {
  const [h, m] = hm.split(':').map(Number)
  return (h || 0) * 60 + (m || 0)
}

/**
 * 以某个锚点区间起点（坐标）所在自然日为基准，把表单的 HH:MM 拼成绝对坐标。
 * crossNextDay=true 时结束时刻加 1440（跨午夜）。
 */
export function buildRange(anchorStartMin: number, startHM: string, endHM: string, crossNextDay: boolean) {
  const startDay = Math.floor(anchorStartMin / DAY_MIN)
  const start = startDay * DAY_MIN + hmToMin(startHM)
  const end = startDay * DAY_MIN + hmToMin(endHM) + (crossNextDay ? DAY_MIN : 0)
  return { start_min: start, end_min: end }
}

/** 某班次/段的默认表单值（起止墙钟 + 是否跨到下一自然日）。 */
export function defaultTimeForm(startMin: number, endMin: number) {
  return {
    startHM: fmtHM(startMin),
    endHM: fmtHM(endMin),
    cross: Math.floor(endMin / DAY_MIN) > Math.floor(startMin / DAY_MIN),
  }
}
