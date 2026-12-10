/**
 * LegacyHistoryPage
 *
 * Wraps the legacy HistoryView inside the unified TS UI.
 * No backend or API logic is changed.
 */
import React from 'react'
import HistoryView from '../../views/HistoryView'
import LegacyViewBridge from './LegacyViewBridge'

export default function LegacyHistoryPage() {
  return (
    <LegacyViewBridge ownViewId="history">
      <HistoryView />
    </LegacyViewBridge>
  )
}
