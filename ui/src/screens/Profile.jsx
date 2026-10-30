/**
 * Profile — Aurora Glass shell.
 * Matches the exact same shell pattern as Gestures / Eyes:
 *   Header (68px grid 1fr|auto|1fr) + Title row + Body grid
 * No Tailwind classes, no emojis — all inline styles + SVG icons.
 */
import { useState, useRef } from 'react'
import { useSystemStatus } from '@/lib/system-status'
import Toggle from '@/components/ds/Toggle'

/* ─── SVG icon helpers ──────────────────────────────────────────────────── */
function IconBriefcase({ size = 18, color = 'currentColor' }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke={color} strokeWidth={1.8} strokeLinecap="round" strokeLinejoin="round">
      <rect x="2" y="7" width="20" height="14" rx="2"/>
      <path d="M16 7V5a2 2 0 0 0-2-2h-4a2 2 0 0 0-2 2v2"/>
      <line x1="12" y1="12" x2="12" y2="12.01"/>
    </svg>
  )
}
function IconGamepad({ size = 18, color = 'currentColor' }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke={color} strokeWidth={1.8} strokeLinecap="round" strokeLinejoin="round">
      <rect x="2" y="6" width="20" height="12" rx="2"/>
      <line x1="8" y1="12" x2="12" y2="12"/>
      <line x1="10" y1="10" x2="10" y2="14"/>
      <circle cx="17" cy="11" r="0.5" fill={color}/>
      <circle cx="15" cy="13" r="0.5" fill={color}/>
    </svg>
  )
}
function IconPresent({ size = 18, color = 'currentColor' }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke={color} strokeWidth={1.8} strokeLinecap="round" strokeLinejoin="round">
      <rect x="2" y="3" width="20" height="13" rx="2"/>
      <path d="M8 21l4-4 4 4"/>
      <line x1="12" y1="17" x2="12" y2="21"/>
    </svg>
  )
}
function IconShield({ size = 18, color = 'currentColor' }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke={color} strokeWidth={1.8} strokeLinecap="round" strokeLinejoin="round">
      <path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/>
    </svg>
  )
}
function IconDownload({ size = 14, color = 'currentColor' }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke={color} strokeWidth={2} strokeLinecap="round" strokeLinejoin="round">
      <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/>
      <polyline points="7 10 12 15 17 10"/>
      <line x1="12" y1="15" x2="12" y2="3"/>
    </svg>
  )
}
function IconUpload({ size = 14, color = 'currentColor' }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke={color} strokeWidth={2} strokeLinecap="round" strokeLinejoin="round">
      <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/>
      <polyline points="17 8 12 3 7 8"/>
      <line x1="12" y1="3" x2="12" y2="15"/>
    </svg>
  )
}
function IconCopy({ size = 14, color = 'currentColor' }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke={color} strokeWidth={2} strokeLinecap="round" strokeLinejoin="round">
      <rect x="9" y="9" width="13" height="13" rx="2"/>
      <path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/>
    </svg>
  )
}
function IconTrash({ size = 14, color = 'currentColor' }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke={color} strokeWidth={2} strokeLinecap="round" strokeLinejoin="round">
      <polyline points="3 6 5 6 21 6"/>
      <path d="M19 6l-1 14H6L5 6"/>
      <path d="M10 11v6"/>
      <path d="M14 11v6"/>
      <path d="M9 6V4h6v2"/>
    </svg>
  )
}
function IconCheck({ size = 14, color = 'currentColor' }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke={color} strokeWidth={2.5} strokeLinecap="round" strokeLinejoin="round">
      <polyline points="20 6 9 17 4 12"/>
    </svg>
  )
}
function IconRefresh({ size = 14, color = 'currentColor' }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke={color} strokeWidth={2} strokeLinecap="round" strokeLinejoin="round">
      <polyline points="23 4 23 10 17 10"/>
      <path d="M20.49 15a9 9 0 1 1-2.12-9.36L23 10"/>
    </svg>
  )
}
function IconPlus({ size = 14, color = 'currentColor' }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke={color} strokeWidth={2.5} strokeLinecap="round"  strokeLinejoin="round">
      <line x1="12" y1="5" x2="12" y2="19"/>
      <line x1="5" y1="12" x2="19" y2="12"/>
    </svg>
  )
}

