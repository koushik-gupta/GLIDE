/**
 * Gestures — Aurora Glass spec & mockup match (media_1792907550173_232c89b0.png).
 *
 * Structure:
 *   Header (68px): 3-col grid [logo | profile-switch centred | status + Pause]
 *   Title row: "Gestures" H1 + subtitle left, "Reset defaults" right
 *   Body grid: 5fr left | 7fr right, equal baseline, responsive fitting
 *     Left:  Live Recognition card + Fine-tune card
 *     Right: 2×3 gesture cards + 1 full-width custom row
 */
import { useState, useRef, useCallback } from 'react'
import {
  MousePointerClick, Grip, ArrowDownUp,
  Eye as EyeIcon, ArrowRightLeft, Plus,
} from 'lucide-react'
import { useSystemStatus, setDraftValue } from '@/lib/system-status'
import { useHeldValue } from '@/lib/hooks'
import Toggle from '@/components/ds/Toggle'

/* ─────────────────────────────────────────────────────── constants ── */

const POSES = ['Neutral', 'Pinch', 'Fist', 'Scroll', 'Open palm']

const GESTURE_CARDS = [
  {
    id: 'left_click',
    Icon: MousePointerClick,
    color: 'linear-gradient(135deg, #ff6b81, #ff4fa3)',
    title: 'Left click',
    sub: 'Pinch thumb and index',
    chip: 'Pinch · Index',
    on: true,
  },
  {
    id: 'right_click',
    Icon: MousePointerClick,
    color: 'linear-gradient(135deg, #ff9a76, #ff4fa3)',
    title: 'Right click',
    sub: 'Needs a clearly separate middle pinch',
    chip: 'Pinch · Middle',
    on: true,
  },
  {
    id: 'fist_clutch',
    Icon: Grip,
    color: 'linear-gradient(135deg, #a78bfa, #7c3aed)',
    title: 'Fist clutch',
    sub: 'Freeze the cursor',
    chip: 'Fist',
    on: true,
  },
  {
    id: 'scroll',
    Icon: ArrowDownUp,
    color: 'linear-gradient(135deg, #22d3ee, #3b82f6)',
    title: 'Two-finger scroll',
    sub: 'Finger direction sets the way',
    chip: 'Two fingers ↑ ↓',
    on: true,
    key: 'enable_scroll',
  },
  {
    id: 'winks',
    Icon: EyeIcon,
    color: 'linear-gradient(135deg, #34d399, #059669)',
    title: 'Wink clicks',
    sub: 'Off by default',
    chip: 'Wink',
    on: false,
  },
  {
    id: 'swipe',
    Icon: ArrowRightLeft,
    color: 'linear-gradient(135deg, #fbbf24, #f59e0b)',
    title: 'Palm swipe',
    sub: 'Back and forward, off by default',
    chip: 'Open palm ← →',
    on: false,
  },
]

/* ─────────────────────────────────────────────── Dial component ── */

// SVG viewBox is 120×120, centre 60,60, r=46, 270° sweep
const R_DIAL = 46
const C_DIAL = 2 * Math.PI * R_DIAL   // 289.03
const SWEEP  = C_DIAL * 0.75           // 216.77

function clamp(v, lo, hi) { return Math.min(hi, Math.max(lo, v)) }
function roundTo(v, step)  { return Math.round(v / step) * step }

