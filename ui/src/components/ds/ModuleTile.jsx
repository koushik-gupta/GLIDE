/**
 * ModuleTile — §7.4 + §8.1.
 * Fixed height 128px (min-h). §9 row 7: hover lift -6px (spring), add icon rotates 90°.
 * Shimmer on "soon" tiles. Glass tint on active tiles.
 */
import { useState } from 'react'
import Toggle from './Toggle'

export default function ModuleTile({
  icon: Icon,
  title,
  summary,
  enabled = true,
  onToggle,
  variant = 'active', // 'active' | 'soon' | 'add'
  accent = 'eyes',    // 'eyes' | 'hand'
  onClick,
  className = '',
}) {
  const [hovered, setHovered] = useState(false)

  const accentGrad = {
    eyes: 'linear-gradient(135deg,rgba(34,211,238,.18),rgba(139,92,246,.14))',
    hand: 'linear-gradient(135deg,rgba(255,179,71,.18),rgba(255,79,163,.14))',
  }[accent] || 'linear-gradient(135deg,rgba(34,211,238,.18),rgba(139,92,246,.14))'

  const iconGrad = {
    eyes: 'linear-gradient(135deg,var(--color-cyan),var(--color-violet))',
    hand: 'linear-gradient(135deg,var(--color-amber),var(--color-pink))',
  }[accent] || 'linear-gradient(135deg,var(--color-cyan),var(--color-violet))'

  if (variant === 'add') {
    return (
      <button
        type="button"
        onClick={onClick}
        onMouseEnter={() => setHovered(true)}
        onMouseLeave={() => setHovered(false)}
        className={`w-full rounded-[var(--radius-md)] p-4 flex flex-col items-center justify-center gap-2 outline-none focus-visible:ring-2 focus-visible:ring-white ${className}`}
        style={{
          minHeight: 128,
          border: '2px dashed rgba(255,255,255,.16)',
          background: hovered ? 'rgba(255,255,255,.06)' : 'rgba(255,255,255,.025)',
          transform: hovered ? 'translateY(-6px)' : 'translateY(0)',
          transition: 'transform 0.3s cubic-bezier(.3,1.6,.5,1), background 0.2s ease, box-shadow 0.3s ease',
          boxShadow: hovered ? '0 12px 28px rgba(0,0,0,.3)' : 'none',
        }}
      >
        <div
          className="flex h-10 w-10 items-center justify-center rounded-full"
          style={{
            background: hovered ? 'rgba(255,255,255,.15)' : 'rgba(255,255,255,.08)',
            transition: 'transform 0.35s cubic-bezier(.3,1.6,.5,1), background 0.2s',
            transform: hovered ? 'rotate(90deg)' : 'rotate(0deg)',
            color: 'rgba(255,255,255,.5)',
          }}
        >
          {Icon && <Icon size={20} />}
        </div>
        <span className="text-xs font-semibold" style={{ color: 'rgba(255,255,255,.55)' }}>{title}</span>
        <span className="text-[10px] text-center" style={{ color: 'rgba(255,255,255,.3)' }}>{summary}</span>
      </button>
    )
  }

  if (variant === 'soon') {
    return (
      <div
        className={`dashed-tile shimmer-tile rounded-[var(--radius-md)] p-4 flex flex-col gap-3 ${className}`}
        style={{ minHeight: 128, opacity: 0.6 }}
      >
        <div
          className="flex h-10 w-10 items-center justify-center rounded-full"
          style={{ background: 'rgba(255,255,255,.08)', color: 'rgba(255,255,255,.35)' }}
        >
          {Icon && <Icon size={18} />}
        </div>
        <div>
          <span className="text-sm font-semibold" style={{ color: 'rgba(255,255,255,.55)' }}>{title}</span>
          <p className="text-[11px] mt-0.5" style={{ color: 'rgba(255,255,255,.3)' }}>{summary}</p>
        </div>
      </div>
    )
  }

  // Active variant
  return (
    <button
      type="button"
      onClick={onClick}
      onMouseEnter={() => setHovered(true)}
      onMouseLeave={() => setHovered(false)}
      className={`w-full text-left rounded-[var(--radius-md)] p-4 flex flex-col gap-3 outline-none focus-visible:ring-2 focus-visible:ring-white ${className}`}
      style={{
        minHeight: 128,
        background: hovered
          ? accentGrad.replace(/rgba\((\d+),(\d+),(\d+),[\d.]+\)/g, (m, r, g, b) => `rgba(${r},${g},${b},.28)`)
          : accentGrad,
        backdropFilter: 'blur(20px)',
        WebkitBackdropFilter: 'blur(20px)',
        boxShadow: hovered
          ? 'inset 0 1px 0 rgba(255,255,255,.3), inset 0 0 0 1px rgba(255,255,255,.12), 0 16px 40px rgba(0,0,0,.35)'
          : 'inset 0 1px 0 rgba(255,255,255,.2), inset 0 0 0 1px rgba(255,255,255,.08)',
        transform: hovered ? 'translateY(-6px)' : 'translateY(0)',
        transition: 'transform 0.3s cubic-bezier(.3,1.6,.5,1), box-shadow 0.25s ease, background 0.2s ease',
      }}
    >
      <div className="flex items-center justify-between w-full">
        <div
          className="flex h-10 w-10 items-center justify-center rounded-full"
          style={{ background: iconGrad }}
        >
          {Icon && <Icon size={18} className="text-white" />}
        </div>
        {onToggle && (
          <div onClick={e => e.stopPropagation()}>
            <Toggle checked={enabled} onChange={onToggle} variant={accent} label={`Toggle ${title}`} />
          </div>
        )}
      </div>
      <div>
        <span className="text-sm font-semibold text-white block">{title}</span>
        <p className="text-[11px] mt-0.5" style={{ color: 'rgba(255,255,255,.45)' }}>{summary}</p>
      </div>
    </button>
  )
}
