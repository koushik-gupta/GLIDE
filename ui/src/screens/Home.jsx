/**
 * Home — matches GESTUREFLOW_UI_FIX_PROMPT.md §2 layout spec + reference mockup.
 *
 * Structure:
 *   header (104px): 3-col grid [logo | mode-switch centred | status+pause]
 *   hero (flex:1):  2-col grid [left: eyebrow+title+CTAs+toggles | right: orb+priority]
 *   modules block:  section heading + 5-col fluid grid of cards
 */
import { useState } from 'react'
import { Hand, Eye, Mic, Zap, Plus, Zap as FlashIcon } from 'lucide-react'
import { useSystemStatus } from '@/lib/system-status'
import Toggle from '@/components/ds/Toggle'
import Chip from '@/components/ds/Chip'

/* ── Inline sub-components ──────────────────────────────────────────── */

function OrbDisplay({ mode = 'GAZE', snapOn, calibrated, fps }) {
  const modeMap = {
    GAZE:           { a: '#22d3ee', b: '#8b5cf6', label: 'Eyes',   sub: 'Cursor holds until you fixate' },
    HAND:           { a: '#ffb347', b: '#ff4fa3', label: 'Hand',   sub: 'Move your wrist to aim' },
    MOUSE_OVERRIDE: { a: '#aaa',    b: '#666',    label: 'Mouse',  sub: 'Physical mouse in control' },
    PAUSED:         { a: '#555',    b: '#333',    label: 'Paused', sub: 'All input paused' },
  }
  const m = modeMap[mode] || modeMap.GAZE

  return (
    /* Outer container — fixed size, relative so pills can be placed with absolute */
    <div className="relative" style={{ width: 400, height: 400, flexShrink: 0 }}>

      {/* ── Static labels — horizontal pills, never rotated ───────── */}
      {/* Top-left: Snap on */}
      <div className="absolute flex items-center gap-1.5" style={{ top: 60, left: -10 }}>
        <span style={{ width: 7, height: 7, borderRadius: '50%', background: 'var(--color-mint)', flexShrink: 0 }} />
        <span style={{ fontSize: 13, fontWeight: 600, color: '#F4F0FF' }}>{snapOn ? 'Snap on' : 'Snap off'}</span>
      </div>

      {/* Right-middle: Calibrated today */}
      <div className="absolute flex items-center gap-1.5" style={{ top: '44%', right: -16, transform: 'translateY(-50%)' }}>
        <span style={{ width: 7, height: 7, borderRadius: '50%', background: 'var(--color-cyan)', flexShrink: 0 }} />
        <span style={{ fontSize: 13, fontWeight: 600, color: '#F4F0FF' }}>{calibrated ? 'Calibrated today' : 'Not calibrated'}</span>
      </div>

      {/* Bottom-left: 720p · 30 fps */}
      <div className="absolute flex items-center gap-1.5" style={{ bottom: 58, left: -10 }}>
        <span style={{ width: 7, height: 7, borderRadius: '50%', background: 'var(--color-amber)', flexShrink: 0 }} />
        <span style={{ fontSize: 13, fontWeight: 600, color: '#F4F0FF' }}>{fps || '720p · 30 fps'}</span>
      </div>

      {/* ── Orb ring + sphere ─────────────────────────────────────── */}
      <div
        className="absolute rounded-full orb-ring"
        style={{
          inset: 0,
          background: `conic-gradient(from 0deg, ${m.a}, var(--color-violet), var(--color-pink), var(--color-amber), ${m.a})`,
          animation: 'spin 10s linear infinite',
          mask: 'radial-gradient(farthest-side, transparent calc(100% - 13px), #000 calc(100% - 12px))',
          WebkitMask: 'radial-gradient(farthest-side, transparent calc(100% - 13px), #000 calc(100% - 12px))',
          filter: 'drop-shadow(0 0 20px rgba(139,92,246,.7)) drop-shadow(0 0 40px rgba(34,211,238,.3))',
          transition: 'filter 0.6s',
        }}
      />

      {/* Pulse rings */}
      <div className="absolute rounded-full pointer-events-none"
        style={{ inset: 0, border: `1.5px solid ${m.a}`, animation: 'ring-pulse 3.6s ease-out infinite', opacity: 0.5 }} />
      <div className="absolute rounded-full pointer-events-none"
        style={{ inset: 0, border: '1.5px solid var(--color-pink)', animation: 'ring-pulse 3.6s ease-out infinite', animationDelay: '1.8s', opacity: 0.4 }} />

      {/* Dark sphere fill */}
      <div
        className="absolute rounded-full flex flex-col items-center justify-center"
        style={{
          inset: '6.5%',
          background: `radial-gradient(circle at 38% 32%, rgba(255,255,255,.07) 0%, rgba(8,5,28,.95) 60%)`,
          boxShadow: 'inset 0 2px 40px rgba(0,0,0,.6), inset 0 0 0 1px rgba(255,255,255,.05)',
        }}
      >
        <span style={{ fontSize: 11, fontWeight: 700, letterSpacing: '.22em', color: 'rgba(255,255,255,.4)', textTransform: 'uppercase', marginBottom: 4 }}>
          AIMING WITH
        </span>
        <span
          style={{
            fontSize: 68,
            fontWeight: 800,
            letterSpacing: '-.03em',
            lineHeight: 1,
            background: `linear-gradient(135deg, ${m.a}, ${m.b})`,
            WebkitBackgroundClip: 'text',
            WebkitTextFillColor: 'transparent',
            backgroundClip: 'text',
          }}
        >
          {m.label}
        </span>
        <span style={{ fontSize: 13, color: 'rgba(255,255,255,.45)', marginTop: 8, textAlign: 'center', maxWidth: 160, lineHeight: 1.3 }}>
          {m.sub}
        </span>
      </div>
    </div>
  )
}

