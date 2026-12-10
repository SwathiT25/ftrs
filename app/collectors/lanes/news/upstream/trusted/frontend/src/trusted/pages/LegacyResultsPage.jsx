/**
 * LegacyResultsPage
 *
 * Wraps the legacy ResultsView inside the unified TS UI.
 * No backend or API logic is changed.
 */
import React from 'react'
import ResultsView from '../../views/ResultsView'
import LegacyViewBridge from './LegacyViewBridge'

export default function LegacyResultsPage() {
  return (
    <LegacyViewBridge ownViewId="results">
      <ResultsView />
    </LegacyViewBridge>
  )
}
