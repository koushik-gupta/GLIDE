/**
 * Chip — Small pill for pose state, keyboard shortcuts, status.
 *
 * Supports three modes:
 *  - 'pose': Pose state chip (lit with glow when active)
 *  - 'key': Keyboard shortcut display
 *  - 'status': Status pill (e.g., "Armed", "Calibrated")
 */
export default function Chip({
  children,
  active = false,
  variant = 'pose', // 'pose' | 'key' | 'status'
  color,
  className = '',
}) {
  if (variant === 'key') {
    return (
      <kbd
        className={`inline-flex items-center rounded-md px-2 py-0.5 font-mono text-[11px] font-medium ${className}`}
        style={{
          background: 'rgba(255,255,255,0.1)',
          boxShadow: 'inset 0 0 0 1px rgba(255,255,255,0.2), 0 1px 2px rgba(0,0,0,0.3)',
          color: 'rgba(255,255,255,0.8)',
        }}
      >
        {children}
      </kbd>
    )
  }

  if (variant === 'status') {
    return (
      <span
        className={`inline-flex items-center gap-1.5 rounded-full px-3 py-1 text-xs font-semibold ${className}`}
        style={{
          background: color ? `${color}22` : 'rgba(52,211,153,0.13)',
          color: color || 'var(--color-mint)',
          boxShadow: `inset 0 0 0 1px ${color ? `${color}40` : 'rgba(52,211,153,0.25)'}`,
        }}
      >
        <span
          className="h-1.5 w-1.5 rounded-full"
          style={{ background: color || 'var(--color-mint)' }}
        />
        {children}
      </span>
    )
  }

  // pose chip
  return (
    <span
      className={`inline-flex items-center rounded-full px-3 py-1.5 text-xs font-medium transition-all duration-250 ${className}`}
      style={{
        background: active ? 'rgba(255,255,255,0.18)' : 'rgba(255,255,255,0.07)',
        color: active ? '#fff' : 'rgba(255,255,255,0.5)',
        boxShadow: active
          ? `inset 0 0 0 1px rgba(255,255,255,0.3), 0 0 12px ${color || 'rgba(139,92,246,0.3)'}`
          : 'inset 0 0 0 1px rgba(255,255,255,0.1)',
      }}
    >
      {children}
    </span>
  )
}
