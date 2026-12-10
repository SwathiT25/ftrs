/** The OSM monitor's icon: a map pin (a place on OpenStreetMap) with signal arcs either side (watching it). Same 24-unit stroke style as the other icons, so it sits well in the rail and the menus. */
export default function OsmIcon({ className }: { className?: string }) {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round" className={className} aria-hidden="true" focusable="false">
      <path d="M12 21.2s-5.6-4.9-5.6-9.6a5.6 5.6 0 1 1 11.2 0c0 4.7-5.6 9.6-5.6 9.6z" />
      <circle cx="12" cy="11.4" r="2.1" />
      <path d="M19.6 6.4a9.6 9.6 0 0 1 0 10" opacity="0.75" />
      <path d="M4.4 6.4a9.6 9.6 0 0 0 0 10" opacity="0.75" />
    </svg>
  );
}
