import ArticleExplorer from '../../components/trusted/ArticleExplorer'
import { api } from '../../api'

const CFG = {
  search: api.websiteScraperArticles,
  article: api.websiteScraperArticle,
  listSources: api.websiteScraperContentSources,
  csvPath: '/website-scraper/articles.csv',
  keywordLabel: 'Keyword in title or summary',
  keywordPlaceholder: 'e.g. Balochistan',
  emptyHint: 'Try fewer words, another website or a longer period. Keywords are matched in the title and summary, not the full text.',
}

export default function ContentTab() {
  return <ArticleExplorer cfg={CFG} />
}
