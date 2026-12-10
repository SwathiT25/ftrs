import { adsbPath } from './routes'
import { useState, useMemo, useRef, useEffect, lazy, Suspense } from 'react';
import { Routes, Route, Navigate } from 'react-router-dom';
import { ThemeProvider, useTheme } from './context/ThemeContext';
import { FlightProvider, useFlight } from './context/FlightContext';
import Navbar from './components/Navbar';
import SidebarNav from './components/SidebarNav';
import Dashboard from './pages/Dashboard';
import ChangePasswordModal from './components/ChangePasswordModal';
import UserSettingsModal from './components/UserSettingsModal';
import { AnimatePresence } from 'framer-motion';
import { useAuth } from '../../../auth/AuthContext';

import ChatPage from './pages/Chat.jsx';
import StatisticsPage from './pages/Statistics.jsx';
import RuleBuilder from './pages/RuleBuilder.jsx';
import UserProfile from './pages/UserProfile.jsx';
import CaseStudiesPanel from './components/CaseStudies/CaseStudiesPanel.jsx';
import UserPreferencesWindow from './pages/UserPreferencesWindow.jsx';
import HelpDocumentation from './pages/HelpDocumentation.jsx';

function PageLoader() {
  const { isDark } = useTheme();
  return (
    <div className={`h-full w-full flex flex-col items-center justify-center p-8 ${isDark ? 'bg-[#060814] text-white' : 'bg-white text-slate-900'}`}>
      <svg className="animate-spin h-8 w-8 text-[#3B82F6] mb-3" fill="none" viewBox="0 0 24 24">
        <circle className="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" strokeWidth="4" />
        <path className="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4zm2 5.291A7.962 7.962 0 014 12H0c0 3.042 1.135 5.824 3 7.938l3-2.647z" />
      </svg>
      <div className={`text-[11px] font-bold tracking-widest uppercase ${isDark ? 'text-[#A6B0D0]' : 'text-slate-500'}`}>Loading module...</div>
    </div>
  );
}

function Layout({ children, currentUser, onLogout, onChangePasswordClick, onPreferencesClick }) {
  const { isDark } = useTheme();
  // Default: sidebar CLOSED (isCollapsed: true)
  const [isCollapsed, setIsCollapsed] = useState(() => {
    const stored = localStorage.getItem('sidebar_collapsed');
    return stored === null ? true : stored === 'true';
  });

  // focusOnMap bumps the token: fold the navigation rail away (not persisted).
  const { panelsCollapseToken } = useFlight();
  const seenCollapseToken = useRef(panelsCollapseToken);
  useEffect(() => {
    if (seenCollapseToken.current === panelsCollapseToken) return;
    seenCollapseToken.current = panelsCollapseToken;
    setIsCollapsed(true);
  }, [panelsCollapseToken]);

  const handleToggleCollapse = () => {
    setIsCollapsed(prev => {
      const next = !prev;
      localStorage.setItem('sidebar_collapsed', next ? 'true' : 'false');
      return next;
    });
  };

  return (
    <div className={`h-full w-full flex flex-col overflow-hidden ${isDark ? 'bg-[#060814] text-[#EEEEF5]' : 'bg-white text-slate-900'}`}>
      {/* ── TOP NAVBAR ── always visible, full width, z above everything including detail panel ── */}
      <div className="flex-none h-14 relative z-[3000]">
        <Navbar
          currentUser={currentUser}
          onLogout={onLogout}
          onChangePasswordClick={onChangePasswordClick}
          onPreferencesClick={onPreferencesClick}
        />
      </div>

      {/* ── BELOW NAVBAR: sidebar + main content ── */}
      <div className="flex-1 flex flex-row overflow-hidden relative min-h-0">
        {/* Left Dockable Sidebar Nav */}
        <SidebarNav
          currentUser={currentUser}
          isCollapsed={isCollapsed}
          onToggleCollapse={handleToggleCollapse}
        />

        {/* Main content area */}
        <div className="flex-1 flex flex-col overflow-hidden transition-all duration-300 relative min-h-0">
          <main className="flex-1 overflow-hidden flex flex-col relative min-h-0">
            {children}
          </main>
        </div>
      </div>
    </div>
  );
}