/* ─── Logo mark ─────────────────────────────────────────────────────────── */
function LogoMark() {
  return (
    <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
      <div style={{
        width: 32, height: 32, borderRadius: 10,
        background: 'linear-gradient(135deg, #8b5cf6, #22d3ee)',
        display: 'flex', alignItems: 'center', justifyContent: 'center',
        boxShadow: '0 0 16px rgba(139,92,246,.4)',
        flexShrink: 0,
      }}>
        <svg width={18} height={18} viewBox="0 0 24 24" fill="none" stroke="#fff" strokeWidth={2.2} strokeLinecap="round" strokeLinejoin="round">
          <path d="M18 11V6a3 3 0 0 0-3-3 3 3 0 0 0-3 3v5"/>
          <path d="M14 10V4a3 3 0 0 0-3-3 3 3 0 0 0-3 3v3"/>
          <path d="M10 10.5a3 3 0 0 0-3-3 3 3 0 0 0-3 3V16a8 8 0 0 0 16 0v-5"/>
        </svg>
      </div>
      <span style={{ fontSize: 16, fontWeight: 800, letterSpacing: '-0.02em', color: '#F4F0FF' }}>
        GestureFlow
      </span>
    </div>
  )
}

/* ─── Data ───────────────────────────────────────────────────────────────── */
const PROFILES = [
  {
    id: 'Work',
    Icon: IconBriefcase,
    desc: 'Balanced sensitivity, snap on',
    accent: '#8b5cf6',
    grad: 'linear-gradient(135deg,rgba(139,92,246,.22),rgba(34,211,238,.10))',
  },
  {
    id: 'Gaming',
    Icon: IconGamepad,
    desc: 'Faster hand, high speed, snap off',
    accent: '#ff4fa3',
    grad: 'linear-gradient(135deg,rgba(255,79,163,.22),rgba(251,191,36,.10))',
  },
  {
    id: 'Present',
    Icon: IconPresent,
    desc: 'Gaze-only, conservative moves',
    accent: '#22d3ee',
    grad: 'linear-gradient(135deg,rgba(34,211,238,.22),rgba(52,211,153,.10))',
  },
]

const DIFF_DATA = {
  Work: [
    { label: 'Click sensitivity',  base: '0.30', val: '0.28', key: 'gestures.pinch_ratio' },
    { label: 'Hand speed',         base: '1.0×',  val: '1.4×', key: 'gestures.hand_speed'  },
    { label: 'Snap to targets',    base: 'On',    val: 'On',   key: 'eyes.snap'            },
    { label: 'Hold to confirm',    base: '90 ms', val: '75 ms',key: 'gestures.hold_ms'     },
  ],
  Gaming: [
    { label: 'Click sensitivity',  base: '0.30', val: '0.25', key: 'gestures.pinch_ratio' },
    { label: 'Hand speed',         base: '1.0×',  val: '2.0×', key: 'gestures.hand_speed'  },
    { label: 'Snap to targets',    base: 'On',    val: 'Off',  key: 'eyes.snap'            },
    { label: 'Hold to confirm',    base: '90 ms', val: '50 ms',key: 'gestures.hold_ms'     },
  ],
  Present: [
    { label: 'Click sensitivity',  base: '0.30', val: '0.35', key: 'gestures.pinch_ratio' },
    { label: 'Hand speed',         base: '1.0×',  val: '0.8×', key: 'gestures.hand_speed'  },
    { label: 'Snap to targets',    base: 'On',    val: 'On',   key: 'eyes.snap'            },
    { label: 'Hold to confirm',    base: '90 ms', val: '110 ms',key:'gestures.hold_ms'     },
  ],
}

