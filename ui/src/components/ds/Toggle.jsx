/**
 * Toggle — §7.2 soft-embossed switch, §9 row 3: knob springs 0.4s, track floods.
 */
export default function Toggle({ checked, onChange, disabled = false, label, variant = 'eyes', className = '' }) {
  const g = { eyes: ['var(--color-cyan)','var(--color-violet)'], hand: ['var(--color-amber)','var(--color-pink)'] }
  const [a, b] = g[variant] || g.eyes

  return (
    <button
      type="button" role="switch" aria-checked={checked} aria-label={label} disabled={disabled}
      onClick={() => !disabled && onChange(!checked)}
      className={`relative inline-flex h-[30px] w-[54px] shrink-0 cursor-pointer items-center rounded-full focus:outline-none focus-visible:ring-2 focus-visible:ring-white ${disabled ? 'opacity-40 cursor-not-allowed' : ''} ${className}`}
      style={{
        background: checked ? `linear-gradient(90deg, ${a}, ${b})` : 'rgba(6,3,24,.55)',
        boxShadow: checked
          ? `inset 0 2px 6px rgba(0,0,0,.25), 0 0 20px ${a}`
          : 'inset 0 2px 7px rgba(0,0,0,.65), 0 1px 0 rgba(255,255,255,.14)',
        transition: 'background .3s, box-shadow .3s',
      }}
    >
      <span
        className="inline-block h-6 w-6 rounded-full"
        style={{
          transform: checked ? 'translateX(27px)' : 'translateX(3px)',
          background: 'linear-gradient(145deg, #fff, #cdc3ee)',
          boxShadow: '0 4px 10px rgba(0,0,0,.45)',
          transition: 'transform .4s var(--ease-spring)',
        }}
      />
    </button>
  )
}
