/** 纯离线经纬度坐标选点器（零外网瓦片依赖，支持中国区域与全球等距投影视图）。 */

import { useState } from 'react'

import { Badge, Button } from '../../components/ui'

interface OfflineStationPin {
  id: string
  zh: string
  en: string
  lat: number
  lon: number
  elev: number
}

const OFFLINE_STATION_PINS: readonly OfflineStationPin[] = [
  { id: 'beijing', zh: '北京', en: 'Beijing', lat: 39.9, lon: 116.4, elev: 55 },
  { id: 'shanghai', zh: '上海', en: 'Shanghai', lat: 31.23, lon: 121.47, elev: 7 },
  { id: 'guangzhou', zh: '广州', en: 'Guangzhou', lat: 23.13, lon: 113.26, elev: 42 },
  { id: 'chengdu', zh: '成都', en: 'Chengdu', lat: 30.67, lon: 104.07, elev: 506 },
  { id: 'deyang', zh: '德阳', en: 'Deyang', lat: 31.13, lon: 104.4, elev: 491 },
  { id: 'xian', zh: '西安', en: 'Xian', lat: 34.34, lon: 108.94, elev: 398 },
  { id: 'wuhan', zh: '武汉', en: 'Wuhan', lat: 30.59, lon: 114.31, elev: 23 },
  { id: 'ordos', zh: '鄂尔多斯', en: 'Ordos', lat: 39.61, lon: 109.78, elev: 1380 },
  { id: 'hami', zh: '哈密', en: 'Hami', lat: 42.83, lon: 93.51, elev: 738 },
  { id: 'urumqi', zh: '乌鲁木齐', en: 'Urumqi', lat: 43.82, lon: 87.62, elev: 935 },
  { id: 'harbin', zh: '哈尔滨', en: 'Harbin', lat: 45.8, lon: 126.53, elev: 143 },
  { id: 'kunming', zh: '昆明', en: 'Kunming', lat: 25.04, lon: 102.71, elev: 1892 },
  { id: 'lhasa', zh: '拉萨', en: 'Lhasa', lat: 29.65, lon: 91.17, elev: 3650 },
  { id: 'berlin', zh: '柏林', en: 'Berlin', lat: 52.52, lon: 13.4, elev: 34 },
  { id: 'tokyo', zh: '东京', en: 'Tokyo', lat: 35.68, lon: 139.65, elev: 40 },
]

export interface OfflineCoordPickerProps {
  latitude: number
  longitude: number
  locale: 'zh' | 'en'
  onPick: (coords: { latitude_deg: number; longitude_deg: number; site_elevation_m?: number }) => void
}

const SVG_W = 560
const SVG_H = 260