const SYSTEM_SETTINGS = [
  { key: 'autoload',   label: 'Auto-load on login',   sub: 'Start GestureFlow with Windows', def: true  },
  { key: 'overlay',    label: 'Status overlay',        sub: 'Floating badge shows active mode',def: true  },
  { key: 'telemetry',  label: 'Anonymous telemetry',   sub: 'Help improve gesture accuracy',   def: false },
  { key: 'updates',    label: 'Auto-update',           sub: 'Download updates automatically',  def: true  },
]

/* ─── Mini animated ring gauge (calibration) ────────────────────────────── */
function CalibrationRing({ score = 94, label = 'Excellent' }) {
  const R = 30, C = 2 * Math.PI * R
  const arc = C * 0.75
  const filled = arc * (score / 100)
  return (
    <svg viewBox="0 0 76 76" width={76} height={76} style={{ flexShrink: 0 }}>
      <defs>
        <linearGradient id="cal-grad" x1="0%" y1="0%" x2="100%" y2="100%">
          <stop offset="0%" stopColor="#22d3ee"/>
          <stop offset="100%" stopColor="#34d399"/>
        </linearGradient>
      </defs>
      <circle cx={38} cy={38} r={R} fill="none" stroke="rgba(255,255,255,.08)"
        strokeWidth={7} strokeDasharray={`${arc} ${C}`}
        strokeLinecap="round" transform="rotate(135 38 38)"/>
      <circle cx={38} cy={38} r={R} fill="none" stroke="url(#cal-grad)"
        strokeWidth={7} strokeDasharray={`${filled} ${C}`}
        strokeLinecap="round" transform="rotate(135 38 38)"
        style={{ filter: 'drop-shadow(0 0 5px rgba(34,211,238,.6))' }}/>
      <text x={38} y={35} textAnchor="middle" fill="#F4F0FF"
        fontSize={14} fontWeight={800} fontFamily="monospace">{score}</text>
      <text x={38} y={48} textAnchor="middle" fill="rgba(255,255,255,.4)"
        fontSize={7} fontWeight={600}>px error</text>
    </svg>
  )
}

/* ─── Profile card button ────────────────────────────────────────────────── */
function ProfileCard({ profile, isActive, onClick }) {
  const { id, Icon, desc, accent, grad } = profile
  return (
    <button
      type="button"
      onClick={onClick}
      style={{
        display: 'flex',
        alignItems: 'center',
        gap: 14,
        padding: '16px 18px',
        borderRadius: 18,
        background: isActive ? grad : 'rgba(255,255,255,.04)',
        boxShadow: isActive
          ? `inset 0 0 0 1px ${accent}55, 0 0 20px ${accent}22`
          : 'inset 0 0 0 1px rgba(255,255,255,.07)',
        border: 'none',
        cursor: 'pointer',
        textAlign: 'left',
        width: '100%',
        transform: isActive ? 'scale(1.015)' : 'scale(1)',
        transition: 'all 0.3s cubic-bezier(0.2,0.8,0.2,1)',
        fontFamily: 'inherit',
      }}
    >
      {/* Icon circle */}
      <div style={{
        width: 38, height: 38,
        borderRadius: '50%',
        background: isActive
          ? `linear-gradient(135deg, ${accent}, ${accent}88)`
          : 'rgba(255,255,255,.09)',
        display: 'flex', alignItems: 'center', justifyContent: 'center',
        flexShrink: 0,
        boxShadow: isActive ? `0 0 12px ${accent}66` : 'none',
        transition: 'all 0.3s',
      }}>
        {isActive
          ? <IconCheck size={16} color="#fff"/>
          : <Icon size={17} color="rgba(255,255,255,.6)"/>
        }
      </div>

      {/* Text */}
      <div style={{ flex: 1, minWidth: 0 }}>
        <div style={{ fontSize: 14, fontWeight: 700, color: '#F4F0FF', letterSpacing: '-0.01em' }}>
          {id}
        </div>
        <div style={{ fontSize: 12, color: 'rgba(255,255,255,.45)', marginTop: 2, lineHeight: 1.35 }}>
          {desc}
        </div>
      </div>

      {/* Active badge */}
      {isActive && (
        <div style={{
          padding: '3px 10px',
          borderRadius: 999,
          background: `${accent}26`,
          border: `1px solid ${accent}55`,
          fontSize: 11,
          fontWeight: 700,
          color: accent,
          flexShrink: 0,
          letterSpacing: '.04em',
        }}>
          Active
        </div>
      )}
    </button>
  )
}