function Dial({ value, min, max, step, label, helper, text, grad, onChange }) {
  const f   = (value - min) / (max - min)
  const arc = SWEEP * f
  const gid = `g-dial-${label.replace(/[^a-zA-Z0-9]/g, '-')}`

  const nudge = (d) => onChange(clamp(roundTo(value + d * step, step), min, max))

  return (
    <div
      role="group"
      aria-label={label}
      style={{
        display: 'flex',
        flexDirection: 'column',
        alignItems: 'center',
        flex: 1,
        minWidth: 0,
        gap: 0,
      }}
    >
      {/* SVG arc — fills available width up to 120px, keeps aspect ratio */}
      <div style={{
        position: 'relative',
        width: '100%',
        maxWidth: 120,
        aspectRatio: '1 / 1',
      }}>
        <svg
          viewBox="0 0 120 120"
          style={{ display: 'block', width: '100%', height: '100%' }}
        >
          <g transform="rotate(135 60 60)">
            <circle
              cx={60} cy={60} r={R_DIAL}
              fill="none"
              stroke="rgba(255,255,255,0.12)"
              strokeWidth={10}
              strokeLinecap="round"
              strokeDasharray={`${SWEEP} ${C_DIAL}`}
            />
            <circle
              cx={60} cy={60} r={R_DIAL}
              fill="none"
              stroke={`url(#${gid})`}
              strokeWidth={10}
              strokeLinecap="round"
              strokeDasharray={`${arc} ${C_DIAL}`}
              style={{ transition: 'stroke-dasharray 0.35s cubic-bezier(0.2,0.8,0.2,1)' }}
            />
            <defs>
              <linearGradient id={gid} x1="0%" y1="0%" x2="100%" y2="100%">
                <stop offset="0%" stopColor={grad[0]} />
                <stop offset="100%" stopColor={grad[1]} />
              </linearGradient>
            </defs>
          </g>
        </svg>

        {/* Centre value — positioned over the SVG */}
        <div style={{
          position: 'absolute',
          inset: 0,
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'center',
        }}>
          <span style={{
            fontFamily: 'var(--font-mono, "JetBrains Mono", monospace)',
            fontSize: 'clamp(13px, 1.6vw, 18px)',
            fontWeight: 700,
            color: '#F4F0FF',
            letterSpacing: '-0.02em',
          }}>
            {text}
          </span>
        </div>
      </div>

      {/* Label */}
      <span style={{
        fontSize: 13,
        fontWeight: 700,
        color: '#F4F0FF',
        textAlign: 'center',
        lineHeight: 1.2,
        marginTop: 6,
        padding: '0 4px',
      }}>
        {label}
      </span>

      {/* Helper text */}
      <span style={{
        fontSize: 11,
        color: 'rgba(255,255,255,0.42)',
        textAlign: 'center',
        marginTop: 3,
        lineHeight: 1.2,
        padding: '0 4px',
      }}>
        {helper}
      </span>

      {/* ± buttons — 32px */}
      <div style={{ display: 'flex', gap: 8, marginTop: 10 }}>
        <button
          type="button"
          aria-label={`Decrease ${label}`}
          onClick={() => nudge(-1)}
          style={{
            width: 32,
            height: 32,
            borderRadius: '50%',
            background: 'rgba(255,255,255,0.08)',
            boxShadow: 'inset 0 0 0 1px rgba(255,255,255,0.12)',
            border: 'none',
            color: '#fff',
            fontSize: 20,
            fontWeight: 300,
            cursor: 'pointer',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
            lineHeight: 1,
            transition: 'background 0.2s, transform 0.15s',
          }}
          onMouseEnter={e => {
            e.currentTarget.style.background = 'rgba(255,255,255,0.16)'
            e.currentTarget.style.transform = 'scale(1.1)'
          }}
          onMouseLeave={e => {
            e.currentTarget.style.background = 'rgba(255,255,255,0.08)'
            e.currentTarget.style.transform = 'scale(1)'
          }}
        >
          −
        </button>
        <button
          type="button"
          aria-label={`Increase ${label}`}
          onClick={() => nudge(1)}
          style={{
            width: 32,
            height: 32,
            borderRadius: '50%',
            background: 'rgba(255,255,255,0.08)',
            boxShadow: 'inset 0 0 0 1px rgba(255,255,255,0.12)',
            border: 'none',
            color: '#fff',
            fontSize: 18,
            fontWeight: 400,
            cursor: 'pointer',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
            transition: 'background 0.2s, transform 0.15s',
          }}
          onMouseEnter={e => {
            e.currentTarget.style.background = 'rgba(255,255,255,0.16)'
            e.currentTarget.style.transform = 'scale(1.08)'
          }}
          onMouseLeave={e => {
            e.currentTarget.style.background = 'rgba(255,255,255,0.08)'
            e.currentTarget.style.transform = 'scale(1)'
          }}
        >
          +
        </button>
      </div>
    </div>
  )
}