function toAdsbUser(platformUser) {
  if (!platformUser) return null;
  const role = platformUser.role === 'admin' ? 'admin' : 'user';
  return {
    id: platformUser.id,
    email: platformUser.email || platformUser.username || '',
    full_name: platformUser.full_name || platformUser.username || '',
    role,
    is_approved: true,
    is_active: true,
    allowed_menus:
      role === 'admin'
        ? ['dashboard', 'chat', 'statistics', 'admin', 'alerts']
        : ['dashboard', 'chat', 'statistics', 'alerts'],
  };
}

export default function App() {
  const { user: platformUser, ready, logout: platformLogout } = useAuth();
  const [showChangePassword, setShowChangePassword] = useState(false);
  const [showPreferences, setShowPreferences] = useState(false);

  const currentUser = useMemo(() => toAdsbUser(platformUser), [platformUser]);

  const handleLogout = () => {
    platformLogout();
  };

  if (!ready) {
    return (
      <div className="h-full w-full flex flex-col items-center justify-center bg-[#060814] text-white">
        <svg className="animate-spin h-10 w-10 text-[#3B82F6] mb-4" fill="none" viewBox="0 0 24 24">
          <circle className="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" strokeWidth="4" />
          <path className="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4zm2 5.291A7.962 7.962 0 014 12H0c0 3.042 1.135 5.824 3 7.938l3-2.647z" />
        </svg>
        <div className="text-sm font-semibold tracking-wider uppercase text-[#A6B0D0]">Initializing radar network...</div>
      </div>
    );
  }

  if (!currentUser) {
    return (
      <div className="h-full w-full flex flex-col items-center justify-center bg-[#060814] text-white gap-3 p-8 text-center">
        <div className="text-sm font-semibold tracking-wider uppercase text-[#A6B0D0]">
          Sign in to view ADS-B telemetry
        </div>
        <div className="text-[12px] text-[#8492D3] max-w-sm">
          This module uses your platform session. Sign in to the platform and
          return to this page.
        </div>
      </div>
    );
  }

  const allowed = currentUser.allowed_menus;
  const hasMenu = (key) => currentUser.role === 'admin' || allowed.includes(key);

  return (
    <ThemeProvider>
      <FlightProvider>
        <Suspense fallback={<PageLoader />}>
          <Routes>
            <Route path="/*" element={
              <Layout
                currentUser={currentUser}
                onLogout={handleLogout}
                onChangePasswordClick={() => setShowChangePassword(true)}
                onPreferencesClick={() => setShowPreferences(true)}
              >
                <Suspense fallback={<PageLoader />}>
                  <Routes>
                    <Route path="/" element={hasMenu('dashboard') ? <Dashboard /> : <Navigate to={hasMenu('chat') ? "/chat" : (hasMenu('statistics') ? "/statistics" : "/")} replace />} />
                    <Route path="/chat" element={hasMenu('chat') ? <ChatPage /> : <Navigate to={adsbPath("/")} replace />} />
                    <Route path="/statistics" element={hasMenu('statistics') ? <StatisticsPage /> : <Navigate to={adsbPath("/")} replace />} />
                    <Route path="/case-studies" element={<CaseStudiesPanel />} />
                    <Route path="/user-preferences" element={<UserPreferencesWindow />} />
                    <Route path="/rule-builder" element={<RuleBuilder />} />
                    <Route path="/help" element={<HelpDocumentation />} />
                    <Route path="/profile" element={<UserProfile currentUser={currentUser} onUserUpdate={() => {}} />} />
                    <Route path="/user-profile" element={<UserProfile currentUser={currentUser} onUserUpdate={() => {}} />} />
                    <Route path="/admin" element={<Navigate to="/user-management" replace />} />
                    <Route path="*" element={<Navigate to={adsbPath("/")} replace />} />
                  </Routes>
                </Suspense>
              </Layout>
            } />
          </Routes>
        </Suspense>
        <AnimatePresence>
          {showChangePassword && (
            <ChangePasswordModal onClose={() => setShowChangePassword(false)} />
          )}
          {showPreferences && (
            <UserSettingsModal currentUser={currentUser} onClose={() => setShowPreferences(false)} />
          )}
        </AnimatePresence>
      </FlightProvider>
    </ThemeProvider>
  );
}
