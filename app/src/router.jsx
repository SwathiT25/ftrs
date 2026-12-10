import { lazy, Suspense, useCallback, useEffect, useRef } from 'react'
import { Routes, Route, Navigate, Link, useLocation } from 'react-router-dom'
import ProtectedRoute from './auth/ProtectedRoute'
import { TimezoneProvider, useTimezone } from './lib/timezone'
import { useAuth } from './auth/AuthContext'
import { authFetch } from './auth/api'
import { isModuleAllowed } from './auth/modulePermissions'
import { MODULES } from './data/modules'
import SideNavBar from './layout/SideNavBar'
import FloatingChatBox from './layout/FloatingChatBox'
import FloatingFeedback from './layout/FloatingFeedback'
import ReleaseNotes from './layout/ReleaseNotes'

const SocialMedia = lazy(() => import('./pages/SocialMedia/SocialMedia'))
const NewsMedia = lazy(() => import('./pages/NewsMedia/NewsMedia'))
const AdsBData = lazy(() => import('./pages/AdsBData/AdsBData'))
const SatelliteImagery = lazy(() => import('./pages/SatelliteImagery/SatelliteImagery'))
const Nightlight = lazy(() => import('./pages/Nightlight/Nightlight'))
const FakeNewsPropaganda = lazy(() => import('./pages/FakeNewsPropaganda/FakeNewsPropaganda'))
const GenAIMaritime = lazy(() => import('./pages/GenAIMaritime/GenAIMaritime'))
const InstabilityPage = lazy(() => import('./pages/S2Grid/InstabilityPage'))
const Summarizer = lazy(() => import('./pages/Summarizer/Summarizer'))
const Monitoring = lazy(() => import('./pages/Monitoring/Monitoring'))
const SocialMonitor = lazy(() => import('./pages/SocialMonitor/SocialMonitor'))
const Feedback = lazy(() => import('./pages/Feedback/Feedback'))
const Translator = lazy(() => import('./pages/Translator/Translator'))
const TrendingNews = lazy(() => import('./pages/TrendingNews/TrendingNews'))
const UserManagement = lazy(() => import('./pages/UserManagement/UserManagement'))
const UserProfile = lazy(() => import('./pages/UserProfile/UserProfile'))
const AdminUserTracking = lazy(() => import('./pages/AdminUserTracking/AdminUserTracking'))
const SsoAuthorize = lazy(() => import('./pages/Sso/SsoAuthorize'))
const Login = lazy(() => import('./pages/Login/Login'))
const ForgotPassword = lazy(() => import('./pages/Login/ForgotPassword'))

function RouteSuspense({ children }) {
  return (
    <Suspense fallback={<div role="status" aria-live="polite" aria-busy="true" style={{ padding: 24 }}>Loading page…</div>}>
      {children}
    </Suspense>
  )
}

// The layout itself is public; the gate moved down onto the individual routes.
// It used to wrap AppLayout wholesale, which made it impossible to expose any
// single page without a session.

function ProfileRedirect() {
  const location = useLocation()
  return <Navigate to={`/user-profile${location.search}`} replace />
}

export default function AppRouter() {
  return (
    <Routes>
      <Route path="/login" element={<RouteSuspense><Login /></RouteSuspense>} />
      <Route path="/sso/authorize" element={<ProtectedRoute><RouteSuspense><SsoAuthorize /></RouteSuspense></ProtectedRoute>} />
      <Route path="/forgot-password" element={<RouteSuspense><ForgotPassword /></RouteSuspense>} />
      <Route path="/*" element={<TimezoneProvider><AppLayout /></TimezoneProvider>} />
    </Routes>
  )
}

// Module-level gate, layered under the session gate (ProtectedRoute). The
// shared permission helper preserves legacy accounts with no allowlist, while
// an explicit allowlist (including []) restricts non-admin users. Admins
// retain the existing unrestricted frontend behavior.
function RequireModuleAccess({ moduleKey, children }) {
  const { user } = useAuth()
  if (!isModuleAllowed(user, moduleKey)) {
    return (
      <div style={{ padding: '60px', color: '#f87171', textAlign: 'center', background: '#020617', height: '100%' }}>
        <h2 style={{ fontSize: '24px', fontWeight: '800' }}>MODULE ACCESS RESTRICTED</h2>
        <p style={{ color: '#94a3b8', marginTop: '8px' }}>
          You do not currently have approved access to this module. You can request access from your <strong>User Profile</strong> page.
        </p>
      </div>
    )
  }
  return children
}