/* ─── Ghost action button ────────────────────────────────────────────────── */
function GhostBtn({ onClick, children }) {
  const ref = useRef(null)
  return (
    <button
      ref={ref}
      type="button"
      onClick={onClick}
      style={{
        display: 'inline-flex', alignItems: 'center', gap: 6,
        padding: '7px 14px', borderRadius: 999,
        background: 'rgba(255,255,255,.06)',
        border: '1px solid rgba(255,255,255,.10)',
        color: 'rgba(255,255,255,.7)',
        fontSize: 12, fontWeight: 600,
        cursor: 'pointer', fontFamily: 'inherit',
        transition: 'all .2s',
      }}
      onMouseEnter={e => {
        e.currentTarget.style.background = 'rgba(255,255,255,.11)'
        e.currentTarget.style.color = '#fff'
      }}
      onMouseLeave={e => {
        e.currentTarget.style.background = 'rgba(255,255,255,.06)'
        e.currentTarget.style.color = 'rgba(255,255,255,.7)'
      }}
    >
      {children}
    </button>
  )
}

/* ─── Glass card wrapper ─────────────────────────────────────────────────── */
function Card({ children, style = {} }) {
  return (
    <div style={{
      borderRadius: 20,
      background: 'rgba(255,255,255,.05)',
      backdropFilter: 'blur(24px)',
      WebkitBackdropFilter: 'blur(24px)',
      boxShadow: 'inset 0 1px 0 rgba(255,255,255,.14), inset 0 0 0 1px rgba(255,255,255,.07)',
      padding: '20px 22px',
      ...style,
    }}>
      {children}
    </div>
  )
}
function CardLabel({ children }) {
  return (
    <div style={{
      fontSize: 11, fontWeight: 700, letterSpacing: '.14em',
      textTransform: 'uppercase', color: 'rgba(255,255,255,.38)',
      marginBottom: 14,
    }}>
      {children}
    </div>
  )
}