function ControlPriority({ mode = 'GAZE' }) {
  const items = [
    { id: 'MOUSE_OVERRIDE', label: '1 Mouse' },
    { id: 'HAND',           label: '2 Hand' },
    { id: 'GAZE',           label: '3 Gaze' },
  ]
  return (
    <div className="flex items-center gap-2" style={{ justifyContent: 'center' }}>
      <span style={{ fontSize: 13, color: 'rgba(255,255,255,.45)', fontWeight: 600, marginRight: 4 }}>Control priority</span>
      {items.map((item, i) => (
        <div key={item.id} className="flex items-center gap-2">
          <span
            style={{
              fontSize: 13,
              fontWeight: 600,
              padding: '5px 14px',
              borderRadius: 999,
              background: mode === item.id ? 'linear-gradient(120deg,var(--color-violet),var(--color-cyan))' : 'rgba(255,255,255,.08)',
              color: mode === item.id ? '#fff' : 'rgba(255,255,255,.55)',
              border: `1px solid ${mode === item.id ? 'rgba(139,92,246,.4)' : 'rgba(255,255,255,.1)'}`,
              boxShadow: mode === item.id ? '0 0 12px rgba(139,92,246,.3)' : 'none',
              transition: 'all 0.3s ease',
            }}
          >
            {item.label}
          </span>
          {i < items.length - 1 && (
            <span style={{ color: 'rgba(255,255,255,.25)', fontSize: 12 }}>›</span>
          )}
        </div>
      ))}
    </div>
  )
}

