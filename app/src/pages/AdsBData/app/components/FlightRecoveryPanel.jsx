import React, { useState, useEffect, useRef, useMemo } from 'react';
import { useNavigate } from 'react-router-dom';
import { ADSB_API_BASE, adsbAuthHeaders } from '../apiBase';
import { adsbPath } from '../routes';
import { useFlight } from '../context/FlightContext';
import DateInput from '../../../../components/DateInput';

function formatIndianDate(dateStr) {
  if (!dateStr || dateStr === 'N/A') return 'N/A';
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(dateStr).trim());
  if (!m) return dateStr;
  return `${m[3]}/${m[2]}/${m[1]}`;
}

export default function FlightRecoveryPanel({ isDark, t, authUser }) {
  const navigate = useNavigate();
  const { selectFlight, setSidebarMode, setSearchQuery } = useFlight();
  const isAdmin = authUser?.role === 'admin';
  const todayUtc = new Date().toISOString().split('T')[0];

  // Navigation view: 'recover' | 'my_recoveries' | 'approvals' | 'audit_logs'
  const [activeView, setActiveView] = useState('recover');

  // Credit balance state (Admin only)
  const [credits, setCredits] = useState({
    credits_remaining: 665248,
    total_recovered_flights: 0,
    total_credits_spent: 0,
    loading: false
  });

  // User Quota & Daily allowance state
  const [userQuota, setUserQuota] = useState({
    is_admin: isAdmin,
    daily_allowance: 1,
    used_today: 0,
    remaining_instant_today: 1,
    can_instant_ingest: true,
    pending_count: 0
  });

  // Search form state
  const [query, setQuery] = useState('');
  const [dateMode, setDateMode] = useState('single'); // 'single' | 'range'
  const [date, setDate] = useState(() => {
    const d = new Date();
    d.setDate(d.getDate() - 1);
    const dStr = d.toISOString().split('T')[0];
    return dStr > todayUtc ? todayUtc : dStr;
  });
  const [startDate, setStartDate] = useState(() => {
    const d = new Date();
    d.setDate(d.getDate() - 2);
    const dStr = d.toISOString().split('T')[0];
    return dStr > todayUtc ? todayUtc : dStr;
  });
  const [endDate, setEndDate] = useState(() => todayUtc);

  const [searching, setSearching] = useState(false);
  const [searchResult, setSearchResult] = useState(null); // { found: bool, message: str, flights: [] }

  // Ingestion & Approval state
  const [ingestingId, setIngestingId] = useState(null);
  const [requestingApprovalId, setRequestingApprovalId] = useState(null);
  const [ingestSuccess, setIngestSuccess] = useState(null);
  const [errorMessage, setErrorMessage] = useState(null);

  // My Recoveries state (Available to all users)
  const [myRecoveries, setMyRecoveries] = useState([]);
  const [loadingRecoveries, setLoadingRecoveries] = useState(false);
  const [showAllRecoveries, setShowAllRecoveries] = useState(false); // Admin toggle
  const [updatingId, setUpdatingId] = useState(null);
  const [actionMessage, setActionMessage] = useState(null);

  // Pending approvals state (Admin only)
  const [pendingApprovals, setPendingApprovals] = useState([]);
  const [approvalHistory, setApprovalHistory] = useState([]);
  const [approvalSubFilter, setApprovalSubFilter] = useState('all'); // 'all' | 'pending' | 'approved' | 'rejected'
  const [loadingApprovals, setLoadingApprovals] = useState(false);
  const [approvingId, setApprovingId] = useState(null);
  const [rejectingId, setRejectingId] = useState(null);

  // Audit logs state (Admin only)
  const [auditLogs, setAuditLogs] = useState([]);
  const [loadingLogs, setLoadingLogs] = useState(false);

  // Fetch credits (Admin only)
  const fetchCredits = async () => {
    if (!isAdmin) return;
    setCredits(prev => ({ ...prev, loading: true }));
    try {
      const res = await fetch(`${ADSB_API_BASE}/fr24/credits`, {
        headers: adsbAuthHeaders()
      });
      if (res.ok) {
        const data = await res.json();
        if (data.is_admin) {
          setCredits({
            credits_remaining: data.credits_remaining ?? 665248,
            total_recovered_flights: data.total_recovered_flights ?? 0,
            total_credits_spent: data.total_credits_spent ?? 0,
            loading: false
          });
        }
      }
    } catch (err) {
      console.error('Failed to fetch FR24 credits:', err);
    } finally {
      setCredits(prev => ({ ...prev, loading: false }));
    }
  };

  // Fetch user quota & allowance status
  const fetchUserQuota = async () => {
    try {
      const res = await fetch(`${ADSB_API_BASE}/fr24/user-quota`, {
        headers: adsbAuthHeaders()
      });
      if (res.ok) {
        const data = await res.json();
        setUserQuota(data);
      }
    } catch (err) {
      console.error('Failed to fetch user FR24 quota:', err);
    }
  };

  // Fetch user's recovered flights
  const fetchMyRecoveries = async () => {
    setLoadingRecoveries(true);
    try {
      const url = `${ADSB_API_BASE}/fr24/my-recoveries${isAdmin && showAllRecoveries ? '?all_users=true' : ''}`;
      const res = await fetch(url, { headers: adsbAuthHeaders() });
      if (res.ok) {
        const data = await res.json();
        setMyRecoveries(data.recoveries || []);
      }
    } catch (err) {
      console.error('Failed to fetch user recoveries:', err);
    } finally {
      setLoadingRecoveries(false);
    }
  };

  // Fetch pending approvals & approval history (Admin only)
  const fetchPendingApprovals = async () => {
    if (!isAdmin) return;
    setLoadingApprovals(true);
    try {
      const res = await fetch(`${ADSB_API_BASE}/fr24/pending-approvals`, {
        headers: adsbAuthHeaders()
      });
      if (res.ok) {
        const data = await res.json();
        setPendingApprovals(data.pending_approvals || []);
        setApprovalHistory(data.approval_history || []);
      }
    } catch (err) {
      console.error('Failed to fetch pending approvals:', err);
    } finally {
      setLoadingApprovals(false);
    }
  };

  // Fetch audit logs (Admin only)
  const fetchAuditLogs = async () => {
    if (!isAdmin) return;
    setLoadingLogs(true);
    try {
      const res = await fetch(`${ADSB_API_BASE}/fr24/audit-logs`, {
        headers: adsbAuthHeaders()
      });
      if (res.ok) {
        const data = await res.json();
        setAuditLogs(data.logs || []);
      }
    } catch (err) {
      console.error('Failed to fetch FR24 audit logs:', err);
    } finally {
      setLoadingLogs(false);
    }
  };

  // Initial load
  useEffect(() => {
    fetchMyRecoveries();
    fetchUserQuota();
    if (isAdmin) {
      fetchCredits();
      fetchPendingApprovals();
      if (activeView === 'audit_logs') {
        fetchAuditLogs();
      } else if (activeView === 'approvals') {
        fetchPendingApprovals();
      }
    }
  }, [isAdmin, activeView, showAllRecoveries]);

  // Date range handlers with max 3 days constraint & freezing future dates
  const handleStartDateChange = (newStart) => {
    if (newStart > todayUtc) newStart = todayUtc;
    setStartDate(newStart);
    if (endDate) {
      if (endDate < newStart) {
        setEndDate(newStart);
      } else {
        const diffDays = (new Date(endDate) - new Date(newStart)) / 86400000;
        if (diffDays > 2) {
          const maxEnd = new Date(newStart);
          maxEnd.setDate(maxEnd.getDate() + 2);
          const maxEndStr = maxEnd.toISOString().split('T')[0];
          setEndDate(maxEndStr > todayUtc ? todayUtc : maxEndStr);
        }
      }
    }
  };

  const handleEndDateChange = (newEnd) => {
    if (newEnd > todayUtc) newEnd = todayUtc;
    if (startDate) {
      if (newEnd < startDate) {
        setStartDate(newEnd);
      } else {
        const diffDays = (new Date(newEnd) - new Date(startDate)) / 86400000;
        if (diffDays > 2) {
          const newStart = new Date(newEnd);
          newStart.setDate(newStart.getDate() - 2);
          setStartDate(newStart.toISOString().split('T')[0]);
        }
      }
    }
    setEndDate(newEnd);
  };

  // Handle Search
  const handleSearch = async (e) => {
    if (e) e.preventDefault();
    if (!query.trim()) {
      setErrorMessage('Please enter an aircraft callsign, registration or ICAO hex.');
      return;
    }

    if (dateMode === 'single') {
      if (!date) {
        setErrorMessage('Please select a valid date.');
        return;
      }
      if (date > todayUtc) {
        setErrorMessage('Cannot search future dates. Future dates are frozen.');
        return;
      }
    } else {
      if (!startDate || !endDate) {
        setErrorMessage('Please select both start date and end date.');
        return;
      }
      if (startDate > todayUtc || endDate > todayUtc) {
        setErrorMessage('Cannot search future dates. Future dates are frozen.');
        return;
      }
      if (startDate > endDate) {
        setErrorMessage('Start date cannot be after end date.');
        return;
      }
      const diffDays = (new Date(endDate) - new Date(startDate)) / 86400000;
      if (diffDays > 2) {
        setErrorMessage('Date range cannot exceed 3 days to protect FR24 API credit balance.');
        return;
      }
    }

    setSearching(true);
    setErrorMessage(null);
    setSearchResult(null);
    setIngestSuccess(null);
    setActionMessage(null);

    try {
      const payload = dateMode === 'single'
        ? { query: query.trim(), date }
        : { query: query.trim(), start_date: startDate, end_date: endDate };

      const res = await fetch(`${ADSB_API_BASE}/fr24/search`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', ...adsbAuthHeaders() },
        body: JSON.stringify(payload)
      });

      const data = await res.json();
      if (!res.ok) {
        setErrorMessage(data.detail || data.message || 'Error communicating with Flightradar24 service.');
      } else {
        setSearchResult(data);
        if (isAdmin && data.credits_remaining !== undefined && data.credits_remaining !== null) {
          setCredits(prev => ({ ...prev, credits_remaining: data.credits_remaining }));
        }
        fetchUserQuota();
      }
    } catch (err) {
      console.error('FR24 search error:', err);
      setErrorMessage('Network or server error while querying Flightradar24.');
    } finally {
      setSearching(false);
    }
  };

  // Handle Ingest
  const handleIngest = async (flight) => {
    setIngestingId(flight.flight_id);
    setErrorMessage(null);
    setActionMessage(null);

    try {
      const flightDate = flight.flight_date || date;
      const res = await fetch(`${ADSB_API_BASE}/fr24/ingest`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', ...adsbAuthHeaders() },
        body: JSON.stringify({
          flight_id: flight.flight_id,
          registration: flight.registration,
          hex: flight.hex,
          callsign: flight.callsign,
          aircraft_type: flight.aircraft_type,
          route: flight.route,
          date: flightDate
        })
      });

      const data = await res.json();
      if (!res.ok) {
        setErrorMessage(data.detail || data.message || 'Failed to ingest flight track.');
      } else {
        setIngestSuccess(data);
        fetchMyRecoveries();
        fetchUserQuota();
        if (isAdmin) {
          if (data.credits_remaining !== undefined && data.credits_remaining !== null) {
            setCredits(prev => ({
              ...prev,
              credits_remaining: data.credits_remaining,
              total_recovered_flights: prev.total_recovered_flights + 1,
              total_credits_spent: prev.total_credits_spent + 40
            }));
          }
          fetchCredits();
        }
      }
    } catch (err) {
      console.error('FR24 ingest error:', err);
      setErrorMessage('Network or server error while ingesting flight trajectory.');
    } finally {
      setIngestingId(null);
    }
  };

  // Handle Request Approval (For non-admin users after using 1 free flight)
  const handleRequestApproval = async (flight) => {
    setRequestingApprovalId(flight.flight_id);
    setErrorMessage(null);
    setActionMessage(null);

    try {
      const flightDate = flight.flight_date || date;
      const res = await fetch(`${ADSB_API_BASE}/fr24/request-approval`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', ...adsbAuthHeaders() },
        body: JSON.stringify({
          flight_id: flight.flight_id,
          registration: flight.registration,
          hex: flight.hex,
          callsign: flight.callsign,
          aircraft_type: flight.aircraft_type,
          route: flight.route,
          date: flightDate
        })
      });

      const data = await res.json();
      if (!res.ok) {
        setErrorMessage(data.detail || data.message || 'Failed to submit approval request.');
      } else {
        setActionMessage({
          type: 'success',
          text: data.message || `Approval request submitted for ${flight.registration || flight.flight_id}. Administrators have been notified.`
        });
        setSearchResult(prev => {
          if (!prev || !prev.flights) return prev;
          return {
            ...prev,
            flights: prev.flights.map(item =>
              item.flight_id === flight.flight_id
                ? { ...item, approval_pending: true }
                : item
            )
          };
        });
        fetchUserQuota();
        fetchMyRecoveries();
        if (isAdmin) fetchPendingApprovals();
      }
    } catch (err) {
      console.error('Request approval error:', err);
      setErrorMessage('Network or server error while requesting administrator approval.');
    } finally {
      setRequestingApprovalId(null);
    }
  };

  // Handle Admin Approve Request
  const handleApproveRequest = async (requestId) => {
    setApprovingId(requestId);
    setActionMessage(null);
    try {
      const res = await fetch(`${ADSB_API_BASE}/fr24/approve`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', ...adsbAuthHeaders() },
        body: JSON.stringify({ request_id: requestId })
      });
      const data = await res.json();
      if (!res.ok) {
        setActionMessage({
          type: 'error',
          text: data.detail || data.message || 'Failed to approve flight recovery request.'
        });
      } else {
        setActionMessage({
          type: 'success',
          text: data.message || 'Flight trajectory approved and ingested successfully into Fortress!'
        });
        fetchPendingApprovals();
        fetchMyRecoveries();
        fetchCredits();
        fetchUserQuota();
      }
    } catch (err) {
      console.error('Approve error:', err);
      setActionMessage({
        type: 'error',
        text: 'Network error while approving request.'
      });
    } finally {
      setApprovingId(null);
    }
  };

  // Handle Admin Reject Request
  const handleRejectRequest = async (requestId) => {
    setRejectingId(requestId);
    setActionMessage(null);
    try {
      const res = await fetch(`${ADSB_API_BASE}/fr24/reject`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', ...adsbAuthHeaders() },
        body: JSON.stringify({ request_id: requestId, reason: 'Rejected by administrator' })
      });
      const data = await res.json();
      if (!res.ok) {
        setActionMessage({
          type: 'error',
          text: data.detail || data.message || 'Failed to reject request.'
        });
      } else {
        setActionMessage({
          type: 'success',
          text: data.message || 'Flight recovery request rejected.'
        });
        fetchPendingApprovals();
        fetchUserQuota();
      }
    } catch (err) {
      console.error('Reject error:', err);
      setActionMessage({
        type: 'error',
        text: 'Network error while rejecting request.'
      });
    } finally {
      setRejectingId(null);
    }
  };

  // 1-Click Track on Map
  const handleTrackOnMap = (item) => {
    const hex = (item.aircraft_hex || item.hex || item.aircraft_reg || item.callsign || '').toUpperCase();
    if (!hex) return;
    const flightObj = {
      id: hex,
      hex: hex,
      callsign: item.callsign || item.aircraft_reg || hex,
      registration: item.aircraft_reg || item.registration || hex,
      aircraft_type: item.aircraft_type || 'Unknown',
      route: item.route || 'N/A',
    };
    if (typeof selectFlight === 'function') {
      selectFlight(hex, flightObj);
    }
    if (typeof setSidebarMode === 'function') {
      setSidebarMode('hist');
    }
    if (typeof setSearchQuery === 'function') {
      setSearchQuery(item.aircraft_reg || hex);
    }
    navigate(adsbPath(`/?hex=${encodeURIComponent(hex)}`));
  };

  // Re-fetch / Update Waypoints
  const handleRefetch = async (item) => {
    setUpdatingId(item.id || item.flight_id);
    setActionMessage(null);
    try {
      const res = await fetch(`${ADSB_API_BASE}/fr24/ingest`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', ...adsbAuthHeaders() },
        body: JSON.stringify({
          flight_id: item.flight_id,
          registration: item.aircraft_reg,
          hex: item.aircraft_hex,
          callsign: item.callsign,
          aircraft_type: item.aircraft_type,
          route: item.route,
          date: item.target_date
        })
      });

      const data = await res.json();
      if (!res.ok) {
        setActionMessage({
          type: 'error',
          text: data.detail || data.message || 'Failed to update flight track.'
        });
      } else {
        setActionMessage({
          type: 'success',
          text: data.message || `Trajectory updated: ${data.waypoints_count} waypoints recorded.`
        });
        fetchMyRecoveries();
        if (isAdmin) fetchCredits();
      }
    } catch (err) {
      console.error('FR24 update error:', err);
      setActionMessage({
        type: 'error',
        text: 'Network or server error while re-fetching flight coordinates.'
      });
    } finally {
      setUpdatingId(null);
    }
  };

  const formatUtcTime = (isoStr) => {
    if (!isoStr) return 'N/A';
    try {
      const d = new Date(isoStr);
      return `${d.getUTCHours().toString().padStart(2, '0')}:${d.getUTCMinutes().toString().padStart(2, '0')} UTC`;
    } catch {
      return isoStr;
    }
  };

  // Approval history filtering & counts
  const approvedHistoryCount = useMemo(
    () => approvalHistory.filter((h) => h.status === 'success').length,
    [approvalHistory]
  );
  const rejectedHistoryCount = useMemo(
    () => approvalHistory.filter((h) => h.status === 'rejected').length,
    [approvalHistory]
  );
  const displayedApprovalHistory = useMemo(() => {
    if (approvalSubFilter === 'approved') {
      return approvalHistory.filter((h) => h.status === 'success');
    }
    if (approvalSubFilter === 'rejected') {
      return approvalHistory.filter((h) => h.status === 'rejected');
    }
    return approvalHistory;
  }, [approvalHistory, approvalSubFilter]);

  return (
    <div className="space-y-6 animate-fadeIn">
      {/* ══════════════════════════════════════════════════════════════════════════
          ADMIN ONLY: CREDITS BAR
          ══════════════════════════════════════════════════════════════════════════ */}
      {isAdmin && (
        <div className={`p-4 rounded-xl border flex flex-col md:flex-row items-start md:items-center justify-between gap-4 ${isDark ? 'bg-[#0b132b]/80 border-cyan-900/50' : 'bg-cyan-50/70 border-cyan-200'}`}>
          <div className="flex flex-wrap items-center gap-6">
            <div className="flex items-center gap-3">
              <div className="w-10 h-10 rounded-lg bg-cyan-500/20 text-cyan-400 flex items-center justify-center text-xl font-bold border border-cyan-500/30">
                💳
              </div>
              <div>
                <div className={`text-[11px] font-semibold tracking-wider uppercase ${isDark ? 'text-cyan-400' : 'text-cyan-800'}`}>
                  FR24 API Credit Balance (Admin View)
                </div>
                <div className={`text-2xl font-black font-mono tracking-tight ${isDark ? 'text-white' : 'text-slate-900'}`}>
                  {credits.credits_remaining.toLocaleString()} <span className="text-xs font-normal text-cyan-500 font-sans">credits</span>
                </div>
              </div>
            </div>

            <div className={`h-8 w-px hidden md:block ${isDark ? 'bg-cyan-900/40' : 'bg-cyan-200'}`} />

            <div className="flex items-center gap-6 text-xs">
              <div>
                <span className={t.muted}>Recovered Sorties: </span>
                <span className="font-bold font-mono text-emerald-400">{credits.total_recovered_flights}</span>
              </div>
              <div>
                <span className={t.muted}>Credits Spent: </span>
                <span className="font-bold font-mono text-amber-400">{credits.total_credits_spent.toLocaleString()}</span>
              </div>
            </div>
          </div>

          <button
            onClick={fetchCredits}
            title="Refresh credit balance"
            className={`p-1.5 rounded-lg border text-xs transition-colors self-end md:self-auto ${isDark ? 'bg-slate-800 text-slate-300 border-slate-700 hover:bg-slate-700' : 'bg-white text-slate-700 border-slate-300 hover:bg-slate-100'}`}
          >
            <svg className={`w-4 h-4 ${credits.loading ? 'animate-spin' : ''}`} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
              <polyline points="23 4 23 10 17 10" /><polyline points="1 20 1 14 7 14" />
              <path d="M3.51 9a9 9 0 0 1 14.85-3.36L23 10M1 14l4.64 4.36A9 9 0 0 0 20.49 15" />
            </svg>
          </button>
        </div>
      )}

      {/* ══════════════════════════════════════════════════════════════════════════
          TOP SUB-NAVIGATION TABS (All Users & Admin)
          ══════════════════════════════════════════════════════════════════════════ */}
      <div className="flex flex-wrap items-center justify-between gap-3 border-b pb-3 border-slate-700/40">
        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={() => setActiveView('recover')}
            className={`px-4 py-2 rounded-lg text-xs font-bold transition-all flex items-center gap-2 ${
              activeView === 'recover'
                ? 'bg-cyan-600 text-white shadow-md shadow-cyan-600/30'
                : t.tabInactive
            }`}
          >
            <span>🛰️</span>
            <span>Recover Flight</span>
          </button>

          <button
            type="button"
            onClick={() => { setActiveView('my_recoveries'); fetchMyRecoveries(); }}
            className={`px-4 py-2 rounded-lg text-xs font-bold transition-all flex items-center gap-2 ${
              activeView === 'my_recoveries'
                ? 'bg-emerald-600 text-white shadow-md shadow-emerald-600/30'
                : t.tabInactive
            }`}
          >
            <span>✈️</span>
            <span>My Recovered Flights</span>
            {myRecoveries.length > 0 && (
              <span className={`px-2 py-0.2 rounded-full text-[10px] font-mono font-bold ${
                activeView === 'my_recoveries' ? 'bg-emerald-800 text-white' : 'bg-emerald-500/20 text-emerald-300'
              }`}>
                {myRecoveries.length}
              </span>
            )}
          </button>

          {isAdmin && (
            <button
              type="button"
              onClick={() => { setActiveView('approvals'); fetchPendingApprovals(); }}
              className={`px-4 py-2 rounded-lg text-xs font-bold transition-all flex items-center gap-2 ${
                activeView === 'approvals'
                  ? 'bg-amber-600 text-white shadow-md shadow-amber-600/30'
                  : t.tabInactive
              }`}
            >
              <span>🛡️</span>
              <span>Approvals</span>
              {pendingApprovals.length > 0 && (
                <span className="px-2 py-0.2 rounded-full text-[10px] font-mono font-bold bg-amber-400 text-black animate-pulse">
                  {pendingApprovals.length}
                </span>
              )}
            </button>
          )}

          {isAdmin && (
            <button
              type="button"
              onClick={() => { setActiveView('audit_logs'); fetchAuditLogs(); }}
              className={`px-4 py-2 rounded-lg text-xs font-bold transition-all flex items-center gap-2 ${
                activeView === 'audit_logs'
                  ? 'bg-purple-600 text-white shadow-md shadow-purple-600/30'
                  : t.tabInactive
              }`}
            >
              <span>📋</span>
              <span>Audit Trail (Admin)</span>
            </button>
          )}
        </div>

        {activeView === 'my_recoveries' && (
          <div className="flex items-center gap-3">
            {isAdmin && (
              <label className="flex items-center gap-2 text-xs cursor-pointer select-none">
                <input
                  type="checkbox"
                  checked={showAllRecoveries}
                  onChange={(e) => setShowAllRecoveries(e.target.checked)}
                  className="rounded border-slate-700 text-cyan-600 focus:ring-0"
                />
                <span className={t.muted}>Show All Operators</span>
              </label>
            )}
            <button
              onClick={fetchMyRecoveries}
              className={`flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs border font-semibold ${isDark ? 'bg-slate-800 hover:bg-slate-700 text-slate-200 border-slate-700' : 'bg-slate-100 hover:bg-slate-200 text-slate-700 border-slate-300'}`}
            >
              <svg className={`w-3.5 h-3.5 ${loadingRecoveries ? 'animate-spin' : ''}`} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
                <polyline points="23 4 23 10 17 10" /><polyline points="1 20 1 14 7 14" />
                <path d="M3.51 9a9 9 0 0 1 14.85-3.36L23 10M1 14l4.64 4.36A9 9 0 0 0 20.49 15" />
              </svg>
              <span>Refresh</span>
            </button>
          </div>
        )}
      </div>

      {/* Global Notification Banner */}
      {actionMessage && (
        <div className={`p-4 rounded-xl border flex items-center justify-between gap-3 text-xs animate-fadeIn ${
          actionMessage.type === 'success'
            ? 'border-emerald-500/40 bg-emerald-500/10 text-emerald-300'
            : 'border-red-500/40 bg-red-500/10 text-red-300'
        }`}>
          <div className="flex items-center gap-2">
            <span>{actionMessage.type === 'success' ? '✅' : '⚠️'}</span>
            <span>{actionMessage.text}</span>
          </div>
          <button
            onClick={() => setActionMessage(null)}
            className="text-slate-400 hover:text-white text-xs px-2 py-0.5"
          >
            ✕
          </button>
        </div>
      )}

      {/* ══════════════════════════════════════════════════════════════════════════
          VIEW 1: RECOVER FLIGHT (Search & Ingest)
          ══════════════════════════════════════════════════════════════════════════ */}
      {activeView === 'recover' && (
        <div className="space-y-6">
          {/* Information Notice */}
          <div className={`p-4 rounded-xl border flex items-start gap-3 ${isDark ? 'bg-[#070D22] border-slate-800' : 'bg-slate-50 border-slate-200'}`}>
            <span className="text-xl">🛰️</span>
            <div className="text-xs space-y-1">
              <div className={`font-semibold ${t.heading}`}>
                On-Demand Flight Recovery & Trajectory Reconstruction
              </div>
              <p className={t.muted}>
                Recover missing flights and GPS waypoint trajectories directly from Flightradar24.
                Enter the aircraft registration, callsign or ICAO hex along with the mission date to search, preview, and ingest the track permanently into Fortress.
              </p>
            </div>
          </div>

          {/* User Daily Quota Banner (Non-Admin View) */}
          {!isAdmin && (
            <div className={`p-4 rounded-xl border flex flex-col sm:flex-row items-start sm:items-center justify-between gap-3 text-xs ${
              userQuota.remaining_instant_today > 0
                ? 'bg-cyan-950/40 border-cyan-800/60 text-cyan-200'
                : 'bg-amber-950/40 border-amber-800/60 text-amber-200'
            }`}>
              <div className="flex items-center gap-3">
                <span className="text-xl">{userQuota.remaining_instant_today > 0 ? '⚡' : '🛡️'}</span>
                <div>
                  <div className="font-bold flex items-center gap-2">
                    <span>Daily Instant Recovery Allowance:</span>
                    <span className={`px-2 py-0.5 rounded text-[11px] font-mono font-bold ${
                      userQuota.remaining_instant_today > 0 ? 'bg-cyan-500/20 text-cyan-300' : 'bg-amber-500/20 text-amber-300'
                    }`}>
                      {userQuota.used_today}/1 Used Today
                    </span>
                  </div>
                  <p className="text-[11px] text-slate-400 mt-0.5">
                    {userQuota.remaining_instant_today > 0
                      ? 'You have 1 instant flight recovery available today without needing Administrator approval.'
                      : 'Your 1-flight instant allowance has been used today. Additional recoveries require Administrator approval.'}
                  </p>
                </div>
              </div>
              {userQuota.pending_count > 0 && (
                <span className="px-2.5 py-1 rounded-md bg-amber-500/20 border border-amber-500/40 text-amber-300 font-semibold text-[11px] whitespace-nowrap">
                  ⏳ {userQuota.pending_count} Pending Approval
                </span>
              )}
            </div>
          )}

          {/* Search Card */}
          <div className={`p-5 rounded-xl border ${t.card}`}>
            {/* Search Mode Toggle */}
            <div className="flex items-center gap-2 mb-4">
              <span className={`text-[11px] font-semibold uppercase tracking-wider ${t.muted}`}>Search Mode:</span>
              <button
                type="button"
                onClick={() => setDateMode('single')}
                className={`px-3 py-1 rounded-md text-xs font-semibold transition-all ${
                  dateMode === 'single'
                    ? 'bg-cyan-600 text-white shadow-sm'
                    : 'bg-slate-800/80 text-slate-400 hover:text-slate-200 border border-slate-700/60'
                }`}
              >
                Single Date
              </button>
              <button
                type="button"
                onClick={() => setDateMode('range')}
                className={`px-3 py-1 rounded-md text-xs font-semibold transition-all ${
                  dateMode === 'range'
                    ? 'bg-cyan-600 text-white shadow-sm'
                    : 'bg-slate-800/80 text-slate-400 hover:text-slate-200 border border-slate-700/60'
                }`}
              >
                Date Range (Max 3 Days)
              </button>
            </div>

            <form onSubmit={handleSearch} className="grid grid-cols-1 md:grid-cols-12 gap-4 items-end">
              <div className="md:col-span-5 space-y-1.5">
                <label className={`block text-xs font-semibold uppercase tracking-wider ${t.muted}`}>
                  Aircraft Identifier <span className="text-red-400">*</span>
                </label>
                <div className="relative">
                  <input
                    type="text"
                    value={query}
                    onChange={(e) => setQuery(e.target.value)}
                    placeholder="Registration / Callsign / Hex (e.g. S3-VHT, S3-VHQ, 702C33, N864GT)"
                    className={`w-full px-3.5 py-2.5 rounded-lg border text-sm font-mono transition-colors focus:outline-none focus:ring-2 focus:ring-cyan-500/50 ${t.input}`}
                  />
                </div>
              </div>

              {dateMode === 'single' ? (
                <div className="md:col-span-4 space-y-1.5">
                  <div className="flex items-center justify-between">
                    <label className={`block text-xs font-semibold uppercase tracking-wider ${t.muted}`}>
                      Mission Date (UTC) <span className="text-red-400">*</span>
                    </label>
                    <span className="text-[10px] text-slate-400">Future frozen</span>
                  </div>
                  <DateInput
                    type="date"
                    value={date}
                    max={todayUtc}
                    onChange={(e) => {
                      let val = e.target.value;
                      if (val > todayUtc) val = todayUtc;
                      setDate(val);
                    }}
                    className={`w-full px-3.5 py-2.5 rounded-lg border text-sm transition-colors focus:outline-none focus:ring-2 focus:ring-cyan-500/50 ${t.input}`}
                  />
                </div>
              ) : (
                <div className="md:col-span-4 grid grid-cols-2 gap-2">
                  <div className="space-y-1.5">
                    <label className={`block text-xs font-semibold uppercase tracking-wider ${t.muted}`}>
                      Start Date <span className="text-red-400">*</span>
                    </label>
                    <DateInput
                      type="date"
                      value={startDate}
                      max={todayUtc}
                      onChange={(e) => handleStartDateChange(e.target.value)}
                      className={`w-full px-2.5 py-2 rounded-lg border text-xs transition-colors focus:outline-none focus:ring-2 focus:ring-cyan-500/50 ${t.input}`}
                    />
                  </div>
                  <div className="space-y-1.5">
                    <label className={`block text-xs font-semibold uppercase tracking-wider ${t.muted}`}>
                      End Date <span className="text-red-400">*</span>
                    </label>
                    <DateInput
                      type="date"
                      value={endDate}
                      min={startDate}
                      max={todayUtc}
                      onChange={(e) => handleEndDateChange(e.target.value)}
                      className={`w-full px-2.5 py-2 rounded-lg border text-xs transition-colors focus:outline-none focus:ring-2 focus:ring-cyan-500/50 ${t.input}`}
                    />
                  </div>
                </div>
              )}

              <div className="md:col-span-3">
                <button
                  type="submit"
                  disabled={searching || !query.trim()}
                  className={`w-full py-2.5 px-4 rounded-lg font-bold text-xs uppercase tracking-wider transition-all flex items-center justify-center gap-2 ${
                    searching || !query.trim()
                      ? 'bg-slate-700/50 text-slate-400 cursor-not-allowed'
                      : 'bg-cyan-600 hover:bg-cyan-500 text-white shadow-lg shadow-cyan-600/30'
                  }`}
                >
                  {searching ? (
                    <>
                      <svg className="w-4 h-4 animate-spin" viewBox="0 0 24 24" fill="none" stroke="currentColor">
                        <circle className="opacity-25" cx="12" cy="12" r="10" strokeWidth="4" />
                        <path className="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8v8H4z" />
                      </svg>
                      <span>Searching FR24...</span>
                    </>
                  ) : (
                    <>
                      <span>🔍</span>
                      <span>Search Flight</span>
                    </>
                  )}
                </button>
              </div>

              {dateMode === 'range' && (
                <div className="md:col-span-12 text-[11px] text-cyan-400/90 flex items-center gap-1.5 pt-1">
                  <span>ℹ️</span>
                  <span>Date range is limited to maximum 3 days to preserve FR24 API credits ({startDate} to {endDate}).</span>
                </div>
              )}
            </form>
          </div>

          {/* Error Message */}
          {errorMessage && (
            <div className="p-4 rounded-xl border border-red-500/40 bg-red-500/10 text-red-300 text-xs flex items-center gap-2">
              <span className="text-base">⚠️</span>
              <span>{errorMessage}</span>
            </div>
          )}

          {/* Search Result: NO DATA FOUND CASE */}
          {searchResult && !searchResult.found && (
            <div className={`p-5 rounded-xl border border-amber-500/40 bg-amber-500/10 space-y-2`}>
              <div className="flex items-center gap-2 text-amber-400 font-bold text-sm">
                <span>⚠️</span>
                <span>No Flight Data Found on Flightradar24</span>
              </div>
              <p className={`text-xs ${isDark ? 'text-amber-200/80' : 'text-amber-900'}`}>
                {searchResult.message}
              </p>
              <div className={`text-[11px] mt-2 pt-2 border-t border-amber-500/20 ${t.muted}`}>
                Tip: Verify that the date matches the flight mission, or check if the aircraft operated under its 6-character ICAO Hex address (e.g., <code className="font-mono text-cyan-400">702C33</code>).
              </div>
            </div>
          )}

          {/* Search Result: FLIGHT FOUND PREVIEW CARD */}
          {searchResult && searchResult.found && (
            <div className="space-y-4">
              <div className="flex items-center justify-between">
                <h3 className={`text-xs font-bold uppercase tracking-wider flex items-center gap-2 ${t.heading}`}>
                  <span className="w-2 h-2 rounded-full bg-emerald-400 animate-ping" />
                  Flightradar24 Match Found ({searchResult.count} {searchResult.count === 1 ? 'Flight' : 'Flights'})
                </h3>
              </div>

              <div className="grid grid-cols-1 gap-4">
                {searchResult.flights.map((f, idx) => (
                  <div key={f.flight_id || idx} className={`p-5 rounded-xl border transition-all ${t.card} hover:border-cyan-500/40`}>
                    <div className="flex flex-col md:flex-row md:items-center justify-between gap-4">
                      {/* Left: Flight Details */}
                      <div className="space-y-2">
                        <div className="flex flex-wrap items-center gap-3">
                          <span className="px-2.5 py-1 rounded-md bg-cyan-500/10 border border-cyan-500/30 text-cyan-400 font-mono font-bold text-sm">
                            {f.registration || 'NO REG'}
                          </span>
                          {f.callsign && (
                            <span className="text-xs font-mono font-semibold text-slate-300">
                              CS: {f.callsign}
                            </span>
                          )}
                          {f.hex && (
                            <span className="text-xs font-mono text-slate-400">
                              HEX: {f.hex}
                            </span>
                          )}
                          <span className="px-2 py-0.5 rounded text-[11px] bg-slate-800 text-slate-300 border border-slate-700">
                            Type: {f.aircraft_type || 'Unknown'}
                          </span>
                        </div>

                        <div className="grid grid-cols-2 sm:grid-cols-4 gap-4 text-xs pt-2">
                          <div>
                            <span className={`block text-[10px] uppercase font-semibold ${t.muted}`}>Mission Date</span>
                            <span className="font-bold font-mono text-cyan-400">{f.flight_date || date}</span>
                          </div>
                          <div>
                            <span className={`block text-[10px] uppercase font-semibold ${t.muted}`}>Route</span>
                            <span className={`font-bold font-mono text-sm ${t.heading}`}>{f.route}</span>
                          </div>
                          <div>
                            <span className={`block text-[10px] uppercase font-semibold ${t.muted}`}>Takeoff (UTC)</span>
                            <span className={`font-mono ${t.body}`}>{formatUtcTime(f.takeoff)}</span>
                          </div>
                          <div>
                            <span className={`block text-[10px] uppercase font-semibold ${t.muted}`}>Landed / Last Seen</span>
                            <span className={`font-mono ${t.body}`}>{formatUtcTime(f.landed)}</span>
                          </div>
                        </div>
                      </div>

                      {/* Right: Ingest Action Button with Guard Rail & Quota */}
                      <div className="flex flex-col sm:items-end justify-center gap-2 flex-shrink-0">
                        {f.already_in_db && !f.can_refetch ? (
                          <div className="flex flex-col items-end gap-1.5">
                            <span className="px-2.5 py-1 rounded-md bg-emerald-500/20 text-emerald-400 border border-emerald-500/40 text-[11px] font-bold flex items-center gap-1.5">
                              <span>✓</span>
                              <span>In Fortress ({f.db_waypoints} pts)</span>
                            </span>
                            <div className="flex items-center gap-2">
                              <button
                                type="button"
                                onClick={() => handleTrackOnMap(f)}
                                className="px-3.5 py-1.5 rounded-lg bg-cyan-600 hover:bg-cyan-500 text-white text-xs font-bold transition-all shadow-md flex items-center gap-1.5"
                              >
                                <span>🗺️</span>
                                <span>Track on Map</span>
                              </button>
                              <span className="px-2.5 py-1 rounded-lg text-xs font-semibold text-slate-400 bg-slate-800 border border-slate-700 select-none">
                                🔒 Complete
                              </span>
                            </div>
                            <span className="text-[10px] text-slate-400 italic">
                              Flight completed — all waypoints in database
                            </span>
                          </div>
                        ) : f.already_in_db && f.can_refetch ? (
                          <div className="flex flex-col items-end gap-1.5">
                            <span className="px-2.5 py-1 rounded-md bg-cyan-500/20 text-cyan-400 border border-cyan-500/40 text-[11px] font-bold flex items-center gap-1.5">
                              <span className="w-2 h-2 rounded-full bg-cyan-400 animate-ping" />
                              <span>Live In-Flight ({f.db_waypoints} pts in DB)</span>
                            </span>
                            <div className="flex items-center gap-2">
                              <button
                                type="button"
                                onClick={() => handleTrackOnMap(f)}
                                className="px-3 py-1.5 rounded-lg bg-cyan-600/20 hover:bg-cyan-600 text-cyan-300 hover:text-white border border-cyan-500/30 text-xs font-bold transition-all flex items-center gap-1"
                              >
                                <span>🗺️</span>
                                <span>Track</span>
                              </button>
                              <button
                                type="button"
                                onClick={() => handleIngest(f)}
                                disabled={ingestingId === f.flight_id}
                                className="px-3 py-1.5 rounded-lg bg-emerald-600 hover:bg-emerald-500 text-white text-xs font-bold transition-all shadow-md flex items-center gap-1.5"
                              >
                                {ingestingId === f.flight_id ? (
                                  <>
                                    <svg className="w-3.5 h-3.5 animate-spin" viewBox="0 0 24 24" fill="none" stroke="currentColor">
                                      <circle className="opacity-25" cx="12" cy="12" r="10" strokeWidth="4" />
                                      <path className="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8v8H4z" />
                                    </svg>
                                    <span>Syncing...</span>
                                  </>
                                ) : (
                                  <>
                                    <span>🔄</span>
                                    <span>Sync Extra Waypoints</span>
                                  </>
                                )}
                              </button>
                            </div>
                          </div>
                        ) : (isAdmin || userQuota.can_instant_ingest) ? (
                          <div className="flex flex-col items-end gap-1">
                            <button
                              type="button"
                              onClick={() => handleIngest(f)}
                              disabled={ingestingId === f.flight_id}
                              className={`px-5 py-2.5 rounded-lg text-xs font-bold uppercase tracking-wider transition-all flex items-center justify-center gap-2 ${
                                ingestingId === f.flight_id
                                  ? 'bg-slate-700 text-slate-400 cursor-not-allowed'
                                  : 'bg-emerald-600 hover:bg-emerald-500 text-white shadow-lg shadow-emerald-600/20'
                              }`}
                            >
                              {ingestingId === f.flight_id ? (
                                <>
                                  <svg className="w-4 h-4 animate-spin" viewBox="0 0 24 24" fill="none" stroke="currentColor">
                                    <circle className="opacity-25" cx="12" cy="12" r="10" strokeWidth="4" />
                                    <path className="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8v8H4z" />
                                  </svg>
                                  <span>Ingesting Waypoints...</span>
                                </>
                              ) : (
                                <>
                                  <span>📥</span>
                                  <span>Recover & Ingest Path</span>
                                </>
                              )}
                            </button>
                            <span className="text-[10px] text-slate-400">
                              {isAdmin ? 'Cost: 40 credits' : '⚡ 1 Daily Instant Recovery (No Approval Needed)'}
                            </span>
                          </div>
                        ) : f.approval_pending ? (
                          <div className="flex flex-col items-end gap-1">
                            <div className="px-4 py-2.5 rounded-lg bg-amber-500/20 border border-amber-500/40 text-amber-300 font-bold text-xs flex items-center gap-2">
                              <span>⏳</span>
                              <span>Pending Admin Approval</span>
                            </div>
                            <span className="text-[10px] text-amber-400/80">
                              Request submitted — awaiting administrator review
                            </span>
                          </div>
                        ) : (
                          <div className="flex flex-col items-end gap-1">
                            <button
                              type="button"
                              onClick={() => handleRequestApproval(f)}
                              disabled={requestingApprovalId === f.flight_id}
                              className={`px-4 py-2.5 rounded-lg text-xs font-bold transition-all flex items-center justify-center gap-2 ${
                                requestingApprovalId === f.flight_id
                                  ? 'bg-slate-700 text-slate-400 cursor-not-allowed'
                                  : 'bg-amber-600 hover:bg-amber-500 text-white shadow-lg shadow-amber-600/20'
                              }`}
                            >
                              {requestingApprovalId === f.flight_id ? (
                                <>
                                  <svg className="w-4 h-4 animate-spin" viewBox="0 0 24 24" fill="none" stroke="currentColor">
                                    <circle className="opacity-25" cx="12" cy="12" r="10" strokeWidth="4" />
                                    <path className="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8v8H4z" />
                                  </svg>
                                  <span>Submitting...</span>
                                </>
                              ) : (
                                <>
                                  <span>🛡️</span>
                                  <span>Request Admin Approval</span>
                                </>
                              )}
                            </button>
                            <span className="text-[10px] text-slate-400">
                              Daily limit reached • Admin approval required (40 credits)
                            </span>
                          </div>
                        )}
                      </div>
                    </div>
                  </div>
                ))}
              </div>
            </div>
          )}

          {/* Success Banner */}
          {ingestSuccess && (
            <div className="p-5 rounded-xl border border-emerald-500/40 bg-emerald-500/10 space-y-3 animate-fadeIn">
              <div className="flex items-center gap-2 text-emerald-400 font-bold text-sm">
                <span>✅</span>
                <span>{ingestSuccess.message}</span>
              </div>
              <p className={`text-xs ${isDark ? 'text-emerald-200/90' : 'text-emerald-950'}`}>
                All {ingestSuccess.waypoints_count} trajectory waypoints are saved. The track line and activity telemetry are now accessible on both the Radar Map and ADS-B History.
              </p>
              <div className="flex flex-wrap items-center gap-3 pt-2">
                <button
                  type="button"
                  onClick={() => handleTrackOnMap(ingestSuccess)}
                  className="px-4 py-2 rounded-lg bg-cyan-600 hover:bg-cyan-500 text-white text-xs font-bold flex items-center gap-1.5 transition-all shadow-md shadow-cyan-600/20"
                >
                  <span>🗺️</span>
                  <span>Track on Map</span>
                </button>
                <button
                  type="button"
                  onClick={() => { setActiveView('my_recoveries'); fetchMyRecoveries(); }}
                  className={`px-4 py-2 rounded-lg text-xs font-bold border transition-colors ${isDark ? 'bg-slate-800 text-slate-200 border-slate-700 hover:bg-slate-700' : 'bg-white text-slate-700 border-slate-300 hover:bg-slate-100'}`}
                >
                  <span>✈️</span>
                  <span>View in My Recovered Flights</span>
                </button>
                <button
                  type="button"
                  onClick={() => { setSearchResult(null); setIngestSuccess(null); }}
                  className={`px-4 py-2 rounded-lg text-xs font-semibold text-slate-400 hover:text-white transition-colors`}
                >
                  <span>Recover Another Flight</span>
                </button>
              </div>
            </div>
          )}

          {/* Recently Recovered Quick List (Visible when idle) */}
          {!searchResult && !ingestSuccess && myRecoveries.length > 0 && (
            <div className="space-y-3 pt-2">
              <div className="flex items-center justify-between">
                <h4 className={`text-xs font-bold uppercase tracking-wider flex items-center gap-2 ${t.heading}`}>
                  <span>🕒</span>
                  <span>Recently Recovered Flights</span>
                </h4>
                <button
                  type="button"
                  onClick={() => setActiveView('my_recoveries')}
                  className="text-xs text-cyan-400 hover:underline font-semibold"
                >
                  View All ({myRecoveries.length}) →
                </button>
              </div>

              <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
                {myRecoveries.slice(0, 4).map((rec) => (
                  <div key={rec.id} className={`p-4 rounded-xl border transition-all ${t.card} hover:border-slate-600`}>
                    <div className="flex items-start justify-between gap-3">
                      <div>
                        <div className="flex items-center gap-2">
                          <span className="px-2 py-0.5 rounded bg-cyan-500/10 border border-cyan-500/30 text-cyan-400 font-mono font-bold text-xs">
                            {rec.aircraft_reg || rec.callsign}
                          </span>
                          {rec.callsign && rec.callsign !== rec.aircraft_reg && (
                            <span className="text-xs font-mono text-slate-300">
                              {rec.callsign}
                            </span>
                          )}
                          <span className="text-[11px] text-slate-400 font-mono">
                            {rec.aircraft_hex}
                          </span>
                        </div>
                        <div className="text-xs mt-1.5 flex items-center gap-3 text-slate-400">
                          <span>📅 {formatIndianDate(rec.target_date)}</span>
                          <span>•</span>
                          <span className="font-bold text-emerald-400">{rec.waypoints_count.toLocaleString()} pts</span>
                        </div>
                      </div>

                      <div className="flex items-center gap-2">
                        <button
                          type="button"
                          onClick={() => handleTrackOnMap(rec)}
                          className="px-2.5 py-1.5 rounded-lg bg-cyan-600/20 hover:bg-cyan-600 text-cyan-300 hover:text-white border border-cyan-500/30 text-xs font-bold transition-all flex items-center gap-1"
                          title="Track on Radar Map"
                        >
                          <span>🗺️</span>
                          <span>Track</span>
                        </button>
                        <button
                          type="button"
                          onClick={() => handleRefetch(rec)}
                          disabled={updatingId === (rec.id || rec.flight_id)}
                          className="px-2.5 py-1.5 rounded-lg bg-emerald-600/20 hover:bg-emerald-600 text-emerald-300 hover:text-white border border-emerald-500/30 text-xs font-bold transition-all flex items-center gap-1"
                          title="Re-fetch / Sync Waypoints"
                        >
                          {updatingId === (rec.id || rec.flight_id) ? (
                            <svg className="w-3.5 h-3.5 animate-spin" viewBox="0 0 24 24" fill="none" stroke="currentColor">
                              <circle className="opacity-25" cx="12" cy="12" r="10" strokeWidth="4" />
                              <path className="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8v8H4z" />
                            </svg>
                          ) : (
                            <span>🔄</span>
                          )}
                          <span>Sync</span>
                        </button>
                      </div>
                    </div>
                  </div>
                ))}
              </div>
            </div>
          )}
        </div>
      )}

      {/* ══════════════════════════════════════════════════════════════════════════
          VIEW 2: MY RECOVERED FLIGHTS (Track on Map & Re-fetch Waypoints)
          ══════════════════════════════════════════════════════════════════════════ */}
      {activeView === 'my_recoveries' && (
        <div className="space-y-4">
          <div className="flex items-center justify-between">
            <div>
              <h3 className={`text-sm font-bold uppercase tracking-wider ${t.heading}`}>
                {isAdmin && showAllRecoveries ? 'All Operators Recovered Flights' : 'My Recovered Flights'}
              </h3>
              <p className={`text-xs ${t.muted}`}>
                Flights retrieved from Flightradar24 with complete waypoints. Track any aircraft on the map or re-fetch to sync live waypoints.
              </p>
            </div>
          </div>

          <div className={`overflow-x-auto rounded-xl border ${t.borderDim}`}>
            <table className="w-full text-left text-xs">
              <thead className={`text-[11px] uppercase font-bold tracking-wider ${t.thead} ${t.muted}`}>
                <tr>
                  <th className="py-3 px-4">Retrieved (UTC)</th>
                  {isAdmin && showAllRecoveries && (
                    <th className="py-3 px-4">Operator</th>
                  )}
                  <th className="py-3 px-4">Aircraft</th>
                  <th className="py-3 px-4">Type</th>
                  <th className="py-3 px-4">Mission Date</th>
                  <th className="py-3 px-4">Route</th>
                  <th className="py-3 px-4 text-center">Waypoints</th>
                  <th className="py-3 px-4">Status</th>
                  <th className="py-3 px-4 text-right">Actions</th>
                </tr>
              </thead>
              <tbody className={`divide-y ${t.divide}`}>
                {myRecoveries.length === 0 ? (
                  <tr>
                    <td colSpan={isAdmin && showAllRecoveries ? 9 : 8} className={`py-12 text-center text-xs ${t.muted}`}>
                      {loadingRecoveries ? (
                        <div className="flex items-center justify-center gap-2">
                          <svg className="w-4 h-4 animate-spin text-cyan-400" viewBox="0 0 24 24" fill="none" stroke="currentColor">
                            <circle className="opacity-25" cx="12" cy="12" r="10" strokeWidth="4" />
                            <path className="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8v8H4z" />
                          </svg>
                          <span>Loading recovered flights...</span>
                        </div>
                      ) : (
                        <div className="space-y-2">
                          <div>No flight recoveries recorded yet.</div>
                          <button
                            onClick={() => setActiveView('recover')}
                            className="text-xs text-cyan-400 font-bold hover:underline"
                          >
                            + Recover a Flight from Flightradar24
                          </button>
                        </div>
                      )}
                    </td>
                  </tr>
                ) : (
                  myRecoveries.map((rec) => (
                    <tr key={rec.id} className={`transition-colors ${t.rowHover}`}>
                      <td className="py-3 px-4 font-mono text-[11px] whitespace-nowrap text-slate-400">
                        {rec.created_at ? rec.created_at.replace('T', ' ').slice(0, 19) : 'N/A'}
                      </td>

                      {isAdmin && showAllRecoveries && (
                        <td className={`py-3 px-4 font-semibold ${t.heading}`}>
                          {rec.username || 'Operator'}
                        </td>
                      )}

                      <td className="py-3 px-4">
                        <div className="flex items-center gap-2">
                          <span className="px-2 py-0.5 rounded bg-cyan-500/10 border border-cyan-500/30 text-cyan-400 font-mono font-bold text-xs">
                            {rec.aircraft_reg || rec.callsign}
                          </span>
                          {rec.callsign && rec.callsign !== rec.aircraft_reg && (
                            <span className="text-xs font-mono text-slate-300">
                              {rec.callsign}
                            </span>
                          )}
                          {rec.aircraft_hex && (
                            <span className="text-[11px] font-mono text-slate-400">
                              ({rec.aircraft_hex})
                            </span>
                          )}
                        </div>
                      </td>

                      <td className="py-3 px-4 text-slate-300 font-mono text-xs">
                        {rec.aircraft_type || 'Unknown'}
                      </td>

                      <td className="py-3 px-4 font-mono text-xs">
                        {formatIndianDate(rec.target_date)}
                      </td>

                      <td className="py-3 px-4 font-mono text-xs text-slate-300">
                        {rec.route || 'N/A'}
                      </td>

                      <td className="py-3 px-4 text-center">
                        <span className="px-2 py-0.5 rounded-full bg-emerald-500/15 border border-emerald-500/30 text-emerald-400 font-mono font-bold text-xs">
                          {rec.waypoints_count > 0 ? rec.waypoints_count.toLocaleString() : '0'} pts
                        </span>
                      </td>

                      <td className="py-3 px-4">
                        {rec.status === 'pending_approval' ? (
                          <span className="px-2 py-0.5 rounded text-[10px] font-bold uppercase bg-amber-500/20 text-amber-300 border border-amber-500/40">
                            PENDING APPROVAL
                          </span>
                        ) : (
                          <span className="px-2 py-0.5 rounded text-[10px] font-bold uppercase bg-emerald-500/20 text-emerald-400">
                            {rec.status || 'INGESTED'}
                          </span>
                        )}
                      </td>

                      <td className="py-3 px-4 text-right">
                        <div className="flex items-center justify-end gap-2">
                          {rec.status === 'pending_approval' ? (
                            <span className="px-2.5 py-1.5 rounded-lg text-xs font-semibold text-amber-300 bg-amber-950/40 border border-amber-800/60 select-none flex items-center gap-1">
                              <span>⏳</span>
                              <span>Awaiting Admin Review</span>
                            </span>
                          ) : (
                            <>
                              <button
                                type="button"
                                onClick={() => handleTrackOnMap(rec)}
                                className="px-3 py-1.5 rounded-lg bg-cyan-600 hover:bg-cyan-500 text-white text-xs font-bold transition-all shadow-sm flex items-center gap-1.5"
                                title="Track this flight path on the radar map"
                              >
                                <span>🗺️</span>
                                <span>Track on Map</span>
                              </button>

                              {rec.target_date === new Date().toISOString().split('T')[0] ? (
                                <button
                                  type="button"
                                  onClick={() => handleRefetch(rec)}
                                  disabled={updatingId === (rec.id || rec.flight_id)}
                                  className={`px-3 py-1.5 rounded-lg text-xs font-bold border transition-all flex items-center gap-1.5 ${
                                    updatingId === (rec.id || rec.flight_id)
                                      ? 'bg-slate-700 text-slate-400 cursor-not-allowed border-slate-600'
                                      : isDark
                                      ? 'bg-emerald-950/60 hover:bg-emerald-800 text-emerald-300 border-emerald-800'
                                      : 'bg-emerald-50 hover:bg-emerald-100 text-emerald-700 border-emerald-300'
                                  }`}
                                  title="Re-query FR24 to download any newer waypoints for this flight"
                                >
                                  {updatingId === (rec.id || rec.flight_id) ? (
                                    <>
                                      <svg className="w-3.5 h-3.5 animate-spin" viewBox="0 0 24 24" fill="none" stroke="currentColor">
                                        <circle className="opacity-25" cx="12" cy="12" r="10" strokeWidth="4" />
                                        <path className="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8v8H4z" />
                                      </svg>
                                      <span>Syncing...</span>
                                    </>
                                  ) : (
                                    <>
                                      <span>🔄</span>
                                      <span>Update Waypoints</span>
                                    </>
                                  )}
                                </button>
                              ) : (
                                <span
                                  className="px-2.5 py-1.5 rounded-lg text-xs font-semibold text-slate-400 bg-slate-800/80 border border-slate-700 select-none flex items-center gap-1"
                                  title="Historical flight is completed. All waypoints are in Fortress."
                                >
                                  <span>✓</span>
                                  <span>Complete</span>
                                </span>
                              )}
                            </>
                          )}
                        </div>
                      </td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {/* ══════════════════════════════════════════════════════════════════════════
          VIEW 3: APPROVALS CONSOLE (Admin Only)
          ══════════════════════════════════════════════════════════════════════════ */}
      {isAdmin && activeView === 'approvals' && (
        <div className="space-y-6">
          {/* Header & Controls */}
          <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
            <div>
              <h3 className={`text-sm font-bold uppercase tracking-wider ${t.heading}`}>
                Flight Recovery Approvals & History
              </h3>
              <p className={`text-xs ${t.muted}`}>
                Manage pending operator flight recovery requests and inspect historical approvals & ingested trajectories.
              </p>
            </div>
            <button
              onClick={fetchPendingApprovals}
              className={`flex items-center gap-2 px-3 py-1.5 rounded-lg text-xs border font-semibold ${isDark ? 'bg-slate-800 hover:bg-slate-700 text-slate-200 border-slate-700' : 'bg-slate-100 hover:bg-slate-200 text-slate-700 border-slate-300'}`}
            >
              <svg className={`w-3.5 h-3.5 ${loadingApprovals ? 'animate-spin' : ''}`} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
                <polyline points="23 4 23 10 17 10" /><polyline points="1 20 1 14 7 14" />
              </svg>
              <span>Refresh Queue</span>
            </button>
          </div>

          {/* Sub-navigation Filters */}
          <div className="flex items-center gap-2 flex-wrap">
            <button
              type="button"
              onClick={() => setApprovalSubFilter('all')}
              className={`px-3 py-1.5 rounded-lg text-xs font-semibold transition-all flex items-center gap-1.5 ${
                approvalSubFilter === 'all'
                  ? (isDark ? 'bg-amber-500/20 text-amber-300 border border-amber-500/40' : 'bg-amber-100 text-amber-800 border border-amber-300')
                  : (isDark ? 'bg-slate-800/80 text-slate-400 hover:text-slate-200 border border-slate-700' : 'bg-slate-100 text-slate-600 hover:text-slate-800 border border-slate-200')
              }`}
            >
              <span>All ({pendingApprovals.length + approvalHistory.length})</span>
            </button>

            <button
              type="button"
              onClick={() => setApprovalSubFilter('pending')}
              className={`px-3 py-1.5 rounded-lg text-xs font-semibold transition-all flex items-center gap-1.5 ${
                approvalSubFilter === 'pending'
                  ? (isDark ? 'bg-amber-500/20 text-amber-300 border border-amber-500/40' : 'bg-amber-100 text-amber-800 border border-amber-300')
                  : (isDark ? 'bg-slate-800/80 text-slate-400 hover:text-slate-200 border border-slate-700' : 'bg-slate-100 text-slate-600 hover:text-slate-800 border border-slate-200')
              }`}
            >
              <span>Pending Queue</span>
              {pendingApprovals.length > 0 && (
                <span className="px-1.5 py-0.2 rounded-full text-[10px] font-mono font-bold bg-amber-400 text-black animate-pulse">
                  {pendingApprovals.length}
                </span>
              )}
            </button>

            <button
              type="button"
              onClick={() => setApprovalSubFilter('approved')}
              className={`px-3 py-1.5 rounded-lg text-xs font-semibold transition-all flex items-center gap-1.5 ${
                approvalSubFilter === 'approved'
                  ? (isDark ? 'bg-emerald-500/20 text-emerald-300 border border-emerald-500/40' : 'bg-emerald-100 text-emerald-800 border border-emerald-300')
                  : (isDark ? 'bg-slate-800/80 text-slate-400 hover:text-slate-200 border border-slate-700' : 'bg-slate-100 text-slate-600 hover:text-slate-800 border border-slate-200')
              }`}
            >
              <span>Approved History</span>
              <span className="px-1.5 py-0.2 rounded-full text-[10px] font-mono font-bold bg-emerald-500/20 text-emerald-400 border border-emerald-500/30">
                {approvedHistoryCount}
              </span>
            </button>

            {rejectedHistoryCount > 0 && (
              <button
                type="button"
                onClick={() => setApprovalSubFilter('rejected')}
                className={`px-3 py-1.5 rounded-lg text-xs font-semibold transition-all flex items-center gap-1.5 ${
                  approvalSubFilter === 'rejected'
                    ? (isDark ? 'bg-rose-500/20 text-rose-300 border border-rose-500/40' : 'bg-rose-100 text-rose-800 border border-rose-300')
                    : (isDark ? 'bg-slate-800/80 text-slate-400 hover:text-slate-200 border border-slate-700' : 'bg-slate-100 text-slate-600 hover:text-slate-800 border border-slate-200')
                }`}
              >
                <span>Rejected</span>
                <span className="px-1.5 py-0.2 rounded-full text-[10px] font-mono font-bold bg-rose-500/20 text-rose-400 border border-rose-500/30">
                  {rejectedHistoryCount}
                </span>
              </button>
            )}
          </div>

          {/* Section 1: Pending Approvals Queue */}
          {(approvalSubFilter === 'all' || approvalSubFilter === 'pending') && (
            <div className="space-y-3">
              <div className="flex items-center justify-between">
                <div className="flex items-center gap-2">
                  <span className="text-amber-400 font-bold">⏳</span>
                  <h4 className={`text-xs font-bold uppercase tracking-wider ${t.heading}`}>
                    Pending Approvals Queue ({pendingApprovals.length})
                  </h4>
                </div>
                {pendingApprovals.length > 0 && (
                  <span className="text-[11px] text-amber-400 font-mono">
                    Requires admin authorization
                  </span>
                )}
              </div>

              {pendingApprovals.length === 0 ? (
                <div className={`py-6 px-4 text-center rounded-xl border ${t.borderDim} ${t.cardBg}`}>
                  {loadingApprovals ? (
                    <div className="flex items-center justify-center gap-2 text-xs">
                      <svg className="w-4 h-4 animate-spin text-amber-400" viewBox="0 0 24 24" fill="none" stroke="currentColor">
                        <circle className="opacity-25" cx="12" cy="12" r="10" strokeWidth="4" />
                        <path className="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8v8H4z" />
                      </svg>
                      <span className={t.muted}>Checking for pending approvals...</span>
                    </div>
                  ) : (
                    <div className="space-y-1">
                      <div className="text-xs font-semibold text-slate-300">✨ No pending recovery approvals.</div>
                      <div className={`text-[11px] ${t.muted}`}>All operator flight requests have been processed.</div>
                    </div>
                  )}
                </div>
              ) : (
                <div className={`overflow-x-auto rounded-xl border ${t.borderDim}`}>
                  <table className="w-full text-left text-xs">
                    <thead className={`text-[11px] uppercase font-bold tracking-wider ${t.thead} ${t.muted}`}>
                      <tr>
                        <th className="py-3 px-4">Requested (UTC)</th>
                        <th className="py-3 px-4">Operator</th>
                        <th className="py-3 px-4">Aircraft</th>
                        <th className="py-3 px-4">Type</th>
                        <th className="py-3 px-4">Mission Date</th>
                        <th className="py-3 px-4">Route</th>
                        <th className="py-3 px-4 text-center">Cost</th>
                        <th className="py-3 px-4 text-right">Actions</th>
                      </tr>
                    </thead>
                    <tbody className={`divide-y ${t.divide}`}>
                      {pendingApprovals.map((req) => (
                        <tr key={req.id} className={`transition-colors ${t.rowHover}`}>
                          <td className="py-3 px-4 font-mono text-[11px] whitespace-nowrap text-slate-400">
                            {req.created_at ? req.created_at.replace('T', ' ').slice(0, 19) : 'N/A'}
                          </td>

                          <td className="py-3 px-4">
                            <div className={`font-semibold ${t.heading}`}>{req.username}</div>
                            <div className="text-[10px] text-slate-400 capitalize">{req.user_role || 'User'}</div>
                          </td>

                          <td className="py-3 px-4">
                            <div className="flex items-center gap-1.5 font-mono font-bold text-cyan-400">
                              <span>{req.aircraft_reg || req.callsign || req.query_val}</span>
                              {req.aircraft_hex && <span className="text-[10px] text-slate-400 font-normal">({req.aircraft_hex})</span>}
                            </div>
                          </td>

                          <td className="py-3 px-4 font-mono text-slate-300 text-xs">
                            {req.aircraft_type || 'Unknown'}
                          </td>

                          <td className="py-3 px-4 font-mono text-xs">
                            {formatIndianDate(req.target_date) || 'N/A'}
                          </td>

                          <td className="py-3 px-4 font-mono text-xs text-slate-300">
                            {req.route || 'N/A'}
                          </td>

                          <td className="py-3 px-4 text-center">
                            <span className="font-mono font-bold text-amber-400">40 credits</span>
                          </td>

                          <td className="py-3 px-4 text-right">
                            <div className="flex items-center justify-end gap-2">
                              <button
                                type="button"
                                onClick={() => handleApproveRequest(req.id)}
                                disabled={approvingId === req.id || rejectingId === req.id}
                                className="px-3 py-1.5 rounded-lg bg-emerald-600 hover:bg-emerald-500 text-white font-bold text-xs transition-all shadow-sm flex items-center gap-1"
                              >
                                {approvingId === req.id ? (
                                  <>
                                    <svg className="w-3.5 h-3.5 animate-spin" viewBox="0 0 24 24" fill="none" stroke="currentColor">
                                      <circle className="opacity-25" cx="12" cy="12" r="10" strokeWidth="4" />
                                      <path className="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8v8H4z" />
                                    </svg>
                                    <span>Ingesting...</span>
                                  </>
                                ) : (
                                  <>
                                    <span>✅</span>
                                    <span>Approve & Ingest</span>
                                  </>
                                )}
                              </button>
                              <button
                                type="button"
                                onClick={() => handleRejectRequest(req.id)}
                                disabled={approvingId === req.id || rejectingId === req.id}
                                className="px-2.5 py-1.5 rounded-lg bg-red-600/20 hover:bg-red-600 text-red-300 hover:text-white border border-red-500/30 font-semibold text-xs transition-all"
                              >
                                {rejectingId === req.id ? 'Rejecting...' : 'Reject'}
                              </button>
                            </div>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          )}

          {/* Section 2: Approved Recovery History & Processed Decisions */}
          {(approvalSubFilter === 'all' || approvalSubFilter === 'approved' || approvalSubFilter === 'rejected') && (
            <div className="space-y-3 pt-2">
              <div className="flex items-center justify-between">
                <div className="flex items-center gap-2">
                  <span className="text-emerald-400 font-bold">📜</span>
                  <h4 className={`text-xs font-bold uppercase tracking-wider ${t.heading}`}>
                    {approvalSubFilter === 'rejected' ? 'Rejected Recovery Requests' : 'Approved Recovery History'} ({displayedApprovalHistory.length})
                  </h4>
                </div>
                <div className="text-[11px] font-mono text-slate-400">
                  Flights reviewed & ingested into Fortress with trajectory tracking
                </div>
              </div>

              <div className={`overflow-x-auto rounded-xl border ${t.borderDim}`}>
                <table className="w-full text-left text-xs">
                  <thead className={`text-[11px] uppercase font-bold tracking-wider ${t.thead} ${t.muted}`}>
                    <tr>
                      <th className="py-3 px-4">Approved (UTC)</th>
                      <th className="py-3 px-4">Operator</th>
                      <th className="py-3 px-4">Aircraft</th>
                      <th className="py-3 px-4">Type</th>
                      <th className="py-3 px-4">Mission Date</th>
                      <th className="py-3 px-4">Route</th>
                      <th className="py-3 px-4 text-center">Waypoints</th>
                      <th className="py-3 px-4 text-center">Status</th>
                      <th className="py-3 px-4">Reviewed By</th>
                      <th className="py-3 px-4 text-right">Actions</th>
                    </tr>
                  </thead>
                  <tbody className={`divide-y ${t.divide}`}>
                    {displayedApprovalHistory.length === 0 ? (
                      <tr>
                        <td colSpan="10" className={`py-12 text-center text-xs ${t.muted}`}>
                          {loadingApprovals ? (
                            <div className="flex items-center justify-center gap-2">
                              <svg className="w-4 h-4 animate-spin text-cyan-400" viewBox="0 0 24 24" fill="none" stroke="currentColor">
                                <circle className="opacity-25" cx="12" cy="12" r="10" strokeWidth="4" />
                                <path className="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8v8H4z" />
                              </svg>
                              <span>Loading approval history...</span>
                            </div>
                          ) : (
                            <div className="space-y-1">
                              <div className="text-sm">No approval history records found.</div>
                              <div className="text-[11px]">Approved and reviewed flights will appear here.</div>
                            </div>
                          )}
                        </td>
                      </tr>
                    ) : (
                      displayedApprovalHistory.map((rec) => (
                        <tr key={rec.id} className={`transition-colors ${t.rowHover}`}>
                          <td className="py-3 px-4 font-mono text-[11px] whitespace-nowrap text-slate-400">
                            {(rec.approved_at || rec.created_at || '').replace('T', ' ').slice(0, 19) || 'N/A'}
                          </td>

                          <td className="py-3 px-4">
                            <div className={`font-semibold ${t.heading}`}>{rec.username}</div>
                            <div className="text-[10px] text-slate-400 capitalize">{rec.user_role || 'User'}</div>
                          </td>

                          <td className="py-3 px-4">
                            <div className="flex items-center gap-1.5 font-mono font-bold text-cyan-400">
                              <span>{rec.aircraft_reg || rec.callsign || rec.query_val}</span>
                              {rec.aircraft_hex && (
                                <span className="text-[10px] text-slate-400 font-normal">({rec.aircraft_hex})</span>
                              )}
                            </div>
                            {rec.callsign && rec.callsign !== rec.aircraft_reg && (
                              <div className="text-[10px] font-mono text-slate-400">{rec.callsign}</div>
                            )}
                          </td>

                          <td className="py-3 px-4 font-mono text-slate-300 text-xs">
                            {rec.aircraft_type || 'Unknown'}
                          </td>

                          <td className="py-3 px-4 font-mono text-xs">
                            {formatIndianDate(rec.target_date) || 'N/A'}
                          </td>

                          <td className="py-3 px-4 font-mono text-xs text-slate-300">
                            {rec.route || 'N/A'}
                          </td>

                          <td className="py-3 px-4 text-center">
                            {rec.waypoints_count > 0 ? (
                              <span className="px-2 py-0.5 rounded-full font-mono font-bold text-[11px] bg-emerald-500/10 text-emerald-400 border border-emerald-500/30">
                                {rec.waypoints_count.toLocaleString()} pts
                              </span>
                            ) : (
                              <span className="text-slate-500 font-mono text-[11px]">-</span>
                            )}
                          </td>

                          <td className="py-3 px-4 text-center whitespace-nowrap">
                            {rec.status === 'success' ? (
                              <span className="px-2 py-0.5 rounded font-mono font-bold text-[10px] bg-emerald-500/20 text-emerald-300 border border-emerald-500/40">
                                APPROVED
                              </span>
                            ) : rec.status === 'rejected' ? (
                              <span className="px-2 py-0.5 rounded font-mono font-bold text-[10px] bg-rose-500/20 text-rose-300 border border-rose-500/40">
                                REJECTED
                              </span>
                            ) : (
                              <span className="px-2 py-0.5 rounded font-mono font-bold text-[10px] bg-slate-500/20 text-slate-300 border border-slate-500/40">
                                {rec.status?.toUpperCase() || 'PROCESSED'}
                              </span>
                            )}
                          </td>

                          <td className="py-3 px-4">
                            {rec.approved_by ? (
                              <div className="flex items-center gap-1 font-semibold text-xs text-amber-300">
                                <span>🛡️</span>
                                <span>{rec.approved_by}</span>
                              </div>
                            ) : (
                              <span className="text-[11px] text-slate-400 font-mono">Daily Quota</span>
                            )}
                          </td>

                          <td className="py-3 px-4 text-right">
                            {rec.status === 'success' ? (
                              <button
                                type="button"
                                onClick={() => handleTrackOnMap(rec)}
                                className="px-2.5 py-1.5 rounded-lg text-xs font-semibold text-white bg-cyan-600 hover:bg-cyan-500 transition-all shadow-sm flex items-center gap-1 ml-auto whitespace-nowrap"
                                title="View recovered flight trajectory on map"
                              >
                                <span>🗺️</span>
                                <span>Track on Map</span>
                              </button>
                            ) : (
                              <span className="text-[11px] text-rose-400 italic max-w-xs truncate block" title={rec.notes || 'Rejected by administrator'}>
                                {rec.notes || 'Rejected'}
                              </span>
                            )}
                          </td>
                        </tr>
                      ))
                    )}
                  </tbody>
                </table>
              </div>
            </div>
          )}
        </div>
      )}

      {/* ══════════════════════════════════════════════════════════════════════════
          VIEW 4: AUDIT & RECOVERY LOGS (Admin Only)
          ══════════════════════════════════════════════════════════════════════════ */}
      {isAdmin && activeView === 'audit_logs' && (
        <div className="space-y-4">
          <div className="flex items-center justify-between">
            <div>
              <h3 className={`text-sm font-bold uppercase tracking-wider ${t.heading}`}>
                User Recovery Audit Trail
              </h3>
              <p className={`text-xs ${t.muted}`}>
                Complete historical record of all flight recoveries initiated by operators with credit deductions.
              </p>
            </div>
            <button
              onClick={fetchAuditLogs}
              className={`flex items-center gap-2 px-3 py-1.5 rounded-lg text-xs border font-semibold ${isDark ? 'bg-slate-800 hover:bg-slate-700 text-slate-200 border-slate-700' : 'bg-slate-100 hover:bg-slate-200 text-slate-700 border-slate-300'}`}
            >
              <svg className={`w-3.5 h-3.5 ${loadingLogs ? 'animate-spin' : ''}`} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
                <polyline points="23 4 23 10 17 10" /><polyline points="1 20 1 14 7 14" />
                <path d="M3.51 9a9 9 0 0 1 14.85-3.36L23 10M1 14l4.64 4.36A9 9 0 0 0 20.49 15" />
              </svg>
              <span>Refresh Logs</span>
            </button>
          </div>

          <div className={`overflow-x-auto rounded-xl border ${t.borderDim}`}>
            <table className="w-full text-left text-xs">
              <thead className={`text-[11px] uppercase font-bold tracking-wider ${t.thead} ${t.muted}`}>
                <tr>
                  <th className="py-3 px-4">Date / Time (UTC)</th>
                  <th className="py-3 px-4">Operator</th>
                  <th className="py-3 px-4">Role</th>
                  <th className="py-3 px-4">Aircraft</th>
                  <th className="py-3 px-4">Mission Date</th>
                  <th className="py-3 px-4">Waypoints</th>
                  <th className="py-3 px-4">Status</th>
                  <th className="py-3 px-4 text-right">Credits Used</th>
                  <th className="py-3 px-4 text-right">Balance After</th>
                </tr>
              </thead>
              <tbody className={`divide-y ${t.divide}`}>
                {auditLogs.length === 0 ? (
                  <tr>
                    <td colSpan="9" className={`py-8 text-center text-xs ${t.muted}`}>
                      {loadingLogs ? 'Loading audit trail...' : 'No flight recovery requests recorded yet.'}
                    </td>
                  </tr>
                ) : (
                  auditLogs.map((log) => (
                    <tr key={log.id} className={`transition-colors ${t.rowHover}`}>
                      <td className="py-2.5 px-4 font-mono text-[11px] whitespace-nowrap">
                        {log.created_at ? log.created_at.replace('T', ' ').slice(0, 19) : 'N/A'}
                      </td>
                      <td className={`py-2.5 px-4 font-semibold ${t.heading}`}>
                        {log.username || 'System'}
                      </td>
                      <td className="py-2.5 px-4">
                        <span className={`px-2 py-0.5 rounded text-[10px] uppercase font-bold ${
                          log.user_role === 'admin' ? 'bg-purple-500/20 text-purple-300' : 'bg-slate-700/50 text-slate-300'
                        }`}>
                          {log.user_role || 'user'}
                        </span>
                      </td>
                      <td className="py-2.5 px-4 font-mono font-bold text-cyan-400">
                        {log.aircraft_reg || log.callsign || log.query_val}
                      </td>
                      <td className="py-2.5 px-4 font-mono">
                        {formatIndianDate(log.target_date) || 'N/A'}
                      </td>
                      <td className="py-2.5 px-4 font-mono">
                        {log.waypoints_count > 0 ? (
                          <span className="text-emerald-400 font-bold">{log.waypoints_count.toLocaleString()}</span>
                        ) : (
                          <span className={t.muted}>0</span>
                        )}
                      </td>
                      <td className="py-2.5 px-4">
                        <span className={`px-2 py-0.5 rounded text-[10px] font-bold uppercase ${
                          log.status === 'success'
                            ? 'bg-emerald-500/20 text-emerald-400'
                            : log.status === 'no_data'
                            ? 'bg-amber-500/20 text-amber-400'
                            : log.status === 'preview'
                            ? 'bg-blue-500/20 text-blue-400'
                            : 'bg-red-500/20 text-red-400'
                        }`}>
                          {log.status}
                        </span>
                      </td>
                      <td className="py-2.5 px-4 text-right font-mono font-semibold text-amber-400">
                        {log.credits_consumed ? `-${log.credits_consumed}` : '0'}
                      </td>
                      <td className="py-2.5 px-4 text-right font-mono font-bold text-slate-300">
                        {log.credits_remaining !== null && log.credits_remaining !== undefined ? log.credits_remaining.toLocaleString() : 'N/A'}
                      </td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </div>
  );
}
