import { create } from 'zustand'
import { persist } from 'zustand/middleware'

const useAppStore = create(
  persist(
    (set, get) => ({
      // Navigation
      activeView: 'dashboard',        // dashboard|new-crawl|results|history|schedules|config-manager
      setActiveView: (v) => set({ activeView: v }),

      // Authentication
      user: null,
      accessToken: null,
      refreshToken: null,
      isAuthenticated: false,
      authView: 'login', // 'login' | 'signup'
      setAuthView: (view) => set({ authView: view }),
      
      login: async (accessToken, refreshToken, user) => {
        localStorage.setItem('kws_access_token', accessToken)
        localStorage.setItem('kws_refresh_token', refreshToken)
        localStorage.setItem('kws_user', JSON.stringify(user))
        set({
          accessToken,
          refreshToken,
          user,
          isAuthenticated: true,
          authView: 'login'
        })
      },
      
      logout: async () => {
        localStorage.removeItem('kws_access_token')
        localStorage.removeItem('kws_refresh_token')
        localStorage.removeItem('kws_user')
        set({
          accessToken: null,
          refreshToken: null,
          user: null,
          isAuthenticated: false,
          activeView: 'dashboard',
          authView: 'login'
        })
        try {
          const { api } = await import('../api/client')
          await api.logout()
        } catch (e) {
          // ignore
        }
      },

      hydrateFromStorage: async () => {
        const accessToken = localStorage.getItem('kws_access_token')
        const refreshToken = localStorage.getItem('kws_refresh_token')
        const userStr = localStorage.getItem('kws_user')
        if (accessToken && refreshToken) {
          try {
            const user = userStr ? JSON.parse(userStr) : null
            set({
              accessToken,
              refreshToken,
              user,
              isAuthenticated: true
            })
            // Fetch fresh user profile on startup to verify token validity
            const { api } = await import('../api/client')
            const freshUser = await api.me()
            set({ user: freshUser })
            localStorage.setItem('kws_user', JSON.stringify(freshUser))
          } catch (e) {
            console.warn('Hydration token verification failed, logging out...', e)
            get().logout()
          }
        }
      },

      // New crawl tab mode
      crawlTab: 'single',             // single|multi|setup|config
      setCrawlTab: (t) => set({ crawlTab: t }),

      // Active crawl job
      activeSearchId: null,
      activeSearchKeyword: '',
      searchResults: [],
      searchMeta: null,
      pollingErrors: 0,

      // Crawl telemetry — derived client-side from successive polls of
      // /api/results/{id}. Never sourced from crawler/discovery/postgres
      // internals directly (the backend doesn't expose those), only from
      // the counters already returned in search_meta.
      crawlLogs: [],              // [{ ts, level, message }]
      speedSamples: [],           // [{ ts, crawled }] rolling window used for pages/sec + ETA
      postgresSyncInfo: null,     // { inserted, updated, message, ts } from last manual export-to-postgres call

      setActiveSearch: (id, kw) => set({
        activeSearchId: id,
        activeSearchKeyword: kw,
        searchResults: [],
        searchMeta: null,
        pollingErrors: 0,
        crawlLogs: [],
        speedSamples: [],
        postgresSyncInfo: null
      }),
      setSearchPollData: (meta, items) => set({ searchMeta: meta, searchResults: items }),
      incPollingErrors: () => set(s => ({ pollingErrors: s.pollingErrors + 1 })),
      clearPollingErrors: () => set({ pollingErrors: 0 }),

      addCrawlLog: (message, level = 'info') => set(s => {
        const entry = { ts: Date.now(), level, message }
        const next = [...s.crawlLogs, entry]
        // Cap history so long-running crawls don't grow the log unbounded
        if (next.length > 300) next.splice(0, next.length - 300)
        return { crawlLogs: next }
      }),
      addSpeedSample: (crawledCount) => set(s => {
        const next = [...s.speedSamples, { ts: Date.now(), crawled: crawledCount }]
        if (next.length > 12) next.splice(0, next.length - 12)
        return { speedSamples: next }
      }),
      setPostgresSyncInfo: (info) => set({ postgresSyncInfo: info }),

      // Results filters (client-side only)
      filters: {
        searchQuery: '',
        status: '',
        excludeDuplicates: true,
        minRelevance: 0,
        page: 1,
        limit: 50,
        sortBy: 'relevance',
        sortDesc: true
      },
      setFilters: (patch) => set(s => ({ filters: { ...s.filters, ...patch, page: 1 } })),
      setPage: (p) => set(s => ({ filters: { ...s.filters, page: p } })),

      // History and schedules
      historyList: [],
      scheduleList: [],
      setHistoryList: (l) => set({ historyList: l }),
      setScheduleList: (l) => set({ scheduleList: l }),
      schedulePrefill: null,
      setSchedulePrefill: (data) => set({ schedulePrefill: data }),
      newCrawlKeyword: '',
      setNewCrawlKeyword: (kw) => set({ newCrawlKeyword: kw }),

      // Config state
      urlsConfig: null,                      // full urls.json object
      keywordsConfig: null,                  // full keywords.json object
      configSelected: new Set(),             // selected URL strings for Config File tab
      configSelectedKeywords: new Set(),     // selected keyword strings for Config File tab
      setUrlsConfig: (d) => set({ urlsConfig: d }),
      setKeywordsConfig: (d) => set({ keywordsConfig: d }),
      setConfigSelected: (s) => set({ configSelected: s }),
      setConfigSelectedKeywords: (s) => set({ configSelectedKeywords: s }),

      // API connection
      apiConnected: true,
      setApiConnected: (v) => set({ apiConnected: v }),

      // Tor state
      torEnabled: false,
      torReachable: false,
      torProxyUrl: null,
      setTorState: (patch) => set(patch),
    }),
    {
      name: 'kws-history',
      partialize: (state) => ({ historyList: state.historyList }),
      partialState: (state) => ({ historyList: state.historyList })
    }
  )
)

export default useAppStore