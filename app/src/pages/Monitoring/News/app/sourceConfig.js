import { api } from './api'

export const SOURCE_CONFIG = {
  satp: {
    name: 'SATP',
    integrated: true,
    overview: api.satpOverview,
    pipelines: api.satpPipelines,
    pipelineDetail: api.satpPipelineDetail,
    logs: api.satpLogs,
    trends: api.satpTrends,
    description: 'South Asia Terrorism Portal — terrorism updates, incidents, assessments, documents, and Second Sight articles.',
  },
  gdelt: {
    name: 'GDELT',
    integrated: true,
    overview: api.gdeltOverview,
    pipelines: api.gdeltPipelines,
    pipelineDetail: api.gdeltPipelineDetail,
    logs: api.gdeltLogs,
    trends: api.gdeltTrends,
    description: 'Global event data — article scraping and daily events/mentions/GKG ingestion into OpenSearch.',
  },
  'website-scraper': {
    name: 'Trusted Source',
    integrated: true,
    overview: api.websiteScraperOverview,
    pipelines: api.websiteScraperPipelines,
    pipelineDetail: api.websiteScraperPipelineDetail,
    pipelineRuns: api.websiteScraperPipelineRuns,
    logs: api.websiteScraperLogs,
    trends: api.websiteScraperTrends,
    description: 'Live monitoring for configured Trusted Source websites, pipeline runs, and scraped-content statistics.',
  },
}
