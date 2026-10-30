/**
 * Orb — §7.3 signature visual + §7.4 component spec.
 *
 * Rotating conic gradient ring (10s), pulse rings (3.6s),
 * orbiting status chips (28s, counter-rotate so labels stay upright),
 * glass sphere centre with "AIMING WITH <mode>" label.
 * Mode change recolours ring in 0.6s via --mode-a/b CSS custom properties.
 */
export default function Orb({
  mode = 'GAZE',
  chips = [],     // [{ label, color }]
  size = 320,
  className = '',
}) {
  const modeMap = {
    GAZE:           { a: '#22d3ee', b: '#8b5cf6', label: 'Eyes' },
    HAND:           { a: '#ffb347', b: '#ff4fa3', label: 'Hand' },
    MOUSE_OVERRIDE: { a: '#888',    b: '#555',    label: 'Mouse' },
    PAUSED:         { a: '#555',    b: '#333',    label: 'Paused' },
  }
  const m = modeMap[mode] || modeMap.GAZE

  // Chip orbit radius — chips sit just outside the ring edge
  const orbitR = size * 0.56

  return (
    <div
      className={`relative flex items-center justify-center shrink-0 ${className}`}
      style={{ width: size, height: size, '--mode-a': m.a, '--mode-b': m.b }}
    >
      {/* Outer glow layer */}
      <div
        className="absolute rounded-full pointer-events-none"
        style={{
          inset: -12,
          background: `radial-gradient(circle, ${m.a}18 0%, transparent 70%)`,
          transition: 'background 0.6s',
        }}
      />

      {/* Spinning conic ring — 10s linear infinite */}
      <div
        className="orb-ring absolute inset-0 rounded-full"
        style={{
          background: `conic-gradient(from 0deg, var(--mode-a), var(--color-violet), var(--color-pink), var(--color-amber), var(--mode-a))`,
          animation: 'spin 10s linear infinite',
          mask: 'radial-gradient(farthest-side, transparent calc(100% - 8px), #000 calc(100% - 7px))',
          WebkitMask: 'radial-gradient(farthest-side, transparent calc(100% - 8px), #000 calc(100% - 7px))',
          filter: 'drop-shadow(0 0 16px rgba(139,92,246,.7)) drop-shadow(0 0 32px rgba(34,211,238,.3))',
          transition: '--mode-a .6s, --mode-b .6s',
        }}
      />

      {/* Pulse rings — 3.6s ease-out infinite */}
      <div className="absolute inset-0 rounded-full pointer-events-none"
        style={{ border: '1.5px solid var(--mode-a)', animation: 'ring-pulse 3.6s ease-out infinite', opacity: 0.6 }} />
      <div className="absolute inset-0 rounded-full pointer-events-none"
        style={{ border: '1.5px solid var(--color-pink)', animation: 'ring-pulse 3.6s ease-out infinite', animationDelay: '1.8s', opacity: 0.5 }} />

      {/* Glass sphere centre */}
      <div
        className="relative flex flex-col items-center justify-center rounded-full z-10"
        style={{
          width: size * 0.78,
          height: size * 0.78,
          background: `radial-gradient(circle at 38% 32%, rgba(255,255,255,.09) 0%, rgba(8,5,28,.92) 60%)`,
          boxShadow: `inset 0 2px 40px rgba(0,0,0,.5), inset 0 0 0 1px rgba(255,255,255,.06)`,
        }}
      >
        <span style={{ fontFamily: 'var(--font-ui)', fontSize: 9, letterSpacing: '.22em', color: 'rgba(255,255,255,.38)', fontWeight: 700, textTransform: 'uppercase' }}>
          AIMING WITH
        </span>
        <span
          className="font-bold mt-1"
          style={{
            fontFamily: 'var(--font-ui)',
            fontSize: size * 0.16,
            letterSpacing: '-.03em',
            background: `linear-gradient(135deg, var(--mode-a), var(--mode-b))`,
            WebkitBackgroundClip: 'text',
            WebkitTextFillColor: 'transparent',
            backgroundClip: 'text',
            transition: '--mode-a .6s, --mode-b .6s',
          }}
        >
          {m.label}
        </span>
      </div>

      {/* Orbiting chips container — rotates 360° in 28s */}
      {chips.length > 0 && (
        <div
          className="orbit-track absolute inset-0 pointer-events-none"
          style={{ animation: 'orbit 28s linear infinite' }}
        >
          {chips.map((chip, i) => {
            // Spread chips evenly around the circle
            const angleDeg = (i / chips.length) * 360 - 90
            const rad = (angleDeg * Math.PI) / 180
            // Position relative to centre of the orb (50%, 50%)
            const cx = 50 + Math.cos(rad) * 56   // 56% of the element width from centre
            const cy = 50 + Math.sin(rad) * 56
            return (
              <div
                key={chip.label}
                className="absolute"
                style={{
                  left: `${cx}%`,
                  top: `${cy}%`,
                  transform: 'translate(-50%, -50%)',
                }}
              >
                {/* Counter-rotate the chip label so text is always readable */}
                <div
                  className="rounded-full px-2.5 py-1 text-[10px] font-semibold whitespace-nowrap pointer-events-auto"
                  style={{
                    animation: 'counter 28s linear infinite',
                    background: 'rgba(255,255,255,.13)',
                    backdropFilter: 'blur(10px)',
                    WebkitBackdropFilter: 'blur(10px)',
                    border: '1px solid rgba(255,255,255,.2)',
                    color: chip.color || 'rgba(255,255,255,.85)',
                    boxShadow: '0 2px 8px rgba(0,0,0,.3)',
                  }}
                >
                  {chip.label}
                </div>
              </div>
            )
          })}
        </div>
      )}
    </div>
  )
}
