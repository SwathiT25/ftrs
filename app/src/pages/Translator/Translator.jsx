import { useState } from 'react'
import TopBar from '../../layout/TopBar'
import LiveTranslator from './LiveTranslator'
import PostsFeed from './PostsFeed/PostsFeed'
import styles from './Translator.module.css'

/**
 * Not a module (no entry in src/data/modules.js), same reasoning as
 * SocialMonitor and S2Grid: composes the platform's TopBar directly rather
 * than going through AppShell, since this is one bespoke page, not a
 * multi-tab dashboard driven by MODULES. moduleId={null} -- TopBar only
 * shows the MOD-0N badge when a module is passed.
 */
export default function Translator() {
  const [activeTab, setActiveTab] = useState('feed') // 'feed' | 'live'
  const [initialText, setInitialText] = useState('')
  const [initialLang, setInitialLang] = useState('')

  const handleSendToTranslator = (rawText, languageDisplay) => {
    setInitialText(rawText)
    setInitialLang(languageDisplay || '')
    setActiveTab('live')
  }

  return (
    <div className="shell">
      <TopBar pageTitle="Translator" moduleId={null} />
      <div className={styles.body}>
        <div className={styles.page}>
          <p className={styles.subtitle}>
            Browse scraped social posts or translate text ad hoc, in any supported language, to English.
          </p>

          <div className={styles.tabs}>
            <button
              type="button"
              className={`${styles.tabBtn} ${activeTab === 'feed' ? styles.tabBtnActive : ''}`}
              onClick={() => setActiveTab('feed')}
            >
              Posts Feed
            </button>
            <button
              type="button"
              className={`${styles.tabBtn} ${activeTab === 'live' ? styles.tabBtnActive : ''}`}
              onClick={() => setActiveTab('live')}
            >
              Live Translator
            </button>
          </div>

          {activeTab === 'feed' ? (
            <PostsFeed onSendToTranslator={handleSendToTranslator} />
          ) : (
            <LiveTranslator
              initialText={initialText}
              initialLang={initialLang}
              onConsumedInitial={() => { setInitialText(''); setInitialLang('') }}
            />
          )}
        </div>
      </div>
    </div>
  )
}
