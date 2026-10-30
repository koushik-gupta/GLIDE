/**
 * ExpandableTile — Gesture row with icon, title, toggle, chevron, and expandable body.
 *
 * §7.4: Pink→violet gradient glass row.
 * §9 row 5: grid-template-rows 0.45s ease-out expand, chevron flip spring.
 * Hover: subtle scale + glow on the row.
 */
import { useState } from 'react'
import { ChevronDown } from 'lucide-react'
import Toggle from './Toggle'

export default function ExpandableTile({
  icon: Icon,
  iconColor,
  title,
  subtitle,
  enabled = true,
  onToggle,
  variant = 'hand',
  children,
  defaultOpen = false,
  className = '',
}) {
  const [open, setOpen] = useState(defaultOpen)
  const [hovered, setHovered] = useState(false)

  return (
    <div
      className={`rounded-[var(--radius-md)] overflow-hidden ${className}`}
      onMouseEnter={() => setHovered(true)}
      onMouseLeave={() => setHovered(false)}
      style={{
        background: enabled
          ? hovered
            ? 'linear-gradient(110deg, rgba(255,79,163,.28) 0%, rgba(139,92,246,.18) 45%, rgba(255,255,255,.1) 100%)'
            : 'linear-gradient(110deg, rgba(255,79,163,.2) 0%, rgba(139,92,246,.12) 45%, rgba(255,255,255,.06) 100%)'
          : 'rgba(255,255,255,.04)',
        boxShadow: enabled
          ? hovered
            ? 'inset 0 1px 0 rgba(255,255,255,.3), inset 0 0 0 1px rgba(255,255,255,.14), 0 4px 16px rgba(255,79,163,.12)'
            : 'inset 0 1px 0 rgba(255,255,255,.2), inset 0 0 0 1px rgba(255,255,255,.09)'
          : 'inset 0 0 0 1px rgba(255,255,255,.06)',
        transition: 'background 0.2s ease, box-shadow 0.2s ease',
      }}
    >
      {/* Header row */}
      <div
        className="flex items-center gap-3 px-4 py-3 select-none"
        style={{ cursor: children ? 'pointer' : 'default' }}
        onClick={() => children && setOpen(!open)}
      >
        {/* Icon bubble */}
        <div
          className="flex h-9 w-9 shrink-0 items-center justify-center rounded-full"
          style={{ background: iconColor || 'linear-gradient(135deg,var(--color-amber),var(--color-pink))' }}
        >
          {Icon && <Icon size={16} className="text-white" />}
        </div>

        {/* Title + subtitle */}
        <div className="flex-1 min-w-0">
          <span className="text-sm font-semibold text-white block truncate">{title}</span>
          {subtitle && (
            <span className="text-[11px] block truncate" style={{ color: 'rgba(255,255,255,.45)' }}>{subtitle}</span>
          )}
        </div>

        {/* Toggle — click doesn't propagate to expand */}
        {onToggle && (
          <div onClick={e => e.stopPropagation()}>
            <Toggle checked={enabled} onChange={onToggle} variant={variant} label={`Toggle ${title}`} />
          </div>
        )}

        {/* Chevron — §9 row 5: flip spring 0.3s */}
        {children && (
          <ChevronDown
            size={16}
            style={{
              color: 'rgba(255,255,255,.4)',
              transition: 'transform 0.35s cubic-bezier(.3,1.6,.5,1)',
              transform: open ? 'rotate(180deg)' : 'rotate(0deg)',
              flexShrink: 0,
            }}
          />
        )}
      </div>

      {/* Expandable body — §9 row 5: grid-template-rows 0.45s */}
      {children && (
        <div className={`expandable-body ${open ? 'open' : ''}`}>
          <div>
            <div
              className="px-4 pb-4 pt-1"
              style={{ borderTop: '1px solid rgba(255,255,255,.06)' }}
            >
              {children}
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
