import ArticleExplorer from '../components/trusted/ArticleExplorer'
import { api } from '../api'

const CFG = {
  search: api.gdeltArticles,
  article: api.gdeltArticle,
  csvPath: '/gdelt/articles.csv',
  keywordLabel: 'Keyword in title or text',
  keywordPlaceholder: 'e.g. Myanmar',
  sourceHint: 'Type a website, e.g. thehindu.com, and press Enter',
  hasPublished: false,
  emptyHint: 'Try fewer words, another website or a longer period. Keywords are matched in the title and in the full text.',
  allTimeNote: 'All time searches about 12 million articles and can take 10 to 20 seconds. A website filter or a shorter period is faster.',
}

/** The articles GDELT's scraper has stored: search by keyword, website and date, and read the full text. */
export default function GdeltContent() {
  return <ArticleExplorer cfg={CFG} />
}
