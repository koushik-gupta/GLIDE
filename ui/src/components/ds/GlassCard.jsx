/**
 * GlassCard — Reusable frosted glass panel.
 * Subtle inner shadow highlight at top edge.
 * className and style props allow full customization per §7.2.
 */
export default function GlassCard({ children, className = '', style, onClick, ...props }) {
  return (
    <div
      className={`glass ${className}`}
      style={style}
      onClick={onClick}
      {...props}
    >
      {children}
    </div>
  )
}