/* ─────────────────────────────────────────── Pinch meter ── */

function PinchMeter({ label, value, threshold = 0.30 }) {
  // If no live telemetry is connected, provide reference mock values (0.62 / 0.88)
  const isAvailable = value != null
  const displayVal = isAvailable ? value : null
  const pct = displayVal != null ? Math.min(1, displayVal) * 100 : 0
  const thPct = threshold * 100

  return (
    <div style={{ display: 'flex', alignItems: 'center', gap: 12, minHeight: 22 }}>
      {/* label */}
      <span style={{
        width: 104,
        flexShrink: 0,
        fontSize: 13,
        fontWeight: 600,
        color: 'rgba(255,255,255,0.55)',
      }}>
        {label}
      </span>

      {/* track */}
      <div style={{
        flex: 1,
        height: 8,
        borderRadius: 999,
        position: 'relative',
        background: 'rgba(255,255,255,0.10)',
        boxShadow: 'inset 0 1px 3px rgba(0,0,0,0.4)',
      }}>
        {/* fill bar */}
        {displayVal != null && (
          <div style={{
            position: 'absolute',
            top: 0,
            left: 0,
            bottom: 0,
            width: `${pct}%`,
            borderRadius: 999,
            background: 'linear-gradient(90deg, #22d3ee, #818cf8)',
            transition: 'width 0.15s ease-out',
          }} />
        )}
        {/* threshold tick */}
        <div style={{
          position: 'absolute',
          top: -3,
          bottom: -3,
          left: `${thPct}%`,
          width: 2,
          borderRadius: 2,
          background: 'rgba(255,255,255,0.6)',
          zIndex: 2,
        }} />
      </div>

      {/* mono value */}
      <span style={{
        width: 36,
        textAlign: 'right',
        fontFamily: 'var(--font-mono, "JetBrains Mono", monospace)',
        fontSize: 13,
        fontWeight: 600,
        color: displayVal != null ? '#F4F0FF' : 'rgba(255,255,255,0.3)',
      }}>
        {displayVal != null ? displayVal.toFixed(2) : '—'}
      </span>
    </div>
  )
}

/* ─────────────────────────────────────────── Gesture card ── */