function ModuleCard({ icon: Icon, title, summary, accent = 'eyes', enabled, onToggle, variant = 'active', onClick, soon }) {
  const [hov, setHov] = useState(false)

  const gradMap = {
    eyes: { card: 'linear-gradient(145deg,rgba(34,211,238,.16),rgba(139,92,246,.1))', icon: 'linear-gradient(135deg,var(--color-cyan),var(--color-violet))' },
    hand: { card: 'linear-gradient(145deg,rgba(255,179,71,.16),rgba(255,79,163,.1))',  icon: 'linear-gradient(135deg,var(--color-amber),var(--color-pink))' },
  }
  const g = gradMap[accent] || gradMap.eyes

  if (variant === 'add') return (
    <button
      type="button" onClick={onClick}
      onMouseEnter={() => setHov(true)} onMouseLeave={() => setHov(false)}
      aria-label="Add module"
      style={{
        height: 176, borderRadius: 24, padding: 24, width: '100%',
        border: `2px dashed ${hov ? 'rgba(255,255,255,.3)' : 'rgba(255,255,255,.14)'}`,
        background: hov ? 'rgba(255,255,255,.06)' : 'rgba(255,255,255,.025)',
        display: 'flex', flexDirection: 'column', alignItems: 'center', justifyContent: 'center', gap: 10,
        transform: hov ? 'translateY(-4px)' : 'translateY(0)',
        transition: 'all 0.3s cubic-bezier(.3,1.6,.5,1)',
        cursor: 'pointer',
      }}
    >
      <div style={{
        width: 52, height: 52, borderRadius: '50%',
        background: hov ? 'rgba(255,255,255,.14)' : 'rgba(255,255,255,.08)',
        display: 'flex', alignItems: 'center', justifyContent: 'center',
        color: 'rgba(255,255,255,.5)',
        transform: hov ? 'rotate(90deg)' : 'rotate(0deg)',
        transition: 'transform 0.35s cubic-bezier(.3,1.6,.5,1), background 0.2s',
      }}>
        <Plus size={22} />
      </div>
      <span style={{ fontSize: 16, fontWeight: 700, color: 'rgba(255,255,255,.65)' }}>{title}</span>
      <span style={{ fontSize: 13, color: 'rgba(255,255,255,.35)', textAlign: 'center' }}>{summary}</span>
    </button>
  )

  return (
    <button
      type="button" onClick={onClick}
      onMouseEnter={() => setHov(true)} onMouseLeave={() => setHov(false)}
      style={{
        height: 176, borderRadius: 24, padding: 24, width: '100%',
        background: hov ? g.card.replace(/rgba\((\d+),(\d+),(\d+),([\d.]+)\)/g, (_, r, g2, b, a) => `rgba(${r},${g2},${b},${Math.min(1, parseFloat(a) * 1.7)})`) : g.card,
        backdropFilter: 'blur(20px)',
        WebkitBackdropFilter: 'blur(20px)',
        boxShadow: hov
          ? 'inset 0 1px 0 rgba(255,255,255,.25), inset 0 0 0 1px rgba(255,255,255,.12), 0 16px 40px rgba(0,0,0,.35)'
          : 'inset 0 1px 0 rgba(255,255,255,.14), inset 0 0 0 1px rgba(255,255,255,.08)',
        display: 'flex', flexDirection: 'column', justifyContent: 'space-between', textAlign: 'left',
        transform: hov ? 'translateY(-4px)' : 'translateY(0)',
        transition: 'all 0.3s cubic-bezier(.3,1.6,.5,1)',
        cursor: onClick ? 'pointer' : 'default',
        opacity: soon ? (hov ? 0.75 : 0.65) : 1,
      }}
    >
      {/* Top row: icon + switch/soon chip */}
      <div style={{ display: 'flex', alignItems: 'flex-start', justifyContent: 'space-between' }}>
        <div style={{
          width: 52, height: 52, borderRadius: '50%',
          background: soon ? 'rgba(255,255,255,.08)' : g.icon,
          display: 'flex', alignItems: 'center', justifyContent: 'center',
          color: soon ? 'rgba(255,255,255,.4)' : '#fff',
        }}>
          {Icon && <Icon size={22} />}
        </div>
        {soon ? (
          <span style={{
            fontSize: 11, fontWeight: 700, color: 'rgba(255,255,255,.5)',
            background: 'rgba(255,255,255,.1)', border: '1px solid rgba(255,255,255,.15)',
            borderRadius: 999, padding: '3px 10px', letterSpacing: '.06em',
          }}>Soon</span>
        ) : onToggle ? (
          <div onClick={e => e.stopPropagation()}>
            <Toggle checked={enabled} onChange={onToggle} variant={accent} label={`Toggle ${title}`} />
          </div>
        ) : null}
      </div>

      {/* Bottom: name + sub */}
      <div>
        <div style={{ fontSize: 18, fontWeight: 700, color: '#F4F0FF', lineHeight: 1.2 }}>{title}</div>
        <div style={{ fontSize: 13, color: 'rgba(255,255,255,.5)', marginTop: 4 }}>{summary}</div>
      </div>
    </button>
  )
}