export function OfflineCoordPicker({
  latitude,
  longitude,
  locale,
  onPick,
}: OfflineCoordPickerProps) {
  const zh = locale === 'zh'
  const [region, setRegion] = useState<'china' | 'world'>('china')

  const bounds =
    region === 'china'
      ? { minLon: 72, maxLon: 136, minLat: 16, maxLat: 54 }
      : { minLon: -180, maxLon: 180, minLat: -60, maxLat: 70 }

  const toX = (lon: number) => ((lon - bounds.minLon) / (bounds.maxLon - bounds.minLon)) * SVG_W
  const toY = (lat: number) => ((bounds.maxLat - lat) / (bounds.maxLat - bounds.minLat)) * SVG_H

  const handleSvgClick = (event: React.MouseEvent<SVGSVGElement>) => {
    const rect = event.currentTarget.getBoundingClientRect()
    if (rect.width <= 0 || rect.height <= 0) return
    const nx = Math.max(0, Math.min(1, (event.clientX - rect.left) / rect.width))
    const ny = Math.max(0, Math.min(1, (event.clientY - rect.top) / rect.height))
    const nextLon = Number((bounds.minLon + nx * (bounds.maxLon - bounds.minLon)).toFixed(2))
    const nextLat = Number((bounds.maxLat - ny * (bounds.maxLat - bounds.minLat)).toFixed(2))
    onPick({ latitude_deg: nextLat, longitude_deg: nextLon })
  }

  const visiblePins = OFFLINE_STATION_PINS.filter(
    (p) =>
      p.lon >= bounds.minLon &&
      p.lon <= bounds.maxLon &&
      p.lat >= bounds.minLat &&
      p.lat <= bounds.maxLat,
  )

  const pinInBounds =
    Number.isFinite(latitude) &&
    Number.isFinite(longitude) &&
    longitude >= bounds.minLon &&
    longitude <= bounds.maxLon &&
    latitude >= bounds.minLat &&
    latitude <= bounds.maxLat

  const lonGrid = region === 'china' ? [80, 90, 100, 110, 120, 130] : [-120, -60, 0, 60, 120]
  const latGrid = region === 'china' ? [20, 30, 40, 50] : [-40, -20, 0, 20, 40, 60]

  return (
    <div
      className="ies-subblock"
      data-testid="dg-offline-coord-picker"
      style={{ gridColumn: '1 / -1' }}
    >
      <div className="ies-flex ies-flex--between ies-flex--wrap" style={{ marginBottom: '8px', gap: '8px' }}>
        <div className="ies-flex ies-flex--wrap" style={{ alignItems: 'center', gap: '6px' }}>
          <strong>{zh ? '离线地图坐标选点（无外网依赖）' : 'Offline Coordinate Picker (Zero Tile Dependency)'}</strong>
          <Badge
            size="sm"
            variant="info"
            label={`${Number.isFinite(latitude) ? latitude.toFixed(2) : '—'}°N, ${Number.isFinite(longitude) ? longitude.toFixed(2) : '—'}°E`}
          />
        </div>
        <div className="ies-flex" style={{ gap: '4px' }}>
          <Button
            type="button"
            size="sm"
            variant={region === 'china' ? 'primary' : 'secondary'}
            onClick={() => setRegion('china')}
          >
            {zh ? '中国区域' : 'China'}
          </Button>
          <Button
            type="button"
            size="sm"
            variant={region === 'world' ? 'primary' : 'secondary'}
            onClick={() => setRegion('world')}
          >
            {zh ? '全球视图' : 'World'}
          </Button>
        </div>
      </div>

      <svg
        viewBox={`0 0 ${SVG_W} ${SVG_H}`}
        role="img"
        aria-label={zh ? '离线经纬度选点图' : 'Offline latitude/longitude coordinate map'}
        onClick={handleSvgClick}
        style={{
          width: '100%',
          maxHeight: '220px',
          display: 'block',
          cursor: 'crosshair',
          borderRadius: '6px',
          border: '1px solid var(--ies-border, #cbd5e1)',
          background: 'linear-gradient(180deg, #0f172a 0%, #1e293b 100%)',
        }}
      >
        {lonGrid.map((lon) => {
          const x = toX(lon)
          return (
            <g key={`lon-${lon}`}>
              <line x1={x} y1={0} x2={x} y2={SVG_H} stroke="#334155" strokeDasharray="3 3" strokeWidth={1} />
              <text x={x + 3} y={SVG_H - 6} fill="#94a3b8" fontSize={10} fontFamily="monospace">
                {lon}°
              </text>
            </g>
          )
        })}
        {latGrid.map((lat) => {
          const y = toY(lat)
          return (
            <g key={`lat-${lat}`}>
              <line x1={0} y1={y} x2={SVG_W} y2={y} stroke="#334155" strokeDasharray="3 3" strokeWidth={1} />
              <text x={4} y={y - 3} fill="#94a3b8" fontSize={10} fontFamily="monospace">
                {lat}°
              </text>
            </g>
          )
        })}

        {visiblePins.map((pin) => {
          const cx = toX(pin.lon)
          const cy = toY(pin.lat)
          return (
            <g
              key={pin.id}
              style={{ cursor: 'pointer' }}
              onClick={(e) => {
                e.stopPropagation()
                onPick({
                  latitude_deg: pin.lat,
                  longitude_deg: pin.lon,
                  site_elevation_m: pin.elev,
                })
              }}
            >
              <circle cx={cx} cy={cy} r={4} fill="#38bdf8" stroke="#0f172a" strokeWidth={1.2} />
              <text x={cx + 6} y={cy + 3} fill="#cbd5e1" fontSize={10}>
                {zh ? pin.zh : pin.en}
              </text>
            </g>
          )
        })}

        {pinInBounds ? (
          <g>
            <line x1={toX(longitude)} y1={0} x2={toX(longitude)} y2={SVG_H} stroke="#f59e0b" strokeWidth={1} strokeOpacity={0.6} />
            <line x1={0} y1={toY(latitude)} x2={SVG_W} y2={toY(latitude)} stroke="#f59e0b" strokeWidth={1} strokeOpacity={0.6} />
            <circle cx={toX(longitude)} cy={toY(latitude)} r={6} fill="#f59e0b" stroke="#ffffff" strokeWidth={2} />
          </g>
        ) : null}
      </svg>

      <div className="ies-text-note" style={{ marginTop: '6px' }}>
        {zh
          ? '点击地图任意位置或点击蓝点代表站即可写入经纬度（点击代表站同步填入海拔），也可直接在下方手动精确输入。'
          : 'Click anywhere on the map or a blue representative station pin to set coordinates (station pins also populate elevation), or type exact values below.'}
      </div>
    </div>
  )
}
