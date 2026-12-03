/** Supported standard step resolutions. */

export interface ResolutionOption {
  /** 分辨率标识,对齐 dataset_versions.resolution('15min'/'30min'/'1h')。 */
  value: string
  /** 时间轴粒度,对齐 Timeline 类型。 */
  timeline: 'quarter_hourly' | 'custom' | 'hourly'
  /** 每段分钟数。 */
  minutes: number
}

/** 支持的分辨率(设计输入 §8.1:15 分钟、30 分钟、1 小时)。 */
export const RESOLUTION_OPTIONS: readonly ResolutionOption[] = [
  { value: '15min', timeline: 'quarter_hourly', minutes: 15 },
  { value: '30min', timeline: 'custom', minutes: 30 },
  { value: '1h', timeline: 'hourly', minutes: 60 },
]

export function resolutionOption(value: string): ResolutionOption {
  return RESOLUTION_OPTIONS.find((resolution) => resolution.value === value) ?? RESOLUTION_OPTIONS[2]
}
