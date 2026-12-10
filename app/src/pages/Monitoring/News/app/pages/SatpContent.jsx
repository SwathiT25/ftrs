import ArticleExplorer from '../components/trusted/ArticleExplorer'
import { api } from '../api'

const CFG = {
  search: api.satpContent,
  article: (id, kind) => api.satpContentItem(kind, id),
  listSources: (kind) => api.satpContentFacets(kind),
  csvPath: '/satp/content.csv',
  sourceSep: '|',                                  // volume names contain commas
  kinds: [['incidents', 'Incidents'], ['updates', 'Terrorism updates'], ['second_sight', 'Second Sight'], ['assessments', 'Assessments'], ['documents', 'Documents']],
  facetLabels: { incidents: 'Country', updates: 'Country', second_sight: 'Volume', assessments: 'Country', documents: 'Country' },
  noun: 'item',
  keywordLabel: 'Keyword in headline or text',
  keywordPlaceholder: 'e.g. Balochistan',
  sourceHint: 'Start typing, then pick or press Enter',
  publishedLabel: 'Date',
  savedLabel: 'Saved (IST)',
  emptyHint: 'Try fewer words, another country or a longer period. Keywords are matched in the headline and the full text.',
}

/** What SATP has stored: incidents, updates, Second Sight articles, assessments and documents. */
export default function SatpContent() {
  return <ArticleExplorer cfg={CFG} />
}
