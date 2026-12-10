/** The green "verified" seal that marks trusted outlets. Drawn as SVG so it looks the same on every system (emoji do not). */
export default function VerifiedBadge({ size = 16, white = false, title }) {
  return (
    <svg className="fcx-verified" width={size} height={size} viewBox="0 0 24 24" role={title ? 'img' : undefined} aria-label={title} aria-hidden={title ? undefined : 'true'} focusable="false">
      <path
        d="M12 1.6l2.5 1.8 3.1-.1 1.2 2.9 2.9 1.2-.1 3.1 1.8 2.5-1.8 2.5.1 3.1-2.9 1.2-1.2 2.9-3.1-.1L12 22.4l-2.5-1.8-3.1.1-1.2-2.9-2.9-1.2.1-3.1L.6 11.0l1.8-2.5-.1-3.1 2.9-1.2 1.2-2.9 3.1.1z"
        fill={white ? '#fff' : 'var(--green-ok, #1fa971)'}
      />
      <path d="M7.6 12.2l3 3 5.8-6.2" fill="none" stroke={white ? 'var(--green-ok, #1fa971)' : '#fff'} strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  )
}
