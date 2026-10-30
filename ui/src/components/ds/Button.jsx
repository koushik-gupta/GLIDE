/**
 * Button — Gradient pill button.
 * §9: hover brightness 110% + scale 1.03 (spring), active scale 0.97.
 * Supports 'brand', 'danger', and 'ghost' variants.
 */
import { useState } from 'react'

export default function Button({
  children,
  onClick,
  variant = 'brand', // 'brand' | 'danger' | 'ghost'
  size = 'md',       // 'sm' | 'md' | 'lg'
  disabled = false,
  className = '',
  ...props
}) {
  const [pressed, setPressed] = useState(false)
  const [hovered, setHovered] = useState(false)

  const sizes = {
    sm: { padding: '6px 16px', fontSize: '.75rem' },
    md: { padding: '10px 24px', fontSize: '.875rem' },
    lg: { padding: '14px 32px', fontSize: '1rem' },
  }

  const styleMap = {
    brand: {
      background: 'linear-gradient(120deg, var(--color-violet), var(--color-pink) 60%, var(--color-amber))',
      color: '#fff',
      boxShadow: hovered
        ? '0 6px 24px rgba(139,92,246,.45), 0 2px 8px rgba(255,79,163,.3)'
        : '0 4px 16px rgba(139,92,246,.3)',
    },
    danger: {
      background: 'linear-gradient(120deg, var(--color-danger), var(--color-pink))',
      color: '#fff',
      boxShadow: hovered ? '0 6px 24px rgba(255,107,129,.45)' : '0 4px 16px rgba(255,107,129,.3)',
    },
    ghost: {
      background: hovered ? 'rgba(255,255,255,.12)' : 'rgba(255,255,255,.07)',
      color: hovered ? '#fff' : 'rgba(255,255,255,.75)',
      boxShadow: hovered
        ? 'inset 0 0 0 1px rgba(255,255,255,.22)'
        : 'inset 0 0 0 1px rgba(255,255,255,.14)',
    },
  }

  return (
    <button
      type="button"
      onClick={onClick}
      disabled={disabled}
      onMouseEnter={() => setHovered(true)}
      onMouseLeave={() => { setHovered(false); setPressed(false) }}
      onMouseDown={() => setPressed(true)}
      onMouseUp={() => setPressed(false)}
      className={`inline-flex items-center justify-center gap-2 rounded-full font-semibold outline-none focus-visible:ring-2 focus-visible:ring-white ${disabled ? 'opacity-40 cursor-not-allowed' : ''} ${className}`}
      style={{
        ...sizes[size],
        ...(styleMap[variant] || styleMap.brand),
        transform: pressed ? 'scale(0.97)' : hovered ? 'scale(1.03)' : 'scale(1)',
        transition: 'transform 0.25s cubic-bezier(.3,1.6,.5,1), box-shadow 0.2s ease, background 0.2s ease, opacity 0.2s ease',
        filter: hovered && !pressed ? 'brightness(1.08)' : 'brightness(1)',
      }}
      {...props}
    >
      {children}
    </button>
  )
}