/* ══════════════════════════════════════════════════════════════════
   MAIN SCREEN
══════════════════════════════════════════════════════════════════ */
export default function Profile() {
  const { status } = useSystemStatus()
  const [active, setActive] = useState('Work')
  const [settings, setSettings] = useState(() =>
    Object.fromEntries(SYSTEM_SETTINGS.map(s => [s.key, s.def]))
  )
  const [activeProfile, setActiveProfile] = useState(1) // header pill index

  const profiles = ['Work', 'Gaming', 'Present']
  const statusColor = status?.phase === 'online' ? 'var(--color-mint)' : 'var(--color-amber)'
  const statusLabel = status?.phase === 'online' ? 'Online' : 'Offline'

  const diffRows = DIFF_DATA[active] || DIFF_DATA.Work
  const accent = PROFILES.find(p => p.id === active)?.accent ?? '#8b5cf6'

  return (
    <div style={{
      display: 'flex',
      flexDirection: 'column',
      height: '100%',
      width: '100%',
      overflowY: 'auto',
      paddingRight: 40,
      boxSizing: 'border-box',
    }}>

      {/* ══════════════════════════ HEADER ══════════════════════════ */}
      <header style={{
        display: 'grid',
        gridTemplateColumns: '1fr auto 1fr',
        alignItems: 'center',
        height: 68,
        paddingLeft: 16,
        paddingRight: 0,
        flexShrink: 0,
        borderBottom: '1px solid rgba(255,255,255,.05)',
      }}>

        {/* Left: logo */}
        <LogoMark />

        {/* Centre: profile switcher pill */}
        <div style={{
          display: 'flex',
          background: 'rgba(255,255,255,.07)',
          border: '1px solid rgba(255,255,255,.10)',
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
                color: i === activeProfile ? '#fff' : 'rgba(255,255,255,.5)',
                boxShadow: i === activeProfile ? '0 2px 12px rgba(139,92,246,.4)' : 'none',
                transition: 'all 0.3s cubic-bezier(0.2,0.8,0.2,1)',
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
            <span style={{ fontSize: 13, fontWeight: 600, color: 'rgba(255,255,255,.7)' }}>{statusLabel}</span>
          </div>
          <button
            type="button"
            style={{
              display: 'flex', alignItems: 'center', gap: 8,
              padding: '7px 18px', borderRadius: 999,
              background: 'linear-gradient(120deg, var(--color-violet), var(--color-pink) 60%, var(--color-amber))',
              color: '#fff', fontSize: 13, fontWeight: 700,
              boxShadow: '0 4px 16px rgba(139,92,246,.35)',
              border: 'none', fontFamily: 'inherit', cursor: 'pointer',
              transition: 'transform .2s, filter .2s',
            }}
            onMouseEnter={e => e.currentTarget.style.filter = 'brightness(1.1)'}
            onMouseLeave={e => e.currentTarget.style.filter = 'brightness(1)'}
          >
            Pause
            <kbd style={{
              fontSize: 11, fontWeight: 600,
              background: 'rgba(255,255,255,.2)', borderRadius: 6,
              padding: '2px 6px', border: '1px solid rgba(255,255,255,.15)',
            }}>
              Ctrl+Alt+G
            </kbd>
          </button>
        </div>
      </header>

      {/* ══════════════════════════ TITLE ROW ══════════════════════════ */}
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
            Profiles
          </h1>
          <p style={{ margin: '6px 0 0', fontSize: 15, color: 'rgba(255,255,255,.45)', lineHeight: 1.3 }}>
            Switch presets, compare settings, import and export.
          </p>
        </div>

        {/* New profile button */}
        <button
          type="button"
          style={{
            display: 'flex', alignItems: 'center', gap: 7,
            padding: '8px 18px', borderRadius: 999,
            background: 'rgba(255,255,255,.06)',
            border: '1px solid rgba(255,255,255,.12)',
            color: 'rgba(255,255,255,.7)',
            fontSize: 13, fontWeight: 600,
            cursor: 'pointer', fontFamily: 'inherit',
            transition: 'all .2s',
          }}
          onMouseEnter={e => {
            e.currentTarget.style.background = 'rgba(255,255,255,.12)'
            e.currentTarget.style.color = '#fff'
          }}
          onMouseLeave={e => {
            e.currentTarget.style.background = 'rgba(255,255,255,.06)'
            e.currentTarget.style.color = 'rgba(255,255,255,.7)'
          }}
        >
          <IconPlus size={13} color="currentColor"/> New profile
        </button>
      </div>

      {/* ══════════════════════════ BODY GRID ══════════════════════════ */}
      <div style={{
        flex: 1,
        display: 'grid',
        gridTemplateColumns: 'minmax(0, 5fr) minmax(0, 7fr)',
        columnGap: 28,
        paddingLeft: 16,
        paddingBottom: 32,
        alignContent: 'start',
        gap: 28,
      }}>

        {/* ── LEFT COLUMN ─────────────────────────────────────────── */}
        <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>

          {/* Profile selection list */}
          <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
            {PROFILES.map(p => (
              <ProfileCard
                key={p.id}
                profile={p}
                isActive={active === p.id}
                onClick={() => setActive(p.id)}
              />
            ))}
          </div>

          {/* Action row */}
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, paddingTop: 4 }}>
            <GhostBtn><IconCopy size={13}/> Duplicate</GhostBtn>
            <GhostBtn><IconDownload size={13}/> Export</GhostBtn>
            <GhostBtn><IconUpload size={13}/> Import</GhostBtn>
            <GhostBtn><IconTrash size={13} color="#f87171"/>
              <span style={{ color: '#f87171' }}>Delete</span>
            </GhostBtn>
          </div>

          {/* System settings card */}
          <Card>
            <CardLabel>System</CardLabel>
            <div style={{ display: 'flex', flexDirection: 'column', gap: 0 }}>
              {SYSTEM_SETTINGS.map((s, i) => (
                <div key={s.key}>
                  {i > 0 && <div style={{ height: 1, background: 'rgba(255,255,255,.06)', margin: '8px 0' }}/>}
                  <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 12 }}>
                    <div>
                      <div style={{ fontSize: 13, fontWeight: 600, color: '#F4F0FF' }}>{s.label}</div>
                      <div style={{ fontSize: 11, color: 'rgba(255,255,255,.4)', marginTop: 2 }}>{s.sub}</div>
                    </div>
                    <Toggle
                      checked={settings[s.key]}
                      onChange={v => setSettings(prev => ({ ...prev, [s.key]: v }))}
                      label={s.label}
                    />
                  </div>
                </div>
              ))}
            </div>
          </Card>
        </div>

        {/* ── RIGHT COLUMN ────────────────────────────────────────── */}
        <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>

          {/* Diff vs default card */}
          <Card>
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: 16 }}>
              <div>
                <CardLabel style={{ marginBottom: 0 }}>Changes vs default</CardLabel>
                <div style={{
                  display: 'inline-flex', alignItems: 'center', gap: 6, marginTop: 4,
                  padding: '3px 10px', borderRadius: 999,
                  background: `${accent}18`, border: `1px solid ${accent}44`,
                }}>
                  <div style={{ width: 6, height: 6, borderRadius: '50%', background: accent, boxShadow: `0 0 6px ${accent}` }}/>
                  <span style={{ fontSize: 12, fontWeight: 700, color: accent }}>{active}</span>
                </div>
              </div>
              <GhostBtn><IconRefresh size={12}/> Reset</GhostBtn>
            </div>
            <div style={{ display: 'flex', flexDirection: 'column', gap: 0 }}>
              {diffRows.map((d, i) => {
                const changed = d.base !== d.val
                return (
                  <div key={d.key}>
                    {i > 0 && <div style={{ height: 1, background: 'rgba(255,255,255,.05)' }}/>}
                    <div style={{
                      display: 'flex', alignItems: 'center', justifyContent: 'space-between',
                      padding: '10px 0',
                    }}>
                      <span style={{ fontSize: 13, color: 'rgba(255,255,255,.7)', fontWeight: 500 }}>{d.label}</span>
                      <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
                        <span style={{ fontFamily: 'monospace', fontSize: 12, color: 'rgba(255,255,255,.28)' }}>{d.base}</span>
                        <span style={{ color: 'rgba(255,255,255,.2)', fontSize: 12 }}>→</span>
                        <span style={{
                          fontFamily: 'monospace', fontSize: 12, fontWeight: 700,
                          color: changed ? accent : 'rgba(255,255,255,.5)',
                          transition: 'color .3s',
                        }}>{d.val}</span>
                        {changed && (
                          <div style={{
                            width: 5, height: 5, borderRadius: '50%',
                            background: accent, boxShadow: `0 0 6px ${accent}`,
                          }}/>
                        )}
                      </div>
                    </div>
                  </div>
                )
              })}
            </div>
          </Card>

          {/* Calibration card */}
          <Card>
            <CardLabel>Calibration</CardLabel>
            <div style={{ display: 'flex', alignItems: 'center', gap: 16, marginBottom: 16 }}>
              <CalibrationRing score={94} label="Excellent"/>
              <div>
                <div style={{ fontSize: 18, fontWeight: 800, color: '#34d399', letterSpacing: '-0.02em' }}>
                  Excellent
                </div>
                <div style={{ fontSize: 13, color: '#F4F0FF', fontWeight: 600, marginTop: 4 }}>
                  Last calibrated: today
                </div>
                <div style={{ fontSize: 11, color: 'rgba(255,255,255,.4)', marginTop: 3 }}>
                  Median error 94 px · 9 reference points
                </div>
              </div>
              <div style={{ marginLeft: 'auto', flexShrink: 0 }}>
                <div style={{
                  padding: '4px 12px', borderRadius: 999,
                  background: 'rgba(52,211,153,.15)', border: '1px solid rgba(52,211,153,.35)',
                  fontSize: 12, fontWeight: 700, color: '#34d399',
                }}>
                  Good
                </div>
              </div>
            </div>
            {/* Zone bars */}
            {[
              { label: 'Centre zone',   px: 62,  color: '#22d3ee' },
              { label: 'Edge zones',    px: 89,  color: '#8b5cf6' },
              { label: 'Corner zones',  px: 118, color: '#fb923c' },
            ].map(z => (
              <div key={z.label} style={{ marginBottom: 8 }}>
                <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: 5 }}>
                  <span style={{ fontSize: 11, color: 'rgba(255,255,255,.5)', fontWeight: 600 }}>{z.label}</span>
                  <span style={{ fontFamily: 'monospace', fontSize: 11, fontWeight: 700, color: z.color }}>{z.px}px</span>
                </div>
                <div style={{ height: 4, borderRadius: 999, background: 'rgba(255,255,255,.08)', overflow: 'hidden' }}>
                  <div style={{
                    height: '100%', borderRadius: 999, background: z.color,
                    width: `${(z.px / 140) * 100}%`,
                    boxShadow: `0 0 6px ${z.color}88`,
                  }}/>
                </div>
              </div>
            ))}
            {/* Actions */}
            <div style={{ display: 'flex', gap: 10, marginTop: 14 }}>
              <GhostBtn><IconRefresh size={12}/> Re-centre</GhostBtn>
              <button
                type="button"
                style={{
                  flex: 1, padding: '9px 0', borderRadius: 12,
                  background: 'linear-gradient(120deg, var(--color-cyan), var(--color-violet))',
                  color: '#fff', fontSize: 13, fontWeight: 700,
                  border: 'none', fontFamily: 'inherit', cursor: 'pointer',
                  boxShadow: '0 4px 16px rgba(34,211,238,.25)',
                  transition: 'filter .2s, transform .2s',
                }}
                onMouseEnter={e => { e.currentTarget.style.filter = 'brightness(1.1)'; e.currentTarget.style.transform = 'translateY(-1px)' }}
                onMouseLeave={e => { e.currentTarget.style.filter = 'brightness(1)'; e.currentTarget.style.transform = 'translateY(0)' }}
              >
                Recalibrate
              </button>
            </div>
          </Card>

          {/* Device info card */}
          <Card>
            <CardLabel>Device</CardLabel>
            <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '12px 24px' }}>
              {[
                { label: 'Camera',          val: '720p / 30 fps' },
                { label: 'Engine version',  val: 'v1.0.0',       mono: true },
                { label: 'Active profile',  val: active },
                { label: 'Active modules',  val: '2 of 5' },
                { label: 'Platform',        val: 'Windows 11' },
                { label: 'Latency',         val: '14 ms',        mono: true },
              ].map(item => (
                <div key={item.label}>
                  <div style={{ fontSize: 11, color: 'rgba(255,255,255,.38)', fontWeight: 600, marginBottom: 3 }}>
                    {item.label}
                  </div>
                  <div style={{
                    fontSize: 13, color: '#F4F0FF', fontWeight: 600,
                    fontFamily: item.mono ? 'monospace' : 'inherit',
                  }}>
                    {item.val}
                  </div>
                </div>
              ))}
            </div>
          </Card>

          {/* Version / about strip */}
          <div style={{
            display: 'flex', alignItems: 'center', justifyContent: 'space-between',
            padding: '12px 16px', borderRadius: 14,
            background: 'rgba(255,255,255,.03)',
            border: '1px solid rgba(255,255,255,.06)',
          }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
              <div style={{
                width: 28, height: 28, borderRadius: 8,
                background: 'linear-gradient(135deg, #8b5cf6, #22d3ee)',
                display: 'flex', alignItems: 'center', justifyContent: 'center',
              }}>
                <IconShield size={14} color="#fff"/>
              </div>
              <div>
                <div style={{ fontSize: 13, fontWeight: 700, color: '#F4F0FF' }}>GestureFlow v1.0.0</div>
                <div style={{ fontSize: 11, color: 'rgba(255,255,255,.35)', marginTop: 1 }}>
                  Build 2026.10.25 · All systems green
                </div>
              </div>
            </div>
            <GhostBtn><IconDownload size={12}/> Check update</GhostBtn>
          </div>

        </div>
      </div>
    </div>
  )
}