/* ── Main screen ────────────────────────────────────────────────────── */
export default function Home({ onNavigate }) {
  const { phase, status } = useSystemStatus()
  const isLive = phase === 'online'
  const isPaused = status?.engine === 'paused'
  const mode = status?.mode || 'GAZE'

  const [activeProfile, setActiveProfile] = useState(0)
  const [snapOn, setSnapOn]   = useState(true)
  const [debugOn, setDebugOn] = useState(false)

  const profiles = ['Work', 'Gaming', 'Present']

  const statusColor = isLive && !isPaused
    ? 'var(--color-mint)'
    : isPaused ? 'var(--color-amber)' : 'var(--color-danger)'
  const statusLabel = isLive && !isPaused ? 'Control is live' : isPaused ? 'Paused' : 'Engine offline'

  return (
    <div style={{
      height: '100%',
      display: 'flex',
      flexDirection: 'column',
      overflow: 'hidden',
      paddingRight: 48,
      fontFamily: 'var(--font-ui)',
    }}>

      {/* ══════════════════════════════════════════════════════════════
          HEADER — 3-column grid, 72px tall
      ══════════════════════════════════════════════════════════════ */}
      <header style={{
        display: 'grid',
        gridTemplateColumns: '1fr auto 1fr',
        alignItems: 'center',
        height: 72,
        flexShrink: 0,
        paddingLeft: 24,
      }}>

        {/* Left: Logo */}
        <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
          <div style={{
            width: 34, height: 34, borderRadius: 10,
            background: 'linear-gradient(135deg, var(--color-violet), var(--color-cyan))',
            flexShrink: 0,
          }} />
          <span style={{ fontSize: 18, fontWeight: 800, color: '#F4F0FF', letterSpacing: '-.02em' }}>GestureFlow</span>
        </div>

        {/* Centre: mode switch — truly centred thanks to the 3-col grid */}
        <div style={{
          display: 'flex',
          background: 'rgba(255,255,255,.07)',
          border: '1px solid rgba(255,255,255,.1)',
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
                padding: '8px 24px',
                borderRadius: 999,
                fontSize: 14,
                fontWeight: 600,
                background: i === activeProfile
                  ? 'linear-gradient(120deg, var(--color-violet), var(--color-pink))'
                  : 'transparent',
                color: i === activeProfile ? '#fff' : 'rgba(255,255,255,.5)',
                boxShadow: i === activeProfile ? '0 2px 12px rgba(139,92,246,.4)' : 'none',
                transition: 'all 0.3s cubic-bezier(.3,1.6,.5,1)',
                cursor: 'pointer',
                border: 'none',
                fontFamily: 'inherit',
              }}
            >
              {p}
            </button>
          ))}
        </div>

        {/* Right: Engine status + Pause */}
        <div style={{ display: 'flex', alignItems: 'center', gap: 12, justifyContent: 'flex-end' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
            <span style={{ width: 7, height: 7, borderRadius: '50%', background: statusColor, flexShrink: 0 }} />
            <span style={{ fontSize: 13, fontWeight: 600, color: 'rgba(255,255,255,.7)' }}>{statusLabel}</span>
          </div>
          <button
            type="button"
            style={{
              display: 'flex', alignItems: 'center', gap: 8,
              padding: '8px 20px',
              borderRadius: 999,
              background: 'linear-gradient(120deg, var(--color-violet), var(--color-pink) 60%, var(--color-amber))',
              color: '#fff',
              fontSize: 14, fontWeight: 700,
              boxShadow: '0 4px 16px rgba(139,92,246,.35)',
              border: 'none', fontFamily: 'inherit', cursor: 'pointer',
              transition: 'transform 0.2s, filter 0.2s',
            }}
            onMouseEnter={e => e.currentTarget.style.filter = 'brightness(1.1)'}
            onMouseLeave={e => e.currentTarget.style.filter = 'brightness(1)'}
          >
            Pause
            <kbd style={{
              fontSize: 11, fontWeight: 600,
              background: 'rgba(255,255,255,.2)', borderRadius: 6, padding: '2px 6px',
              border: '1px solid rgba(255,255,255,.15)',
            }}>Ctrl+Alt+G</kbd>
          </button>
        </div>
      </header>

      {/* ══════════════════════════════════════════════════════════════
          HERO — flex:1, two equal columns
      ══════════════════════════════════════════════════════════════ */}
      <div style={{
        flex: 1,
        display: 'grid',
        gridTemplateColumns: 'minmax(0,1fr) minmax(0,1fr)',
        columnGap: 64,
        alignItems: 'center',
        paddingLeft: 24,
        minHeight: 0,
        overflow: 'hidden',
      }}>

        {/* ── Left column ──────────────────────────────────────────── */}
        <div style={{ display: 'flex', flexDirection: 'column', gap: 20, maxWidth: 580 }}>

          {/* Eyebrow */}
          <div className="stagger-child" style={{ '--i': 0 }}>
            <span style={{
              fontSize: 13, fontWeight: 700, letterSpacing: '.16em',
              textTransform: 'uppercase',
              background: 'linear-gradient(90deg, var(--color-cyan), var(--color-violet))',
              WebkitBackgroundClip: 'text', WebkitTextFillColor: 'transparent', backgroundClip: 'text',
            }}>
              GAZE + HAND CONTROL
            </span>
          </div>

          {/* Headline */}
          <div className="stagger-child" style={{ '--i': 1 }}>
            <h1 style={{
              margin: 0,
              fontSize: 'clamp(52px, 5.5vw, 80px)',
              fontWeight: 800,
              letterSpacing: '-0.03em',
              lineHeight: 0.98,
              background: 'linear-gradient(135deg, #fff 0%, #d8b4fe 45%, #ff4fa3 100%)',
              WebkitBackgroundClip: 'text', WebkitTextFillColor: 'transparent', backgroundClip: 'text',
            }}>
              Eyes aim.<br />Hand finishes.
            </h1>
          </div>

          {/* Sub-text */}
          <p className="stagger-child" style={{ '--i': 2, margin: 0, fontSize: 16, color: 'rgba(255,255,255,.55)', lineHeight: 1.5, maxWidth: 460 }}>
            Look to jump, nudge with your hand, pinch to click.
          </p>

          {/* CTA buttons */}
          <div className="stagger-child" style={{ '--i': 3, display: 'flex', gap: 12 }}>
            <button
              type="button"
              style={{
                height: 44, padding: '0 24px',
                borderRadius: 999, fontSize: 15, fontWeight: 700,
                background: 'linear-gradient(120deg, var(--color-violet), var(--color-pink))',
                color: '#fff', border: 'none', fontFamily: 'inherit', cursor: 'pointer',
                boxShadow: '0 4px 20px rgba(139,92,246,.4)',
                transition: 'transform 0.25s cubic-bezier(.3,1.6,.5,1), filter 0.2s',
              }}
              onMouseEnter={e => { e.currentTarget.style.transform = 'scale(1.04)'; e.currentTarget.style.filter = 'brightness(1.1)' }}
              onMouseLeave={e => { e.currentTarget.style.transform = 'scale(1)'; e.currentTarget.style.filter = 'brightness(1)' }}
              onMouseDown={e => e.currentTarget.style.transform = 'scale(0.97)'}
              onMouseUp={e => e.currentTarget.style.transform = 'scale(1.04)'}
            >
              Start engine
            </button>
            <button
              type="button"
              style={{
                height: 44, padding: '0 20px',
                borderRadius: 999, fontSize: 15, fontWeight: 600,
                background: 'rgba(255,255,255,.08)',
                color: 'rgba(255,255,255,.8)', border: '1px solid rgba(255,255,255,.14)',
                fontFamily: 'inherit', cursor: 'pointer',
                transition: 'all 0.25s cubic-bezier(.3,1.6,.5,1)',
              }}
              onMouseEnter={e => { e.currentTarget.style.background = 'rgba(255,255,255,.14)'; e.currentTarget.style.color = '#fff' }}
              onMouseLeave={e => { e.currentTarget.style.background = 'rgba(255,255,255,.08)'; e.currentTarget.style.color = 'rgba(255,255,255,.8)' }}
            >
              Recalibrate
            </button>
          </div>

          {/* Toggles card */}
          <div
            className="stagger-child"
            style={{
              '--i': 4,
              borderRadius: 20,
              padding: '4px 0',
              background: 'linear-gradient(145deg, rgba(255,255,255,.11), rgba(255,255,255,.04))',
              backdropFilter: 'blur(24px)',
              WebkitBackdropFilter: 'blur(24px)',
              boxShadow: 'inset 0 1px 0 rgba(255,255,255,.22), inset 0 0 0 1px rgba(255,255,255,.09)',
              maxWidth: 420,
            }}
          >
            {/* Snap row */}
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', padding: '14px 20px' }}>
              <div>
                <div style={{ fontSize: 15, fontWeight: 700, color: '#F4F0FF' }}>Snap to targets</div>
                <div style={{ fontSize: 13, color: 'rgba(255,255,255,.45)', marginTop: 2 }}>Lands on the nearest button</div>
              </div>
              <Toggle checked={snapOn} onChange={setSnapOn} variant="eyes" label="Snap to targets" />
            </div>
            {/* Divider */}
            <div style={{ height: 1, background: 'rgba(255,255,255,.07)', margin: '0 20px' }} />
            {/* Debug row */}
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', padding: '14px 20px' }}>
              <div>
                <div style={{ fontSize: 15, fontWeight: 700, color: '#F4F0FF' }}>Debug overlay</div>
                <div style={{ fontSize: 13, color: 'rgba(255,255,255,.45)', marginTop: 2 }}>Gaze dot and dwell ring</div>
              </div>
              <Toggle checked={debugOn} onChange={setDebugOn} variant="eyes" label="Debug overlay" />
            </div>
          </div>
        </div>

        {/* ── Right column ─────────────────────────────────────────── */}
        <div
          className="stagger-child"
          style={{ '--i': 2, display: 'flex', flexDirection: 'column', alignItems: 'center', gap: 28 }}
        >
          <OrbDisplay mode={mode} snapOn={snapOn} calibrated fps="720p · 30 fps" />
          <ControlPriority mode={mode} />
        </div>
      </div>

      {/* ══════════════════════════════════════════════════════════════
          MODULES section
      ══════════════════════════════════════════════════════════════ */}
      <div
        className="stagger-child"
        style={{ '--i': 5, flexShrink: 0, paddingLeft: 24, paddingBottom: 24 }}
      >
        {/* Section heading row */}
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: 16 }}>
          <span style={{ fontSize: 20, fontWeight: 700, color: '#F4F0FF' }}>Modules</span>
          <button
            type="button"
            style={{
              fontSize: 13, fontWeight: 600, color: 'var(--color-cyan)',
              background: 'none', border: 'none', fontFamily: 'inherit', cursor: 'pointer',
              opacity: 0.8, transition: 'opacity 0.2s',
            }}
            onMouseEnter={e => e.currentTarget.style.opacity = '1'}
            onMouseLeave={e => e.currentTarget.style.opacity = '0.8'}
          >
            Browse library →
          </button>
        </div>

        {/* 5-column fluid grid */}
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(5, minmax(0,1fr))', gap: 16 }}>
          <ModuleCard
            icon={Hand} title="Gestures" summary="6 gestures"
            accent="hand" enabled onToggle={() => {}}
            onClick={() => onNavigate?.('gestures')}
          />
          <ModuleCard
            icon={Eye} title="Eyes" summary="Calibrated today"
            accent="eyes" enabled onToggle={() => {}}
            onClick={() => onNavigate?.('eyes')}
          />
          <ModuleCard
            icon={Mic} title="Voice" summary="Dictate and command"
            accent="eyes" soon
          />
          <ModuleCard
            icon={Zap} title="Macros" summary="One gesture, many steps"
            accent="hand" soon
          />
          <ModuleCard
            icon={Plus} title="Add module" summary="Browse the library"
            variant="add"
          />
        </div>
      </div>
    </div>
  )
}