// Not every route is in MODULES ('/feedback', '/user-management',
// '/admin-usermanagement-tracking', '/translator' are deliberately "not a
// module"), so this falls back to a readable label rather than the raw pathname.
function moduleNameForPath(pathname) {
  const hit = MODULES.find(m => m.route === pathname)
  if (hit) return hit.name
  // this module has nested routes of its own (the tab bar), so one name for the whole of it in the tracking dashboard
  if (pathname === '/fake-news-propaganda' || pathname.startsWith('/fake-news-propaganda/')) return 'Fake News & Propaganda'
  if (pathname === '/feedback') return 'Feedback'
  if (pathname === '/translator') return 'Translator'
  if (pathname === '/trending-news') return 'Trending News'
  if (pathname === '/monitoring/news' || pathname.startsWith('/monitoring/news/')) return 'News Monitoring'
  if (pathname === '/monitoring') return 'News Monitoring'
  if (pathname === '/user-management') return 'User Management'
  if (pathname === '/admin-usermanagement-tracking') return 'User Tracking'
  return pathname
}

// Half of the backend's AUTH_ACTIVE_WINDOW_SECONDS default (120s) -- frequent
// enough that a tab left open on one page never drifts into "idle" between
// heartbeats, cheap enough (one tiny POST) not to matter at any real
// concurrency.
const ACTIVITY_HEARTBEAT_MS = 60_000

