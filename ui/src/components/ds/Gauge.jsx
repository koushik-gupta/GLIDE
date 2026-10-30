/**
 * Gauge — Radial conic-gradient accuracy meter.
 *
 * Shows a number in the centre (median px), with a sweeping arc.
 * Also supports per-row accuracy bars below (Top/Middle/Bottom).
 * §9 row 12: gauge sweep 1.2s, bars scaleX from 0 on mount.
 */
import { useState, useEffect } from 'react'

export default function Gauge({
  value = null,       // median px (null = no data)
  maxScale = 400,     // 400px = "poor"
  label = 'LAST ACCURACY CHECK',
  perRow = null,      // { top: number, mid: number, bottom: number }
  className = '',
}) {
  const hasData = value !== null && value !== undefined
  // Map accuracy to 0→270deg (lower px = better = more arc)
  const sweepDeg = hasData ? Math.min(1, 1 - value / maxScale) * 270 : 0

  // §9 row 12: bars animate from scaleX(0) to scaleX(1)
  const [mounted, setMounted] = useState(false)
  useEffect(() => { const id = requestAnimationFrame(() => setMounted(true)); return () => cancelAnimationFrame(id) }, [])

  return (
    <div className={`flex flex-col gap-4 ${className}`}>
      {/* Radial gauge */}
      <div
        className="glass-tint rounded-[var(--radius-lg)] p-5 flex flex-col items-center gap-3"
        style={{
          background: 'linear-gradient(145deg, rgba(255,79,163,0.12), rgba(139,92,246,0.08))',
        }}
      >
        <span className="caption text-white/50 text-center">{label}</span>

        {/* Conic arc */}
        <div className="relative" style={{ width: 140, height: 140 }}>
          <div
            className="absolute inset-0 rounded-full"
            style={{
              background: hasData
                ? `conic-gradient(from 225deg, var(--color-cyan), var(--color-violet) ${sweepDeg * 0.55}deg, var(--color-pink) ${sweepDeg}deg, rgba(255,255,255,0.12) ${sweepDeg}deg 270deg, transparent 270deg)`
                : 'conic-gradient(from 225deg, rgba(255,255,255,0.08) 0deg 270deg, transparent 270deg)',
              mask: 'radial-gradient(farthest-side, transparent 78%, #000 79%)',
              WebkitMask: 'radial-gradient(farthest-side, transparent 78%, #000 79%)',
              transition: '--p 1.2s var(--ease-out)',
            }}
          />

          {/* Centre number */}
          <div className="absolute inset-0 flex flex-col items-center justify-center">
            <span className="mono text-3xl font-bold text-white">
              {hasData ? Math.round(value) : '—'}
            </span>
            <span className="text-[10px] text-white/50 font-medium">
              {hasData ? 'px median' : 'Not measured'}
            </span>
          </div>
        </div>

        {/* Per-row bars — §9 row 12: scaleX from 0, staggered */}
        {perRow && (
          <div className="w-full flex flex-col gap-2 mt-1">
            {[
              { label: 'Top', val: perRow.top },
              { label: 'Middle', val: perRow.mid },
              { label: 'Bottom', val: perRow.bottom },
            ].map((row, i) => (
              <div key={row.label} className="flex items-center gap-3">
                <span className="text-xs text-white/60 w-14">{row.label}</span>
                <div className="flex-1 h-2 rounded-full bg-white/10 overflow-hidden">
                  <div
                    className="h-full rounded-full origin-left"
                    style={{
                      width: `${Math.max(5, Math.min(100, (1 - row.val / maxScale) * 100))}%`,
                      background: 'linear-gradient(90deg, var(--color-cyan), var(--color-violet))',
                      transform: mounted ? 'scaleX(1)' : 'scaleX(0)',
                      transition: `transform 0.8s var(--ease-out) ${i * 120}ms`,
                    }}
                  />
                </div>
                <span className="mono text-[10px] text-white/40 w-12 text-right">
                  {hasData ? `${row.val}px` : '—'}
                </span>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  )
}
