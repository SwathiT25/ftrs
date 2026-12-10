import { adsbPath } from '../routes'
import { Link, useLocation } from 'react-router-dom';
import { useTheme } from '../context/ThemeContext';

function GridIcon() {
  return (
    <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <rect x="3" y="3" width="7" height="7" /><rect x="14" y="3" width="7" height="7" />
      <rect x="14" y="14" width="7" height="7" /><rect x="3" y="14" width="7" height="7" />
    </svg>
  );
}

function ChatIcon() {
  return (
    <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z" />
    </svg>
  );
}

function ChartIcon() {
  return (
    <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <polyline points="22 12 18 12 15 21 9 3 6 12 2 12" />
    </svg>
  );
}

function TargetIcon() {
  return (
    <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <circle cx="12" cy="12" r="10" />
      <circle cx="12" cy="12" r="6" />
      <circle cx="12" cy="12" r="2" />
    </svg>
  );
}

function SettingsIcon() {
  return (
    <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <circle cx="12" cy="12" r="3" />
      <path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 0 1 0 2.83 2 2 0 0 1-2.83 0l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-2 2 2 2 0 0 1-2-2v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 0 1-2.83 0 2 2 0 0 1 0-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1-2-2 2 2 0 0 1 2-2h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 0 1 0-2.83 2 2 0 0 1 2.83 0l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 2-2 2 2 0 0 1 2 2v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 0 1 2.83 0 2 2 0 0 1 0 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 2 2 2 2 0 0 1-2 2h-.09a1.65 1.65 0 0 0-1.51 1z" />
    </svg>
  );
}

function HelpIcon() {
  return (
    <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <circle cx="12" cy="12" r="10" />
      <path d="M9.09 9a3 3 0 0 1 5.83 1c0 2-3 3-3 3" />
      <line x1="12" y1="17" x2="12.01" y2="17" />
    </svg>
  );
}

