/**
 * Dial — SVG arc dial with +/- buttons and value display.
 *
 * 270° sweep arc. The filled portion uses a gradient. Real buttons and
 * keyboard arrows for accessibility (role="slider").
 */

const R = 48
const C = 2 * Math.PI * R  // ~301.59
const SWEEP = C * 0.75     // ~226.2 (270deg)

function clamp(v, min, max) { return Math.min(max, Math.max(min, v)) }
function round(v, step) { return Math.round(v / step) * step }

export default function Dial({
  value,
  min,
  max,
  step,
  label,
  text,
  grad = ['var(--color-cyan)', 'var(--color-violet)'],
  onChange,
  disabled = false,
  className = '',
}) {
  const f = (value - min) / (max - min)
  const arc = SWEEP * f
  const gradId = `dial-${label?.replace(/\s/g, '-') || 'default'}`

  const nudge = (d) => {
    if (disabled) return
    onChange(clamp(round(value + d * step, step), min, max))
  }

  return (
    <div
      role="slider"
      tabIndex={disabled ? -1 : 0}
      aria-label={label}
      aria-valuemin={min}
      aria-valuemax={max}
      aria-valuenow={value}
      aria-disabled={disabled}
      onKeyDown={(e) => {
        if (e.key === 'ArrowRight' || e.key === 'ArrowUp') nudge(1)
        if (e.key === 'ArrowLeft' || e.key === 'ArrowDown') nudge(-1)
      }}
      className={`flex flex-col items-center gap-1 ${disabled ? 'opacity-40' : ''} ${className}`}
    >
      {/* SVG Arc */}
      <div className="relative" style={{ width: 120, height: 120 }}>
        <svg viewBox="0 0 120 120" style={{ transform: 'rotate(135deg)' }}>
          {/* Background track */}
          <circle
            cx="60" cy="60" r={R}
            fill="none"
            stroke="rgba(255,255,255,0.13)"
            strokeWidth="10"
            strokeLinecap="round"
            strokeDasharray={`${SWEEP} ${C}`}
          />
          {/* Filled arc */}
          <circle
            cx="60" cy="60" r={R}
            fill="none"
            stroke={`url(#${gradId})`}
            strokeWidth="10"
            strokeLinecap="round"
            strokeDasharray={`${arc} ${C}`}
            style={{ transition: 'stroke-dasharray 0.35s var(--ease-out)' }}
          />
          <defs>
            <linearGradient id={gradId}>
              <stop offset="0" stopColor={grad[0]} />
              <stop offset="1" stopColor={grad[1]} />
            </linearGradient>
          </defs>
        </svg>

        {/* Centre value */}
        <div className="absolute inset-0 flex items-center justify-center">
          <span className="mono text-lg font-semibold text-white">
            {text ?? value}
          </span>
        </div>
      </div>

      {/* Label */}
      <span className="text-[11px] font-semibold text-white/70 text-center">
        {label}
      </span>

      {/* +/- Buttons */}
      <div className="flex gap-2 mt-1">
        <button
          type="button"
          aria-label={`Decrease ${label}`}
          onClick={() => nudge(-1)}
          disabled={disabled}
          className="flex h-7 w-7 items-center justify-center rounded-full text-white/60 hover:text-white hover:bg-white/10 transition-colors text-sm font-bold"
          style={{
            background: 'rgba(255,255,255,0.06)',
            boxShadow: 'inset 0 0 0 1px rgba(255,255,255,0.12)',
          }}
        >
          −
        </button>
        <button
          type="button"
          aria-label={`Increase ${label}`}
          onClick={() => nudge(1)}
          disabled={disabled}
          className="flex h-7 w-7 items-center justify-center rounded-full text-white/60 hover:text-white hover:bg-white/10 transition-colors text-sm font-bold"
          style={{
            background: 'rgba(255,255,255,0.06)',
            boxShadow: 'inset 0 0 0 1px rgba(255,255,255,0.12)',
          }}
        >
          +
        </button>
      </div>
    </div>
  )
}
