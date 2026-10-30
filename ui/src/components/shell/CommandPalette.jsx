/**
 * CommandPalette — Global Ctrl+K search overlay.
 *
 * Groups: Jump To (modules), Actions (recalibrate, re-center, pause),
 * Profiles (switch). Renders as a centred 660px frosted glass panel.
 */
import { useState, useEffect, useRef, useMemo } from 'react'
import { Search, Hand, Eye, RotateCcw, Home, PauseCircle, Gamepad2 } from 'lucide-react'
import { score } from '@/lib/search'
import Chip from '@/components/ds/Chip'

const ENTRIES = [
  // Jump To
  { id: 'nav-gestures', group: 'JUMP TO',  icon: Hand,        title: 'Gestures',         subtitle: '6 gestures, 3 dials',              keys: 'G', action: 'nav', target: 'gestures' },
  { id: 'nav-eyes',     group: 'JUMP TO',  icon: Eye,         title: 'Eyes',             subtitle: 'Calibration, dwell, snap',          keys: 'E', action: 'nav', target: 'eyes' },
  // Actions
  { id: 'act-recal',    group: 'ACTIONS',   icon: RotateCcw,   title: 'Recalibrate eyes', subtitle: 'Starts the 9-point routine',        keys: 'R', action: 'action', name: 'calibrate.start' },
  { id: 'act-recenter', group: 'ACTIONS',   icon: Home,        title: 'Re-center gaze',   subtitle: 'Look at the screen centre',         keys: 'C', action: 'action', name: 'recenter' },
  { id: 'act-pause',    group: 'ACTIONS',   icon: PauseCircle, title: 'Pause control',    subtitle: 'Releases every button',             keys: 'Ctrl Alt G', action: 'action', name: 'pause' },
  // Profiles
  { id: 'prof-gaming',  group: 'PROFILES',  icon: Gamepad2,    title: 'Switch to Gaming', subtitle: 'Faster hand, snap off',             keys: 'Enter', action: 'profile', name: 'Gaming' },
]