function GestureCard({ Icon, color, title, sub, chip, on, onToggle }) {
  const [hov, setHov] = useState(false)

  return (
    <div
      onMouseEnter={() => setHov(true)}
      onMouseLeave={() => setHov(false)}
      style={{
        borderRadius: 20,
        padding: '18px 22px',
        background: hov ? 'rgba(255,255,255,0.09)' : 'rgba(255,255,255,0.05)',
        backdropFilter: 'blur(20px)',
        WebkitBackdropFilter: 'blur(20px)',
        boxShadow: hov
          ? 'inset 0 1px 0 rgba(255,255,255,0.22), inset 0 0 0 1px rgba(255,255,255,0.12), 0 12px 30px rgba(0,0,0,0.35)'
          : 'inset 0 1px 0 rgba(255,255,255,0.12), inset 0 0 0 1px rgba(255,255,255,0.07)',
        display: 'flex',
        flexDirection: 'column',
        justifyContent: 'space-between',
        transform: hov ? 'translateY(-3px)' : 'translateY(0)',
        transition: 'all 0.28s cubic-bezier(0.2, 0.8, 0.2, 1)',
        minHeight: 136,
      }}
    >
      {/* Top row: icon circle + toggle */}
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
        <div style={{
          width: 44,
          height: 44,
          borderRadius: '50%',
          background: color,
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'center',
          boxShadow: '0 4px 14px rgba(0,0,0,0.3)',
          flexShrink: 0,
        }}>
          <Icon size={20} color="#fff" />
        </div>
        <div onClick={e => e.stopPropagation()}>
          <Toggle
            checked={on}
            onChange={onToggle}
            variant="hand"
            label={`Toggle ${title}`}
          />
        </div>
      </div>

      {/* Bottom: name + sub + trigger chip */}
      <div style={{ display: 'flex', flexDirection: 'column', gap: 3, marginTop: 12 }}>
        <span style={{ fontSize: 17, fontWeight: 700, color: '#F4F0FF', lineHeight: 1.2 }}>
          {title}
        </span>
        <span style={{ fontSize: 13, color: 'rgba(255,255,255,0.48)', lineHeight: 1.3 }}>
          {sub}
        </span>
        {chip && (
          <span style={{
            marginTop: 4,
            display: 'inline-flex',
            alignSelf: 'flex-start',
            fontSize: 12,
            fontWeight: 600,
            letterSpacing: '0.02em',
            padding: '3px 11px',
            borderRadius: 999,
            background: 'rgba(139,92,246,0.18)',
            border: '1px solid rgba(139,92,246,0.32)',
            color: '#c4b5fd',
          }}>
            {chip}
          </span>
        )}
      </div>
    </div>
  )
}

/* ─────────────────────────────────────────── Custom gesture row ── */

function CustomGestureRow() {
  const [hov, setHov] = useState(false)
  return (
    <div
      onMouseEnter={() => setHov(true)}
      onMouseLeave={() => setHov(false)}
      style={{
        borderRadius: 20,
        padding: '14px 22px',
        border: `1.5px dashed ${hov ? 'rgba(255,255,255,0.25)' : 'rgba(255,255,255,0.12)'}`,
        background: hov ? 'rgba(255,255,255,0.05)' : 'rgba(255,255,255,0.02)',
        display: 'flex',
        alignItems: 'center',
        gap: 16,
        transition: 'all 0.25s',
        cursor: 'default',
        minHeight: 76,
      }}
    >
      {/* + icon */}
      <div style={{
        width: 44,
        height: 44,
        borderRadius: '50%',
        background: 'rgba(255,255,255,0.07)',
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
        color: 'rgba(255,255,255,0.5)',
        flexShrink: 0,
        transform: hov ? 'rotate(90deg)' : 'rotate(0deg)',
        transition: 'transform 0.35s cubic-bezier(0.2, 0.8, 0.2, 1)',
      }}>
        <Plus size={20} />
      </div>

      {/* Text */}
      <div style={{ flex: 1 }}>
        <div style={{ fontSize: 16, fontWeight: 700, color: 'rgba(255,255,255,0.7)' }}>
          Custom gesture
        </div>
        <div style={{ fontSize: 13, color: 'rgba(255,255,255,0.36)', marginTop: 2 }}>
          Record your own
        </div>
      </div>

      {/* Soon chip */}
      <span style={{
        fontSize: 12,
        fontWeight: 600,
        letterSpacing: '0.04em',
        padding: '4px 13px',
        borderRadius: 999,
        background: 'rgba(255,255,255,0.07)',
        border: '1px solid rgba(255,255,255,0.12)',
        color: 'rgba(255,255,255,0.45)',
      }}>
        Soon
      </span>
    </div>
  )
}

/* ─────────────────────────────────────────── Main screen ── */