export default function SidebarNav({
  currentUser,
  isCollapsed,
  onToggleCollapse,
}) {
  const { isDark } = useTheme();
  const location = useLocation();
  const allowed = currentUser?.allowed_menus || ['dashboard', 'chat', 'statistics', 'alerts'];

  const isCurrent = (targetPath) => {
    const normLoc = location.pathname.replace(/\/$/, '');
    const normTarget = targetPath.replace(/\/$/, '');
    return normLoc === normTarget;
  };

  const iconColor = isDark ? 'text-[#8492D3]' : 'text-slate-400';

  return (
    <aside
      className={`flex-none h-full flex flex-col justify-between transition-all duration-300 border-r shadow-2xl select-none z-[100] ${
        // 320px to match S2 Grid's filter rail (S2Grid.module.css .railLeft) --
        // this was w-56 (224px), noticeably narrower than the reference.
        isCollapsed ? 'w-14' : 'w-80'
      } ${isDark ? 'bg-[#050814] border-[#1A2C4D]' : 'bg-blue-50 border-blue-100'}`}
    >
      {/* Top Toggle Button & Header */}
      <div className={`p-3.5 border-b flex items-center ${isCollapsed ? 'justify-center' : 'justify-between'} ${isDark ? 'border-[#1A2C4D]' : 'border-blue-100'}`}>
        {!isCollapsed && (
          <span className="text-[11px] font-sans font-semibold tracking-widest text-[#3B82F6] uppercase px-2">
            NAVIGATION
          </span>
        )}
        <button
          onClick={onToggleCollapse}
          className={`w-9 h-9 rounded-lg border hover:border-[#3B82F6]/50 transition-all cursor-pointer text-sm font-sans font-bold flex items-center justify-center shadow-sm ${
            isDark ? 'bg-[#0A1328] border-[#1A2C4D] text-[#A6B0D0] hover:text-[#EEEEF5]' : 'bg-white border-blue-200 text-blue-600 hover:text-blue-700'
          }`}
          title={isCollapsed ? 'Expand Navigation Sidebar' : 'Collapse Navigation Sidebar'}
        >
          {isCollapsed ? '»' : '«'}
        </button>
      </div>

      {/* Navigation Items */}
      <div className="flex-1 overflow-y-auto px-1.5 py-3 space-y-1.5 scrollbar-none">
        {/* 1. Dashboard */}
        {allowed.includes('dashboard') && (
          <Link
            to={adsbPath('/')}
            className={`adsb-nav-link ${isCollapsed ? 'justify-center w-10 h-10 mx-auto' : 'gap-3.5 px-4 py-3 w-full'} text-[13px] font-sans font-semibold tracking-wide relative group ${
              isCurrent(adsbPath('/')) ? 'adsb-nav-link-active' : ''
            }`}
            title="Dashboard"
          >
            {isCurrent(adsbPath('/')) && (
              <span className={`absolute left-0 ${isCollapsed ? 'top-1.5 bottom-1.5' : 'top-2 bottom-2'} w-1 bg-[#3B82F6] rounded-r shadow-[0_0_8px_#3B82F6]`} />
            )}
            <div className={`p-0.5 transition-colors ${isCurrent(adsbPath('/')) ? 'text-[#3B82F6]' : `${iconColor} group-hover:text-[#3B82F6]`}`}>
              <GridIcon />
            </div>
            {!isCollapsed && <span className="truncate">DASHBOARD</span>}
          </Link>
        )}

        {/* 2. AI Engine */}
        {allowed.includes('chat') && (
          <Link
            to={adsbPath('/chat')}
            className={`adsb-nav-link ${isCollapsed ? 'justify-center w-10 h-10 mx-auto' : 'gap-3.5 px-4 py-3 w-full'} text-[13px] font-sans font-semibold tracking-wide relative group ${
              isCurrent(adsbPath('/chat')) ? 'adsb-nav-link-active' : ''
            }`}
            title="AI Engine"
          >
            {isCurrent(adsbPath('/chat')) && (
              <span className={`absolute left-0 ${isCollapsed ? 'top-1.5 bottom-1.5' : 'top-2 bottom-2'} w-1 bg-[#A78BFA] rounded-r shadow-[0_0_8px_#A78BFA]`} />
            )}
            <div className={`p-0.5 transition-colors ${isCurrent(adsbPath('/chat')) ? 'text-[#A78BFA]' : `${iconColor} group-hover:text-[#A78BFA]`}`}>
              <ChatIcon />
            </div>
            {!isCollapsed && <span className="truncate">AI ENGINE</span>}
          </Link>
        )}

        {/* 3. Statistics */}
        {allowed.includes('statistics') && (
          <Link
            to={adsbPath('/statistics')}
            className={`adsb-nav-link ${isCollapsed ? 'justify-center w-10 h-10 mx-auto' : 'gap-3.5 px-4 py-3 w-full'} text-[13px] font-sans font-semibold tracking-wide relative group ${
              isCurrent(adsbPath('/statistics')) ? 'adsb-nav-link-active' : ''
            }`}
            title="Statistics"
          >
            {isCurrent(adsbPath('/statistics')) && (
              <span className={`absolute left-0 ${isCollapsed ? 'top-1.5 bottom-1.5' : 'top-2 bottom-2'} w-1 bg-[#3B82F6] rounded-r shadow-[0_0_8px_#3B82F6]`} />
            )}
            <div className={`p-0.5 transition-colors ${isCurrent(adsbPath('/statistics')) ? 'text-[#3B82F6]' : `${iconColor} group-hover:text-[#3B82F6]`}`}>
              <ChartIcon />
            </div>
            {!isCollapsed && <span className="truncate">STATISTICS</span>}
          </Link>
        )}

        {/* 4. Case Studies */}
        <Link
          to={adsbPath('/case-studies')}
          className={`adsb-nav-link ${isCollapsed ? 'justify-center w-10 h-10 mx-auto' : 'gap-3.5 px-4 py-3 w-full'} text-[13px] font-sans font-semibold tracking-wide relative group ${
            isCurrent(adsbPath('/case-studies')) ? 'adsb-nav-link-active' : ''
          }`}
          title="Case Studies"
        >
          {isCurrent(adsbPath('/case-studies')) && (
            <span className={`absolute left-0 ${isCollapsed ? 'top-1.5 bottom-1.5' : 'top-2 bottom-2'} w-1 bg-[#3B82F6] rounded-r shadow-[0_0_8px_#3B82F6]`} />
          )}
          <div className={`p-0.5 transition-colors ${isCurrent(adsbPath('/case-studies')) ? 'text-[#3B82F6]' : `${iconColor} group-hover:text-[#3B82F6]`}`}>
            <TargetIcon />
          </div>
          {!isCollapsed && <span className="truncate">CASE STUDIES</span>}
        </Link>

        {/* 5. Rule Builder (everyone: users manage their own rules, admins manage core and shared rules) */}
        {currentUser && (
          <Link
            to={adsbPath('/rule-builder')}
            className={`adsb-nav-link ${isCollapsed ? 'justify-center w-10 h-10 mx-auto' : 'gap-3.5 px-4 py-3 w-full'} text-[13px] font-sans font-semibold tracking-wide relative group ${
              isCurrent(adsbPath('/rule-builder')) ? 'adsb-nav-link-active' : ''
            }`}
            title="Rule Builder"
          >
            {isCurrent(adsbPath('/rule-builder')) && (
              <span className={`absolute left-0 ${isCollapsed ? 'top-1.5 bottom-1.5' : 'top-2 bottom-2'} w-1 bg-[#3B82F6] rounded-r shadow-[0_0_8px_#3B82F6]`} />
            )}
            <div className={`p-0.5 transition-colors ${isCurrent(adsbPath('/rule-builder')) ? 'text-[#3B82F6]' : `${iconColor} group-hover:text-[#3B82F6]`}`}>
              <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                <path d="M12 20h9" />
                <path d="M16.5 3.5a2.121 2.121 0 0 1 3 3L7 19l-4 1 1-4L16.5 3.5z" />
              </svg>
            </div>
            {!isCollapsed && <span className="truncate">RULE BUILDER</span>}
          </Link>
        )}

        {/* 6. Watchlist (route /user-preferences) */}
        <Link
          to={adsbPath('/user-preferences')}
          className={`adsb-nav-link ${isCollapsed ? 'justify-center w-10 h-10 mx-auto' : 'gap-3.5 px-4 py-3 w-full'} text-[13px] font-sans font-semibold tracking-wide relative group ${
            isCurrent(adsbPath('/user-preferences')) ? 'adsb-nav-link-active' : ''
          }`}
          title="Watchlist"
        >
          {isCurrent(adsbPath('/user-preferences')) && (
            <span className={`absolute left-0 ${isCollapsed ? 'top-1.5 bottom-1.5' : 'top-2 bottom-2'} w-1 bg-amber-500 rounded-r shadow-[0_0_8px_rgba(245,158,11,0.5)]`} />
          )}
          <div className={`p-0.5 transition-colors ${isCurrent(adsbPath('/user-preferences')) ? 'text-amber-400' : `${iconColor} group-hover:text-amber-400`}`}>
            <SettingsIcon />
          </div>
          {!isCollapsed && <span className="truncate">WATCHLIST</span>}
        </Link>

        {/* 7. Help Documentation */}
        <Link
          to={adsbPath('/help')}
          className={`adsb-nav-link ${isCollapsed ? 'justify-center w-10 h-10 mx-auto' : 'gap-3.5 px-4 py-3 w-full'} text-[13px] font-sans font-semibold tracking-wide relative group ${
            isCurrent(adsbPath('/help')) ? 'adsb-nav-link-active' : ''
          }`}
          title="Help & User Documentation"
        >
          {isCurrent(adsbPath('/help')) && (
            <span className={`absolute left-0 ${isCollapsed ? 'top-1.5 bottom-1.5' : 'top-2 bottom-2'} w-1 bg-[#3B82F6] rounded-r shadow-[0_0_8px_#3B82F6]`} />
          )}
          <div className={`p-0.5 transition-colors ${isCurrent(adsbPath('/help')) ? 'text-[#3B82F6]' : `${iconColor} group-hover:text-[#3B82F6]`}`}>
            <HelpIcon />
          </div>
          {!isCollapsed && <span className="truncate">HELP</span>}
        </Link>
      </div>

      {/* Footer Classification Tag */}
      {!isCollapsed ? (
        <div className={`p-2.5 border-t text-center ${isDark ? 'border-[#1A2C4D] bg-[#070D1E]' : 'border-blue-100 bg-blue-100/40'}`}>
          <span className="text-[9px] font-sans font-semibold text-[#3B82F6] tracking-widest uppercase">
            OSINT // DEFENCE
          </span>
        </div>
      ) : (
        <div className={`py-2 border-t flex justify-center text-[8px] font-sans ${isDark ? 'border-[#1A2C4D] text-slate-500' : 'border-blue-100 text-blue-400'}`}>
          •
        </div>
      )}
    </aside>
  );
}
