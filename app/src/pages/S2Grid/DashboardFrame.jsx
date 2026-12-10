import styles from './S2Grid.module.css'

/**
 * The dashboard body shared by every data source: a collapsible, drag-resizable left rail, the centre (the map), and a collapsible right rail,
 * with the round edge toggles on the boundaries. It only lays things out; `frame` is the state from useRailFrame().
 * Same markup and classes the S2 page always had, so the S2 page looks and behaves exactly as before.
 */
export default function DashboardFrame({ frame, left, center, right }) {
  const { rails, toggleRail, leftWidth, rightWidth, resizing, bodyRef, startResize, doResize, endResize, resetWidth } = frame
  return (
    <div
      ref={bodyRef}
      className={`${styles.body} ${resizing ? styles.resizing : ''}`}
      style={{ '--s2-left-w': `${leftWidth}px`, '--s2-right-w': `${rightWidth}px` }}
    >
      <div className={`${styles.railLeft} ${rails.left ? styles.collapsed : ''}`}>{left}</div>

      {!rails.left && (
        <div
          className={styles.resizeHandle}
          role="separator"
          aria-orientation="vertical"
          aria-label="Drag to resize the filter panel (double-click to reset)"
          title="Drag to resize · double-click to reset"
          onPointerDown={e => startResize(e, 'left')}
          onPointerMove={resizing ? doResize : undefined}
          onPointerUp={endResize}
          onPointerCancel={endResize}
          onDoubleClick={() => resetWidth('left')}
        />
      )}

      <button
        type="button"
        className={`${styles.edgeToggle} ${styles.edgeToggleLeft} ${rails.left ? styles.collapsed : ''}`}
        onClick={() => toggleRail('left')}
        aria-expanded={!rails.left}
        title={rails.left ? 'Show filters' : 'Collapse filters'}
      >
        {rails.left ? '›' : '‹'}
      </button>

      <main className={styles.center}>{center}</main>

      <button
        type="button"
        className={`${styles.edgeToggle} ${styles.edgeToggleRight} ${rails.right ? styles.collapsed : ''}`}
        onClick={() => toggleRail('right')}
        aria-expanded={!rails.right}
        title={rails.right ? 'Show metrics' : 'Collapse metrics'}
      >
        {rails.right ? '‹' : '›'}
      </button>

      {!rails.right && (
        <div
          className={`${styles.resizeHandle} ${styles.resizeHandleRight}`}
          role="separator"
          aria-orientation="vertical"
          aria-label="Drag to resize the metrics panel (double-click to reset)"
          title="Drag to resize · double-click to reset"
          data-testid="resize-right"
          onPointerDown={e => startResize(e, 'right')}
          onPointerMove={resizing ? doResize : undefined}
          onPointerUp={endResize}
          onPointerCancel={endResize}
          onDoubleClick={() => resetWidth('right')}
        />
      )}

      <div className={`${styles.railRight} ${rails.right ? styles.collapsed : ''}`}>{right}</div>
    </div>
  )
}