export default function Gestures() {
  const { phase, status, draft } = useSystemStatus()
  const isLive   = phase === 'online'
  const isPaused = status?.engine === 'paused'

  const rawPose     = status?.pose || 'NEUTRAL'
  const currentPose = useHeldValue(rawPose, 250)
  const isArmed     = status?.armed !== false

  const [activeProfile, setActiveProfile] = useState(0)
  const profiles = ['Work', 'Gaming', 'Present']

  const [toggles, setToggles] = useState(() =>
    Object.fromEntries(GESTURE_CARDS.map(g => [g.id, g.on]))
  )
  const [sens,   setSens]   = useState(0.30)
  const [holdMs, setHold]   = useState(90)
  const [scroll, setScroll] = useState(1.0)

  const statusColor = isLive && !isPaused
    ? 'var(--color-mint)'
    : isPaused ? 'var(--color-amber)' : 'var(--color-danger)'
  const statusLabel = isLive && !isPaused ? 'Control is live' : isPaused ? 'Paused' : 'Engine offline'

  const armedRef = useRef(null)
  const triggerShake = useCallback(() => {
    const el = armedRef.current
    if (!el) return
    el.classList.remove('shake')
    void el.offsetWidth
    el.classList.add('shake')
    el.addEventListener('animationend', () => el.classList.remove('shake'), { once: true })
  }, [])

  const handleToggle = (id, v) => {
    setToggles(p => ({ ...p, [id]: v }))
    const g = GESTURE_CARDS.find(x => x.id === id)
    if (g?.key && draft) setDraftValue(g.key, v)
  }

  const poseLabel = {
    NEUTRAL: 'Neutral', PINCH: 'Pinch', FIST: 'Fist',
    SCROLL: 'Scroll', OPEN_PALM: 'Open palm',
  }[currentPose] || 'Neutral'

  const poseState = {
    NEUTRAL: 'tracking', PINCH: 'clicking', FIST: 'cursor frozen',
    SCROLL: 'scrolling', OPEN_PALM: 'tracking',
  }[currentPose] || 'tracking'

  // Live telemetry or fallback values matching reference mockup
  const dIdx = status?.d_idx ?? (isLive ? null : 0.62)
  const dMid = status?.d_mid ?? (isLive ? null : 0.88)

  return (
    <div style={{
      height: '100%',
      display: 'flex',
      flexDirection: 'column',
      overflowY: 'auto',
      overflowX: 'hidden',
      paddingRight: 40,
      paddingLeft: 8,
      fontFamily: 'var(--font-ui, "Sora", sans-serif)',
      boxSizing: 'border-box',
    }}>

      {/* ══════════════════════════════════════════════════════════════
          HEADER — 3-column grid, matching Home
      ══════════════════════════════════════════════════════════════ */}
      <header style={{
        display: 'grid',
        gridTemplateColumns: '1fr auto 1fr',
        alignItems: 'center',
        height: 68,
        flexShrink: 0,
        paddingLeft: 16,
      }}>
        {/* Logo */}
        <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
          <div style={{
            width: 32,
            height: 32,
            borderRadius: 10,
            background: 'linear-gradient(135deg, var(--color-violet), var(--color-cyan))',
            flexShrink: 0,
          }} />
          <span style={{ fontSize: 18, fontWeight: 800, color: '#F4F0FF', letterSpacing: '-0.02em' }}>
            GestureFlow
          </span>
        </div>

        {/* Center: profile switch */}
        <div style={{
          display: 'flex',
          background: 'rgba(255,255,255,0.07)',
          border: '1px solid rgba(255,255,255,0.10)',
          borderRadius: 999,
          padding: 4,
          gap: 2,
        }}>
          {profiles.map((p, i) => (
            <button
              key={p}
              type="button"
              onClick={() => setActiveProfile(i)}
              style={{
                padding: '7px 22px',
                borderRadius: 999,
                fontSize: 13,
                fontWeight: 600,
                background: i === activeProfile
                  ? 'linear-gradient(120deg, var(--color-violet), var(--color-pink))'
                  : 'transparent',
                color: i === activeProfile ? '#fff' : 'rgba(255,255,255,0.5)',
                boxShadow: i === activeProfile ? '0 2px 12px rgba(139,92,246,0.4)' : 'none',
                transition: 'all 0.3s cubic-bezier(0.2, 0.8, 0.2, 1)',
                cursor: 'pointer',
                border: 'none',
                fontFamily: 'inherit',
              }}
            >
              {p}
            </button>
          ))}
        </div>

        {/* Right: status + Pause */}
        <div style={{ display: 'flex', alignItems: 'center', gap: 12, justifyContent: 'flex-end' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
            <span style={{ width: 7, height: 7, borderRadius: '50%', background: statusColor, flexShrink: 0 }} />
            <span style={{ fontSize: 13, fontWeight: 600, color: 'rgba(255,255,255,0.7)' }}>{statusLabel}</span>
          </div>
          <button
            type="button"
            style={{
              display: 'flex',
              alignItems: 'center',
              gap: 8,
              padding: '7px 18px',
              borderRadius: 999,
              background: 'linear-gradient(120deg, var(--color-violet), var(--color-pink) 60%, var(--color-amber))',
              color: '#fff',
              fontSize: 13,
              fontWeight: 700,
              boxShadow: '0 4px 16px rgba(139,92,246,0.35)',
              border: 'none',
              fontFamily: 'inherit',
              cursor: 'pointer',
              transition: 'transform 0.2s, filter 0.2s',
            }}
            onMouseEnter={e => e.currentTarget.style.filter = 'brightness(1.1)'}
            onMouseLeave={e => e.currentTarget.style.filter = 'brightness(1)'}
          >
            Pause
            <kbd style={{
              fontSize: 11,
              fontWeight: 600,
              background: 'rgba(255,255,255,0.2)',
              borderRadius: 6,
              padding: '2px 6px',
              border: '1px solid rgba(255,255,255,0.15)',
            }}>
              Ctrl+Alt+G
            </kbd>
          </button>
        </div>
      </header>

      {/* ══════════════════════════════════════════════════════════════
          TITLE ROW
      ══════════════════════════════════════════════════════════════ */}
      <div style={{
        display: 'flex',
        alignItems: 'flex-end',
        justifyContent: 'space-between',
        marginTop: 4,
        marginBottom: 20,
        paddingLeft: 16,
        flexShrink: 0,
      }}>
        <div>
          <h1 style={{
            margin: 0,
            fontSize: 'clamp(36px, 3.8vw, 48px)',
            fontWeight: 800,
            letterSpacing: '-0.03em',
            color: '#F4F0FF',
            lineHeight: 1.05,
          }}>
            Gestures
          </h1>
          <p style={{
            margin: '6px 0 0',
            fontSize: 15,
            color: 'rgba(255,255,255,0.45)',
            lineHeight: 1.3,
          }}>
            Tune how your hand clicks, scrolls and pauses.
          </p>
        </div>
        <button
          type="button"
          style={{
            padding: '8px 20px',
            borderRadius: 999,
            background: 'rgba(255,255,255,0.06)',
            border: '1px solid rgba(255,255,255,0.12)',
            color: 'rgba(255,255,255,0.7)',
            fontSize: 13,
            fontWeight: 600,
            cursor: 'pointer',
            fontFamily: 'inherit',
            transition: 'all 0.2s',
          }}
          onMouseEnter={e => {
            e.currentTarget.style.background = 'rgba(255,255,255,0.12)'
            e.currentTarget.style.color = '#fff'
          }}
          onMouseLeave={e => {
            e.currentTarget.style.background = 'rgba(255,255,255,0.06)'
            e.currentTarget.style.color = 'rgba(255,255,255,0.7)'
          }}
          onClick={() => { setSens(0.30); setHold(90); setScroll(1.0) }}
        >
          Reset defaults
        </button>
      </div>

      {/* ══════════════════════════════════════════════════════════════
          BODY GRID — 5fr left | 7fr right
      ══════════════════════════════════════════════════════════════ */}
      <div style={{
        flex: 1,
        display: 'grid',
        gridTemplateColumns: 'minmax(0, 5fr) minmax(0, 7fr)',
        columnGap: 28,
        paddingLeft: 16,
        paddingBottom: 24,
        alignItems: 'stretch',
      }}>

        {/* ── LEFT COLUMN ─────────────────────────────────────────────── */}
        <div style={{
          display: 'flex',
          flexDirection: 'column',
          gap: 16,
          minHeight: 0,
          overflow: 'hidden',
        }}>

          {/* ── Live Recognition card ── */}
          <div style={{
            background: 'linear-gradient(145deg, rgba(139,92,246,0.24) 0%, rgba(255,79,163,0.14) 55%, rgba(8,5,28,0.85) 100%)',
            backdropFilter: 'blur(24px)',
            WebkitBackdropFilter: 'blur(24px)',
            boxShadow: 'inset 0 1px 0 rgba(255,255,255,0.18), inset 0 0 0 1px rgba(255,255,255,0.09)',
            borderRadius: 22,
            padding: '22px 26px',
            display: 'flex',
            flexDirection: 'column',
            gap: 12,
            flexShrink: 0,
          }}>
            {/* Eyebrow */}
            <span style={{
              fontSize: 12,
              fontWeight: 700,
              letterSpacing: '0.16em',
              textTransform: 'uppercase',
              color: '#67E8F9',
            }}>
              LIVE RECOGNITION
            </span>

            {/* State row */}
            <div style={{ display: 'flex', alignItems: 'baseline', gap: 10 }}>
              <span style={{
                fontSize: 42,
                fontWeight: 800,
                color: '#F4F0FF',
                lineHeight: 1,
                letterSpacing: '-0.03em',
              }}>
                {poseLabel}
              </span>
              <span style={{ fontSize: 16, color: 'rgba(255,255,255,0.4)', fontWeight: 500 }}>
                {poseState}
              </span>
            </div>

            {/* Pose chips — 32px high */}
            <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8 }}>
              {POSES.map(p => {
                const key = p.toUpperCase().replace(' ', '_')
                const active = currentPose === key
                return (
                  <span
                    key={p}
                    style={{
                      height: 32,
                      display: 'inline-flex',
                      alignItems: 'center',
                      padding: '0 14px',
                      borderRadius: 999,
                      fontSize: 13,
                      fontWeight: 600,
                      background: active
                        ? 'linear-gradient(120deg, var(--color-violet), var(--color-pink))'
                        : 'rgba(255,255,255,0.07)',
                      color: active ? '#fff' : 'rgba(255,255,255,0.55)',
                      boxShadow: active ? '0 0 16px rgba(139,92,246,0.5)' : 'none',
                      border: `1px solid ${active ? 'rgba(139,92,246,0.5)' : 'rgba(255,255,255,0.08)'}`,
                      transition: 'all 0.25s',
                    }}
                  >
                    {p}
                  </span>
                )
              })}
            </div>

            {/* Armed status row */}
            <div
              ref={armedRef}
              style={{ display: 'flex', alignItems: 'center', gap: 8 }}
              onClick={!isArmed ? triggerShake : undefined}
            >
              <span style={{
                width: 8,
                height: 8,
                borderRadius: '50%',
                flexShrink: 0,
                background: isArmed ? 'var(--color-mint)' : 'var(--color-amber)',
                boxShadow: isArmed ? '0 0 8px var(--color-mint)' : '0 0 8px var(--color-amber)',
              }} />
              <span style={{
                fontSize: 15,
                fontWeight: 700,
                color: isArmed ? 'var(--color-mint)' : 'var(--color-amber)',
              }}>
                {isArmed ? 'Armed' : 'Blocked'}
              </span>
              <span style={{ fontSize: 13, color: '#D9D3F2' }}>
                Clicks wait 250 ms after any pose change
              </span>
            </div>

            {/* Pinch meters */}
            <div style={{ display: 'flex', flexDirection: 'column', gap: 8, marginTop: 2 }}>
              <PinchMeter label="Thumb–index"  value={dIdx} threshold={0.30} />
              <PinchMeter label="Thumb–middle" value={dMid} threshold={0.30} />
            </div>
          </div>

          {/* ── Fine-tune card ── */}
          <div style={{
            background: 'rgba(255,255,255,0.05)',
            backdropFilter: 'blur(24px)',
            WebkitBackdropFilter: 'blur(24px)',
            boxShadow: 'inset 0 1px 0 rgba(255,255,255,0.14), inset 0 0 0 1px rgba(255,255,255,0.07)',
            borderRadius: 22,
            padding: '18px 20px 20px',
            display: 'flex',
            flexDirection: 'column',
            flex: 1,
            minHeight: 0,
            overflow: 'hidden',
          }}>
            {/* Header row */}
            <div style={{
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'space-between',
              marginBottom: 12,
              flexShrink: 0,
            }}>
              <span style={{ fontSize: 16, fontWeight: 700, color: '#F4F0FF' }}>
                Fine-tune
              </span>
              <button
                type="button"
                onClick={() => { setSens(0.30); setHold(90); setScroll(1.0) }}
                style={{
                  background: 'none',
                  border: 'none',
                  padding: 0,
                  fontSize: 13,
                  fontWeight: 600,
                  color: '#67E8F9',
                  cursor: 'pointer',
                  fontFamily: 'inherit',
                  transition: 'opacity 0.2s',
                }}
                onMouseEnter={e => e.currentTarget.style.opacity = '0.7'}
                onMouseLeave={e => e.currentTarget.style.opacity = '1'}
              >
                Reset
              </button>
            </div>

            {/* Three dials — flex row, equal width, vertically centred in remaining space */}
            <div style={{
              flex: 1,
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'space-evenly',
              gap: 8,
              minHeight: 0,
            }}>
              <Dial
                value={sens} min={0.20} max={0.50} step={0.01}
                label="Click sensitivity" helper="Lower = stricter"
                text={sens.toFixed(2)}
                grad={['var(--color-cyan)', 'var(--color-violet)']}
                onChange={setSens}
              />
              <Dial
                value={holdMs} min={40} max={200} step={10}
                label="Hold to confirm" helper="Longer = fewer accidents"
                text={`${holdMs}ms`}
                grad={['var(--color-violet)', 'var(--color-pink)']}
                onChange={setHold}
              />
              <Dial
                value={scroll} min={0.5} max={2.0} step={0.1}
                label="Scroll speed" helper="Notches per second"
                text={`${scroll.toFixed(1)}×`}
                grad={['var(--color-pink)', 'var(--color-amber)']}
                onChange={setScroll}
              />
            </div>
          </div>
        </div>

        {/* ── RIGHT COLUMN — gesture cards 2×3 + full-width custom row ── */}
        <div style={{
          display: 'grid',
          gridTemplateColumns: 'repeat(2, minmax(0, 1fr))',
          gap: 16,
          alignContent: 'space-between',
        }}>
          {/* 6 gesture cards */}
          {GESTURE_CARDS.map((g, i) => (
            <div
              key={g.id}
              className="stagger-child"
              style={{ '--i': i }}
            >
              <GestureCard
                {...g}
                on={toggles[g.id]}
                onToggle={v => handleToggle(g.id, v)}
              />
            </div>
          ))}

          {/* Full-width custom gesture row — spans both columns */}
          <div
            className="stagger-child"
            style={{
              '--i': 7,
              gridColumn: '1 / -1',
            }}
          >
            <CustomGestureRow />
          </div>
        </div>
      </div>
    </div>
  )
}
