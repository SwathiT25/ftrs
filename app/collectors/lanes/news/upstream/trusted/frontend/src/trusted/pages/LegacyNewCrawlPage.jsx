/**
 * LegacyNewCrawlPage
 *
 * Wraps the legacy NewCrawlView inside the unified TS UI.
 * No backend or API logic is changed.
 */
import React from 'react'
import NewCrawlView from '../../views/NewCrawlView'
import LegacyViewBridge from './LegacyViewBridge'

export default function LegacyNewCrawlPage() {
  return (
    <LegacyViewBridge ownViewId="new-crawl">
      <NewCrawlView />
    </LegacyViewBridge>
  )
}