function AppLayout() {
  const { user } = useAuth()
  const location = useLocation()

  // AuthContext's `user` is, deliberately, two different object references in
  // quick succession on any fresh page load with an existing session: first
  // the cached copy read synchronously from localStorage, then -- once
  // /api/auth/me resolves a moment later -- a freshly-parsed object with the
  // SAME account but a new identity. Depending on `user` itself in the
  // effects below meant that second, purely-cosmetic reference change looked
  // like "the user changed" and re-ran them, firing an identical ping for the
  // same navigation twice a few hundred milliseconds apart (visible as the
  // same module logged twice back-to-back in the tracking dashboard). This
  // account id is stable across that refresh -- it only actually changes
  // when a different account signs in -- so it doesn't retrigger on it.
  const accountId = user?.id ?? null
  // A change of this module's time zone remounts the page (key below): many timestamps are drawn
  // once -- memoised lists, chart and map tooltips -- and would otherwise keep the old zone.
  const { tz: displayTz } = useTimezone()

  // FloatingChatBox is an overlay: it opens on top of '/' without ever
  // changing location.pathname, so a user actively chatting with the Social
  // Media or News Media bot through it still reads as pathname === '/' to
  // everything below. Left unhandled, that meant genuine chatbot engagement
  // time was drowned out by recurring "Instability Analysis" rows every
  // ACTIVITY_HEARTBEAT_MS (the S2 Grid dashboard IS '/', see MODULES) for as
  // long as the conversation continued -- FloatingChatBox's own per-message
  // ping (see its handleSend) only ever covered the instant each message was
  // sent, not the reading/typing time between them. This ref lets
  // FloatingChatBox (via onActiveChange below) tell every ping -- the
  // route-change one and the heartbeat alike -- to report the chatbot it's
  // actually showing instead of blindly trusting the URL. null means "no
  // override", i.e. report whatever the URL says, same as before this fix.
  const activeOverrideRef = useRef(null)

  const pingActivity = useCallback((pathname) => {
    const override = activeOverrideRef.current
    authFetch('/api/auth/sessions/activity', {
      method: 'POST',
      body: JSON.stringify({
        module: override ? override.module : moduleNameForPath(pathname),
        path: override ? override.path : pathname,
      }),
    }).catch(() => {})
  }, [])

  // Passed to FloatingChatBox: updates the override and immediately pings so
  // opening the drawer, switching its mode, minimizing it, or closing it is
  // reflected right away rather than waiting up to ACTIVITY_HEARTBEAT_MS for
  // the next heartbeat to happen to pick up the new ref value.
  const handleActiveChatChange = useCallback((info) => {
    activeOverrideRef.current = info
    pingActivity(location.pathname)
  }, [pingActivity, location.pathname])

  // Best-effort ping for the live-user-tracking dashboard's module/navigation
  // log -- silently skipped when signed out, since there's no session for the
  // backend to attach it to. Fires on every route change, not just mount,
  // because that's what "navigated" means.
  useEffect(() => {
    if (!accountId) return
    pingActivity(location.pathname)
  }, [accountId, location.pathname, pingActivity])

  // A route-change ping alone only refreshes last_seen_at when the user
  // navigates -- a tab left sitting on one page (no further navigation) never
  // pings again, so it reads as "idle" in the live-user-tracking dashboard
  // within AUTH_ACTIVE_WINDOW_SECONDS even though the tab is still genuinely
  // open. This heartbeat keeps a truly-open, truly-idle tab correctly showing
  // "active" for as long as it stays open; it stops the moment the effect's
  // cleanup runs (sign-out, or the component unmounting), which is exactly
  // when a real session should be allowed to age out.
  useEffect(() => {
    if (!accountId) return undefined
    const id = setInterval(() => pingActivity(location.pathname), ACTIVITY_HEARTBEAT_MS)
    return () => clearInterval(id)
    // location.pathname deliberately excluded: this interval's cadence is
    // constant regardless of navigation (the route-change effect above
    // already pings immediately on every navigation) -- restarting the timer
    // on every route change would just delay, not add, coverage.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [accountId, pingActivity])

  const isEmbedded = typeof window !== 'undefined' && window.self !== window.top

  const handleReturnToDashboard = (e) => {
    if (isEmbedded && window.top) {
      e.preventDefault()
      window.top.location.href = '/'
    }
  }

  return (
    <div className="app-layout">
      {!isEmbedded && <SideNavBar />}
      <div className="app-main-content" key={displayTz}>
        <Routes>
          {/* Core application routes. S2, like the other operational modules,
              requires a platform session; the backend also enforces bearer
              auth for protected data and alert mutations. ADS-B is in-tree
              and uses the same platform session, with its own nested paths. */}
          <Route path="/" element={<RouteSuspense><ProtectedRoute><InstabilityPage /></ProtectedRoute></RouteSuspense>} />
          {/* EVG: incremental event intelligence over GDELT + Trusted + SATP text (read-only, /api/evg). Session only, like S2. */}
          <Route path="/evg" element={<Navigate to="/?source=evg" replace />} />
          <Route path="/adsb-data/*" element={<RouteSuspense><ProtectedRoute><RequireModuleAccess moduleKey="adsb-data"><AdsBData /></RequireModuleAccess></ProtectedRoute></RouteSuspense>} />

          {/* Anything bookmarked under either old path keeps working. */}
          <Route path="/s2-grid" element={<Navigate to="/" replace />} />
          <Route path="/home" element={<Navigate to="/" replace />} />

          {/* ---- require a session ----------------------------------------- */}
          <Route path="/social-media" element={<RouteSuspense><ProtectedRoute><RequireModuleAccess moduleKey="social-media"><SocialMedia /></RequireModuleAccess></ProtectedRoute></RouteSuspense>} />
          <Route path="/news-media" element={<RouteSuspense><ProtectedRoute><RequireModuleAccess moduleKey="news-media"><NewsMedia /></RequireModuleAccess></ProtectedRoute></RouteSuspense>} />
          <Route path="/satellite-imagery" element={<RouteSuspense><ProtectedRoute><RequireModuleAccess moduleKey="satellite-imagery"><SatelliteImagery /></RequireModuleAccess></ProtectedRoute></RouteSuspense>} />
          {/* Night Light: the separately hosted Nightlight app (iframe). It keeps the module key 'night-light-satellite' of the old mock page,
              so an account's existing module permissions carry over; the old address redirects here. */}
          <Route path="/nightlight" element={<RouteSuspense><ProtectedRoute><RequireModuleAccess moduleKey="night-light-satellite"><Nightlight /></RequireModuleAccess></ProtectedRoute></RouteSuspense>} />
          <Route path="/night-light-satellite" element={<Navigate to="/nightlight" replace />} />
          {/* Fake News & Propaganda: the Evidence Desk pages (src/pages/FakeNewsPropaganda), a whole app with its own tab bar and nested
              routes, like ADS-B. It keeps the module key 'propaganda-detection' that the old placeholder page used, so an account's
              existing module permissions carry over unchanged. */}
          <Route path="/fake-news-propaganda/*" element={<RouteSuspense><ProtectedRoute><RequireModuleAccess moduleKey="propaganda-detection"><FakeNewsPropaganda /></RequireModuleAccess></ProtectedRoute></RouteSuspense>} />
          <Route path="/propaganda-detection" element={<Navigate to="/fake-news-propaganda" replace />} />
          <Route path="/genai-maritime" element={<RouteSuspense><ProtectedRoute><RequireModuleAccess moduleKey="genai-maritime"><GenAIMaritime /></RequireModuleAccess></ProtectedRoute></RouteSuspense>} />
          <Route path="/summarizer" element={<RouteSuspense><ProtectedRoute><RequireModuleAccess moduleKey="summarizer"><Summarizer /></RequireModuleAccess></ProtectedRoute></RouteSuspense>} />
          {/* Social Monitoring: the embedded app (the embed signs admins in as the upstream admin account and everyone else as its
              user-role account, useSocialAppSession.js). /monitoring/social was its address while it shared a toggle with News. */}
          <Route path="/social-monitor" element={<RouteSuspense><ProtectedRoute><SocialMonitor /></ProtectedRoute></RouteSuspense>} />
          <Route path="/monitoring/social" element={<Navigate to="/social-monitor" replace />} />
          {/* News Monitoring (pipeline health of SATP / GDELT / Trusted Source, ported in-tree, API at /api/newsmon), opened from the
              Instability Analysis top bar. Every signed-in user can open it; writes are admin-only in the News API. Splat: it has its own nested routes. */}
          <Route path="/monitoring/*" element={<RouteSuspense><ProtectedRoute><Monitoring /></ProtectedRoute></RouteSuspense>} />
          {/* Not a module: a standalone section any signed-in analyst can
              reach, with an admin-only submissions table on the same page. */}
          <Route path="/feedback" element={<RouteSuspense><ProtectedRoute><Feedback /></ProtectedRoute></RouteSuspense>} />
          {/* Not a module, same as Feedback: any signed-in analyst can reach
              it, no RBAC scoping beyond an ordinary session. */}
          <Route path="/translator" element={<RouteSuspense><ProtectedRoute><Translator /></ProtectedRoute></RouteSuspense>} />
          {/* Not a module, same as Feedback/Translator: any signed-in analyst can reach it. */}
          <Route path="/trending-news" element={<RouteSuspense><ProtectedRoute><TrendingNews /></ProtectedRoute></RouteSuspense>} />
          <Route path="/user-profile" element={<RouteSuspense><ProtectedRoute><UserProfile /></ProtectedRoute></RouteSuspense>} />
          <Route path="/profile" element={<ProfileRedirect />} />
          <Route
            path="/user-management"
            element={(
              <RouteSuspense><ProtectedRoute adminOnly>
                <UserManagement />
              </ProtectedRoute></RouteSuspense>
            )}
          />
          <Route
            path="/admin-usermanagement-tracking"
            element={(
              <RouteSuspense><ProtectedRoute adminOnly>
                <AdminUserTracking />
              </ProtectedRoute></RouteSuspense>
            )}
          />
          <Route
            path="*"
            element={(
              <div role="main" style={{ padding: 48 }}>
                <h1>Page not found</h1>
                <p>The requested route does not exist.</p>
                <Link to="/" onClick={handleReturnToDashboard}>Return to dashboard</Link>
              </div>
            )}
          />
        </Routes>
      </div>
      {/* Outside the routed area on purpose: the chat bubble is fixed-position
          chrome that belongs to the S2 Grid dashboard only -- every other page
          either has its own dedicated ChatbotPanel (SocialMedia, NewsMedia) or
          no chat surface at all. Hidden when signed out -- every chat endpoint
          is behind require_user, so anonymously it could only ever answer 401. */}
      {!isEmbedded && user && location.pathname === '/' && <FloatingChatBox onActiveChange={handleActiveChatChange} />}
      {/* Global Customer Support FAB: opens the feedback form. Helpdesk and
          Module support stay defined but hidden, and the title/tab bar stays
          hidden while only Feedback is visible. Mounted on every signed-in page. */}
      {!isEmbedded && user && <FloatingFeedback />}
      {/* "What's New" release notes: on every page, opened by TopBar or once per new release. */}
      {!isEmbedded && user && <ReleaseNotes />}
    </div>
  )
}
