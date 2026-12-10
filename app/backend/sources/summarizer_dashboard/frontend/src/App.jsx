import { useState } from 'react'
import Summarizer from './pages/Summarizer/Summarizer'
import DailyDigest from './pages/DailyDigest/DailyDigest'
import styles from './App.module.css'

const TABS = [
  { id: 'report', label: 'Report Generator', Component: Summarizer },
  { id: 'digest', label: 'Daily Digest', Component: DailyDigest },
]

export default function App() {
  const [activeTab, setActiveTab] = useState('report')
  const ActiveComponent = TABS.find(tab => tab.id === activeTab).Component

  return (
    <div className={styles.shell}>
      <nav className={styles.tabBar}>
        {TABS.map(tab => (
          <button
            key={tab.id}
            type="button"
            className={`${styles.tabBtn} ${activeTab === tab.id ? styles.tabBtnActive : ''}`}
            onClick={() => setActiveTab(tab.id)}
          >
            {tab.label}
          </button>
        ))}
      </nav>
      <div className={styles.tabContent}>
        <ActiveComponent />
      </div>
    </div>
  )
}
