import styles from './EvgPage.module.css'

const norm = (s) => String(s || '').replace(/\s+/g, ' ').trim().toLowerCase()

/** The English version of a non-English text, shown under the original. Nothing is rendered for English text or when no translation exists yet. */
export default function Translated({ text, en, style }) {
  if (!en || norm(en) === norm(text)) return null
  return <div className={styles.tr} style={style} title="Machine translation (Gemma); the original is shown above" data-testid="evg-en"><b>EN</b> {en}</div>
}