export default function CommandPalette({ open, onClose, onNavigate }) {
  const [query, setQuery] = useState('')
  const [selectedIdx, setSelectedIdx] = useState(0)
  const inputRef = useRef(null)

  // Reset on open
  useEffect(() => {
    if (open) {
      setQuery('')
      setSelectedIdx(0)
      setTimeout(() => inputRef.current?.focus(), 50)
    }
  }, [open])

  // Filter & score entries
  const filtered = useMemo(() => {
    if (!query) return ENTRIES
    return ENTRIES
      .map(e => ({ ...e, score: score(query, `${e.title} ${e.subtitle} ${e.group}`) }))
      .filter(e => e.score > 0)
      .sort((a, b) => b.score - a.score)
  }, [query])

  // Group entries
  const groups = useMemo(() => {
    const g = {}
    filtered.forEach(e => {
      if (!g[e.group]) g[e.group] = []
      g[e.group].push(e)
    })
    return g
  }, [filtered])

  // Flatten for keyboard navigation
  const flatList = useMemo(() => {
    const list = []
    Object.values(groups).forEach(arr => list.push(...arr))
    return list
  }, [groups])

  // Keyboard handling
  useEffect(() => {
    if (!open) return
    const handler = (e) => {
      if (e.key === 'Escape') { onClose(); return }
      if (e.key === 'ArrowDown') { e.preventDefault(); setSelectedIdx(i => Math.min(i + 1, flatList.length - 1)); return }
      if (e.key === 'ArrowUp') { e.preventDefault(); setSelectedIdx(i => Math.max(i - 1, 0)); return }
      if (e.key === 'Enter' && flatList[selectedIdx]) {
        const entry = flatList[selectedIdx]
        if (entry.action === 'nav') {
          onNavigate?.(entry.target)
          onClose()
        }
        // Other actions would fire here
        return
      }
    }
    window.addEventListener('keydown', handler)
    return () => window.removeEventListener('keydown', handler)
  }, [open, selectedIdx, flatList, onClose, onNavigate])

  if (!open) return null

  let flatIdx = 0

  return (
    <div
      className="fixed inset-0 z-[100] flex items-start justify-center pt-[15vh]"
      onClick={onClose}
    >
      {/* Backdrop overlay */}
      <div className="absolute inset-0 bg-black/40 backdrop-blur-sm" />

      {/* Palette panel */}
      <div
        className="relative w-full max-w-[660px] rounded-[var(--radius-xl)] overflow-hidden"
        style={{
          background: 'linear-gradient(145deg, rgba(255,255,255,0.14), rgba(255,255,255,0.04))',
          backdropFilter: 'blur(40px) saturate(180%)',
          WebkitBackdropFilter: 'blur(40px) saturate(180%)',
          boxShadow: 'inset 0 1px 0 rgba(255,255,255,0.35), inset 0 0 0 1px rgba(255,255,255,0.1), 0 40px 100px rgba(6,2,30,0.6)',
          animation: 'palette-in 0.18s ease-out',
        }}
        onClick={(e) => e.stopPropagation()}
      >
        {/* Search input */}
        <div className="flex items-center gap-3 px-5 py-4 border-b border-white/[0.08]">
          <Search size={20} className="text-white/40 shrink-0" />
          <input
            ref={inputRef}
            type="text"
            value={query}
            onChange={(e) => { setQuery(e.target.value); setSelectedIdx(0) }}
            placeholder="Type a setting, module or action"
            className="flex-1 bg-transparent text-white text-lg font-medium placeholder:text-white/30 outline-none"
            style={{ fontFamily: 'var(--font-ui)' }}
          />
        </div>

        {/* Results */}
        <div className="max-h-[400px] overflow-y-auto py-2">
          {Object.entries(groups).map(([groupName, entries]) => (
            <div key={groupName}>
              <div className="px-5 pt-3 pb-1.5">
                <span className="caption text-white/35 text-[10px]">{groupName}</span>
              </div>
              {entries.map((entry) => {
                const Icon = entry.icon
                const thisIdx = flatIdx++
                const isSelected = thisIdx === selectedIdx

                return (
                  <button
                    key={entry.id}
                    type="button"
                    className={`w-full flex items-center gap-3 px-5 py-2.5 text-left transition-colors duration-100 ${
                      isSelected ? 'bg-white/[0.08]' : 'hover:bg-white/[0.04]'
                    }`}
                    onMouseEnter={() => setSelectedIdx(thisIdx)}
                    onClick={() => {
                      if (entry.action === 'nav') {
                        onNavigate?.(entry.target)
                        onClose()
                      }
                    }}
                  >
                    {/* Icon bubble */}
                    <div
                      className="flex h-9 w-9 shrink-0 items-center justify-center rounded-full"
                      style={{
                        background: entry.group === 'JUMP TO'
                          ? entry.target === 'eyes'
                            ? 'linear-gradient(135deg, var(--color-cyan), var(--color-violet))'
                            : 'linear-gradient(135deg, var(--color-amber), var(--color-pink))'
                          : entry.group === 'PROFILES'
                            ? 'linear-gradient(135deg, var(--color-violet), var(--color-pink))'
                            : 'linear-gradient(135deg, var(--color-pink), var(--color-amber))',
                      }}
                    >
                      <Icon size={16} className="text-white" />
                    </div>

                    {/* Text */}
                    <div className="flex-1 min-w-0">
                      <span className="text-sm font-semibold text-white block">{entry.title}</span>
                      <span className="text-[11px] text-white/40 block">{entry.subtitle}</span>
                    </div>

                    {/* Keyboard shortcut */}
                    {entry.keys && (
                      <Chip variant="key">{entry.keys}</Chip>
                    )}
                  </button>
                )
              })}
            </div>
          ))}

          {filtered.length === 0 && (
            <div className="px-5 py-8 text-center text-white/30 text-sm">
              No results for "{query}"
            </div>
          )}
        </div>

        {/* Footer hints */}
        <div className="flex items-center justify-between px-5 py-2.5 border-t border-white/[0.06] text-[11px] text-white/30">
          <div className="flex items-center gap-4">
            <span className="flex items-center gap-1.5">
              <Chip variant="key">↑↓</Chip> move
            </span>
            <span className="flex items-center gap-1.5">
              <Chip variant="key">Enter</Chip> open
            </span>
            <span className="flex items-center gap-1.5">
              <Chip variant="key">Esc</Chip> close
            </span>
          </div>
          <span>Every module adds its settings here</span>
        </div>
      </div>
    </div>
  )
}
