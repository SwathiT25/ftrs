import { useEffect, useId, useRef, useState } from 'react'
import { isAbort } from './api'
import { kindLabel, placeContext } from './lib/placeSearch'
import styles from './ValidationDrawer.module.css'

const MIN_CHARS = 2
const DEBOUNCE_MS = 220

/**
 * A text field that suggests places as you type (a combobox). Pick a suggestion to fill the form; keep typing and
 * whatever you typed is used as it is. `search(query, signal)` -> Promise<place[]> (the validation API);
 * `onText` fires on every keystroke, `onPick` when a suggestion is chosen.
 */
export default function PlaceSearch({ label, hint, value, onText, onPick, search, placeholder, testId }) {
  const uid = useId()
  const listId = `${uid}-list`
  const [items, setItems] = useState([])
  const [state, setState] = useState('idle')         // idle | loading | done | error
  const [open, setOpen] = useState(false)
  const [active, setActive] = useState(-1)
  const timer = useRef(null)
  const abort = useRef(null)
  const query = String(value || '').trim()

  useEffect(() => () => { window.clearTimeout(timer.current); abort.current?.abort() }, [])

  const run = text => {
    window.clearTimeout(timer.current)
    abort.current?.abort()
    if (text.trim().length < MIN_CHARS) { setItems([]); setState('idle'); setOpen(false); return }
    setState('loading')
    setOpen(true)
    timer.current = window.setTimeout(async () => {
      const ctl = new AbortController()
      abort.current = ctl
      try {
        const found = await search(text.trim(), ctl.signal)
        if (ctl.signal.aborted) return
        setItems(found || [])
        setActive(found?.length ? 0 : -1)
        setState('done')
      } catch (err) {
        if (isAbort(err) || ctl.signal.aborted) return
        setItems([])
        setState('error')
      }
    }, DEBOUNCE_MS)
  }

  const pick = p => {
    setOpen(false)
    setItems([])
    setState('idle')
    onPick(p)
  }

  const onKeyDown = e => {
    if (e.key === 'ArrowDown' && items.length) { e.preventDefault(); setOpen(true); setActive(a => (a + 1) % items.length) }
    else if (e.key === 'ArrowUp' && items.length) { e.preventDefault(); setActive(a => (a - 1 + items.length) % items.length) }
    else if (e.key === 'Enter' && open && active >= 0 && items[active]) { e.preventDefault(); pick(items[active]) }
    else if (e.key === 'Escape' && open) { e.stopPropagation(); setOpen(false) }
  }

  const showList = open && query.length >= MIN_CHARS
  return (
    <label className={styles.field} data-testid={testId}>
      <span>{label}{hint ? <em> {hint}</em> : null}</span>
      <div className={styles.comboWrap}>
        <input
          type="text"
          role="combobox"
          aria-autocomplete="list"
          aria-expanded={showList}
          aria-controls={listId}
          aria-activedescendant={showList && active >= 0 ? `${uid}-opt-${active}` : undefined}
          autoComplete="off"
          placeholder={placeholder}
          value={value}
          onChange={e => { onText(e.target.value); run(e.target.value) }}
          onFocus={() => { if (items.length && query.length >= MIN_CHARS) setOpen(true) }}
          onBlur={() => window.setTimeout(() => setOpen(false), 120)}
          onKeyDown={onKeyDown}
        />
        {showList && (
          <ul id={listId} role="listbox" className={styles.comboList} data-testid="place-suggestions">
            {state === 'loading' && !items.length && <li className={styles.comboNote}>Searching…</li>}
            {items.map((p, i) => (
              <li
                key={p.id}
                id={`${uid}-opt-${i}`}
                role="option"
                aria-selected={i === active}
                className={i === active ? styles.comboOn : undefined}
                onMouseDown={e => { e.preventDefault(); pick(p) }}
                onMouseEnter={() => setActive(i)}
              >
                <span className={styles.comboName}>{p.name}</span>
                <span className={styles.comboCtx}>{placeContext(p)}</span>
                <span className={styles.comboKind}>{kindLabel(p)}</span>
                <span className={styles.comboCoords}>{Number(p.lat).toFixed(2)}, {Number(p.lon).toFixed(2)}</span>
              </li>
            ))}
            {state === 'done' && !items.length && (
              <li className={styles.comboNote} data-testid="place-no-match">No match. “{query}” will be used as you typed it; add its latitude and longitude below.</li>
            )}
            {state === 'error' && <li className={styles.comboNote}>Place search is not available right now. Type the place and its coordinates.</li>}
          </ul>
        )}
      </div>
    </label>
  )
}
