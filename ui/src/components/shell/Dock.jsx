/**
 * Dock — §7.4.
 * Lives inside the 80px grid column, vertically centred.
 * NOT fixed-positioned — the grid handles the layout.
 * §9 row 1: stagger on mount. §9 row 2: hover scale 1.18 spring + tooltip.
 */
import React, { useState } from 'react'
import { Search, Home, Hand, Eye, Mic, Zap, User, MessageSquare } from 'lucide-react'

const ITEMS = [
  { id: 'search',   icon: Search,        label: 'Search',   type: 'action' },
  { id: 'home',     icon: Home,          label: 'Home',     type: 'nav' },
  { id: 'gestures', icon: Hand,          label: 'Gestures', type: 'nav' },
  { id: 'eyes',     icon: Eye,           label: 'Eyes',     type: 'nav' },
  null, // divider
  { id: 'voice',    icon: Mic,           label: 'Voice',    type: 'soon' },
  { id: 'macros',   icon: Zap,           label: 'Macros',   type: 'soon' },
  null, // divider
  { id: 'profile',  icon: User,          label: 'Profile',  type: 'nav' },
  { id: 'feedback', icon: MessageSquare, label: 'Feedback', type: 'action' },
]

const ACTIVE = {
  home:     { bg: 'linear-gradient(135deg,#8b5cf6,#ff4fa3)', glow: '0 0 18px rgba(139,92,246,.65)' },
  gestures: { bg: 'linear-gradient(135deg,#ffb347,#ff4fa3)', glow: '0 0 18px rgba(255,79,163,.65)' },
  eyes:     { bg: 'linear-gradient(135deg,#22d3ee,#8b5cf6)', glow: '0 0 18px rgba(34,211,238,.65)' },
  profile:  { bg: 'linear-gradient(135deg,#8b5cf6,#ff4fa3)', glow: '0 0 18px rgba(139,92,246,.65)' },
}

export default function Dock({ screen, onNavigate, onOpenPalette }) {
  const [hov, setHov] = useState(null)

  const handleClick = (item) => {
    if (item.id === 'search') onOpenPalette?.()
    else if (item.type === 'nav') onNavigate(item.id)
  }

  return (
    <nav
      aria-label="Navigation"
      style={{
        display: 'flex',
        flexDirection: 'column',
        alignItems: 'center',
        gap: 2,
        padding: '12px 8px',
        borderRadius: 36,
        background: 'linear-gradient(160deg, rgba(255,255,255,.16), rgba(255,255,255,.05))',
        backdropFilter: 'blur(28px) saturate(180%)',
        WebkitBackdropFilter: 'blur(28px) saturate(180%)',
        border: '1px solid rgba(255,255,255,.12)',
        boxShadow: 'inset 0 1px 0 rgba(255,255,255,.3), 0 24px 60px rgba(6,2,30,.55), 0 4px 12px rgba(0,0,0,.25)',
      }}
    >
      {ITEMS.map((item, i) => {
        if (!item) {
          return <div key={`div-${i}`} style={{ width: 28, height: 1, background: 'rgba(255,255,255,.1)', margin: '4px 0' }} />
        }

        const Icon = item.icon
        const isActive = item.type === 'nav' && item.id === screen
        const isSoon = item.type === 'soon'
        const isHov = hov === item.id
        const ast = ACTIVE[item.id]

        return (
          <div key={item.id} className="relative stagger-child" style={{ '--i': i, position: 'relative' }}>
            <button
              type="button"
              onClick={() => handleClick(item)}
              onMouseEnter={() => setHov(item.id)}
              onMouseLeave={() => setHov(null)}
              aria-label={item.label}
              aria-current={isActive ? 'page' : undefined}
              style={{
                width: 44, height: 44,
                borderRadius: '50%',
                display: 'flex', alignItems: 'center', justifyContent: 'center',
                border: 'none',
                background: isActive && ast ? ast.bg : isHov ? 'rgba(255,255,255,.12)' : 'transparent',
                boxShadow: isActive && ast ? ast.glow : 'none',
                color: isActive ? '#fff' : isHov ? '#fff' : 'rgba(255,255,255,.6)',
                opacity: isSoon ? 0.45 : 1,
                cursor: isSoon ? 'not-allowed' : 'pointer',
                transition: 'transform 0.28s cubic-bezier(.3,1.6,.5,1), background 0.2s, box-shadow 0.2s, color 0.2s',
                transform: isHov && !isActive ? 'scale(1.18)' : 'scale(1)',
                fontFamily: 'inherit',
                position: 'relative',
              }}
            >
              <Icon size={20} strokeWidth={isActive ? 2.2 : 1.8} />
              {isSoon && (
                <span style={{
                  position: 'absolute', top: 4, right: 4,
                  width: 6, height: 6, borderRadius: '50%',
                  background: '#ffb347',
                  boxShadow: '0 0 5px rgba(255,179,71,.6)',
                }} />
              )}
            </button>

            {/* Tooltip — slides in from left */}
            {isHov && (
              <div
                style={{
                  position: 'absolute',
                  left: 'calc(100% + 10px)',
                  top: '50%',
                  transform: 'translateY(-50%)',
                  whiteSpace: 'nowrap',
                  padding: '6px 12px',
                  borderRadius: 10,
                  background: 'rgba(8,5,28,.9)',
                  border: '1px solid rgba(255,255,255,.12)',
                  color: '#fff',
                  fontSize: 12,
                  fontWeight: 600,
                  boxShadow: '0 8px 24px rgba(0,0,0,.5)',
                  pointerEvents: 'none',
                  zIndex: 100,
                  animation: 'tooltip-in .18s ease-out both',
                }}
              >
                {item.label}
                {isSoon && <span style={{ marginLeft: 6, fontSize: 10, color: '#ffb347' }}>Soon</span>}
              </div>
            )}
          </div>
        )
      })}
    </nav>
  )
}
