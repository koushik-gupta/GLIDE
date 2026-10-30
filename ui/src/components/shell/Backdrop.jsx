/**
 * Backdrop — Aurora blobs behind all content.
 * Four blurred brand-colour circles drift gently (drift 18s alternate).
 * The glass panels sit on top, aurora is always visible but subtle.
 */
export default function Backdrop() {
  return (
    <div aria-hidden="true" className="pointer-events-none fixed inset-0 z-0 overflow-hidden">
      {/* Deep void base */}
      <div className="absolute inset-0" style={{ background: '#08051c' }} />

      {/* Violet blob — top left */}
      <div
        className="blob"
        style={{
          width: 500, height: 500,
          left: -140, top: -120,
          background: 'var(--color-violet)',
          animationDuration: '18s',
        }}
      />

      {/* Pink blob — top right */}
      <div
        className="blob"
        style={{
          width: 460, height: 460,
          right: -100, top: 40,
          background: 'var(--color-pink)',
          animationDelay: '-5s',
          animationDuration: '22s',
        }}
      />

      {/* Cyan blob — bottom left-centre */}
      <div
        className="blob"
        style={{
          width: 420, height: 420,
          left: 200, bottom: -200,
          background: 'var(--color-cyan)',
          animationDelay: '-9s',
          animationDuration: '20s',
        }}
      />

      {/* Amber blob — bottom right, more subtle */}
      <div
        className="blob"
        style={{
          width: 260, height: 260,
          right: 160, bottom: 30,
          background: 'var(--color-amber)',
          opacity: 0.5,
          animationDelay: '-14s',
          animationDuration: '24s',
        }}
      />

      {/* Subtle overall dark overlay to deepen the void */}
      <div
        className="absolute inset-0"
        style={{ background: 'radial-gradient(ellipse at 50% 50%, transparent 40%, rgba(8,5,28,.65) 100%)' }}
      />
    </div>
  )
}
