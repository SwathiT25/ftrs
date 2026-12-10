import { useState, useEffect, useCallback, useRef } from 'react';
import { adsbAlertLink } from '../../../../lib/adsbAlertLink';
import { useSearchParams } from 'react-router-dom';
import { api } from '../lib/api';
import { MIN_DB_DATE, getTodayDateStr } from '../lib/flightUtils';
import { validatePassword, PASSWORD_RULES } from '../lib/passwordValidator';
import { motion } from 'framer-motion';
import CustomDateRangePicker from '../components/CustomDateRangePicker';
import { adsbPath } from '../routes';
import { startVisiblePolling } from '../../../../lib/visiblePollingLoop';
import { useTheme } from '../context/ThemeContext';
import DateInput from '../../../../components/DateInput'
import { formatDate, formatDateTime } from '../../../../lib/dateFormat'

const SYSTEM_MENUS = [
  { key: 'dashboard', label: 'Dashboard / Live Radar Map' },
  { key: 'chat', label: 'AI Intelligence Engine' },
  { key: 'statistics', label: 'Statistics & Analytics' },
  { key: 'alerts', label: 'Alerts & Notifications' },
];

export default function UserProfile(props) {
  return <AccountUserProfile key={props.currentUser?.id || props.currentUser?.email || 'signed-out'} {...props} />;
}

function AccountUserProfile({ currentUser, onUserUpdate }) {
  const { isDark } = useTheme();
  const [searchParams] = useSearchParams();
  const [activeTab, setActiveTab] = useState(() => searchParams.get('tab') || 'info');

  useEffect(() => {
    const tabParam = searchParams.get('tab');
    if (tabParam) {
      setActiveTab(tabParam);
    }
  }, [searchParams]);

  // User Profile Self Edit State
  const [fullName, setFullName] = useState(currentUser?.full_name || '');
  const [userState, setUserState] = useState(currentUser);

  // Change Password State
  const [oldPassword, setOldPassword] = useState('');
  const [newPassword, setNewPassword] = useState('');
  const [confirmPassword, setConfirmPassword] = useState('');
  const [showOldPw, setShowOldPw] = useState(false);
  const [showNewPw, setShowNewPw] = useState(false);
  const [showConfirmPw, setShowConfirmPw] = useState(false);
  const [pwSaving, setPwSaving] = useState(false);

  // User Change Request Form States
  const [requestType, setRequestType] = useState('email_change');
  const [reqEmail, setReqEmail] = useState('');
  const [reqPhone, setReqPhone] = useState('');
  const [reqMenus, setReqMenus] = useState(currentUser?.allowed_menus || ['dashboard', 'chat', 'statistics', 'alerts']);
  const [reqSubmitting, setReqSubmitting] = useState(false);
  const [myRequests, setMyRequests] = useState([]);

  // Alert Rules State
  const [selectedAlerts, setSelectedAlerts] = useState([1, 2, 3, 4, 5]);
  const [activeAlerts, setActiveAlerts] = useState([1, 2, 3, 4, 5]);
  const [requestedAlerts, setRequestedAlerts] = useState(null);

  const [emailApproved, setEmailApproved] = useState(false);
  const [smsApproved, setSmsApproved] = useState(false);
  const [emailRequested, setEmailRequested] = useState(null);
  const [smsRequested, setSmsRequested] = useState(null);

  // Unified Logs State
  const [unifiedLogs, setUnifiedLogs] = useState([]);
  const [logCategory, setLogCategory] = useState('all'); // 'all', 'dispatches', 'notifications'
  const [logStatusFilter, setLogStatusFilter] = useState('all'); // 'all', 'sent', 'failed'
  const [logSeverityFilter, setLogSeverityFilter] = useState('all'); // 'all', 'critical', 'high', 'medium', 'low'
  const [logStartDate, setLogStartDate] = useState('');
  const [logEndDate, setLogEndDate] = useState('');
  const [logSearchQuery, setLogSearchQuery] = useState('');
  const [logLoading, setLogLoading] = useState(false);
  const [logError, setLogError] = useState(null);
  const profileRequestRef = useRef(0);
  const profileAliveRef = useRef(true);
  const onUserUpdateRef = useRef(onUserUpdate);
  onUserUpdateRef.current = onUserUpdate;
  const logRequestRef = useRef(0);
  const logFiltersRef = useRef(null);
  logFiltersRef.current = { start: logStartDate, end: logEndDate, status: logStatusFilter, severity: logSeverityFilter };

  const [loading, setLoading] = useState(true);
  const [profileSaving, setProfileSaving] = useState(false);
  const [saving, setSaving] = useState(false);
  const [actionLoading, setActionLoading] = useState(false);
  const [error, setError] = useState(null);
  const [successMsg, setSuccessMsg] = useState(null);

  const ALERT_TYPES = [
    { code: 1, name: "Aircraft Behaviour Alert", desc: "Triggers on sudden altitude/speed shifts or circling behavior." },
    { code: 2, name: "Aircraft Attack Alert", desc: "Triggers on parallel movements (interceptions) or combat status." },
    { code: 3, name: "Emergency Alert", desc: "Triggers when transponders report emergency squawk codes (7500, 7600, 7700)." },
    { code: 4, name: "Communication Alert", desc: "Triggers on signal loss or radar telemetry dropouts." },
    { code: 5, name: "Restricted Airspace Alert", desc: "Triggers when flights enter inner geofenced restricted boundaries." }
  ];

  const loadAllData = useCallback(async (silent = false) => {
    if (!profileAliveRef.current) return;
    const requestId = ++profileRequestRef.current;
    if (!silent) setLoading(true);
    if (!silent) setError(null);
    try {
      // Refresh current user info
      const me = await api.auth.me();
      if (requestId !== profileRequestRef.current) return;
      setUserState(me);
      if (!silent) setFullName(me.full_name || '');
      onUserUpdateRef.current?.(me);

      // Alert preferences
      const prefs = await api.user.getAlertPreferences();
      if (requestId !== profileRequestRef.current) return;
      const active = prefs.selected_alerts || [1, 2, 3, 4, 5];
      const pending = prefs.requested_alerts;
      if (!silent) {
        setSelectedAlerts(pending !== null ? pending : active);
        setActiveAlerts(active);
        setRequestedAlerts(pending);
        setEmailApproved(prefs.email_alerts_approved || false);
        setSmsApproved(prefs.sms_alerts_approved || false);
        setEmailRequested(prefs.email_alerts_requested);
        setSmsRequested(prefs.sms_alerts_requested);
      }

      // Change requests
      try {
        const reqs = await api.user.getChangeRequests();
        if (requestId !== profileRequestRef.current) return;
        setMyRequests(reqs || []);
      } catch (e) { }

    } catch (err) {
      if (requestId === profileRequestRef.current) setError(err.message || 'Failed to retrieve user profile data.');
    } finally {
      if (requestId === profileRequestRef.current) setLoading(false);
    }
  }, []);

  useEffect(() => {
    profileAliveRef.current = true;
    let initial = true;
    const stopPolling = startVisiblePolling(() => {
      const silent = !initial;
      initial = false;
      return loadAllData(silent);
    }, { intervalMs: 30000 });
    return () => {
      profileAliveRef.current = false;
      stopPolling();
      profileRequestRef.current += 1;
    };
  }, [loadAllData]);

  // Auto-dismiss success messages after 4s
  useEffect(() => {
    if (successMsg) {
      const t = setTimeout(() => setSuccessMsg(null), 4000);
      return () => clearTimeout(t);
    }
  }, [successMsg]);



  const fetchUnifiedLogs = async (filters = logFiltersRef.current) => {
    const requestId = ++logRequestRef.current;
    setLogLoading(true);
    setLogError(null);
    try {
      const [dispatches, notifs] = await Promise.all([
        api.user.getAlertHistory({
          status: filters.status,
          startDate: filters.start,
          endDate: filters.end,
        }),
        api.notifications.getHistory({
          severity: filters.severity,
          startDate: filters.start,
          endDate: filters.end,
        }),
      ]);
      if (requestId !== logRequestRef.current) return;

      const formattedDispatches = (dispatches || []).map(d => ({
        id: `dispatch_${d.id}`,
        timestamp: d.sent_at,
        category: 'dispatch',
        title: `Code ${d.alert_code} Alert (${d.channel.toUpperCase()})`,
        recipient: d.recipient_address,
        details: d.subject || d.message,
        status: d.status,
        severity: null,
        raw: d,
      }));

      const seenNotifKeys = new Set();
      const formattedNotifs = [];
      for (const n of (notifs || [])) {
        const key = `${n.hex || n.callsign || ''}_${n.anomaly_type || ''}`.toLowerCase();
        if (!seenNotifKeys.has(key)) {
          seenNotifKeys.add(key);
          formattedNotifs.push({
            id: `notif_${n.id}`,
            timestamp: n.detected_at,
            category: 'notification',
            title: `${n.anomaly_type} (${n.callsign || n.hex})`,
            recipient: `HEX: ${n.hex}`,
            details: n.description,
            status: 'detected',
            severity: n.severity_level,
            raw: n,
          });
        }
      }

      const combined = [...formattedDispatches, ...formattedNotifs].sort(
        (a, b) => new Date(b.timestamp) - new Date(a.timestamp)
      );

      setUnifiedLogs(combined);
    } catch (e) {
      if (requestId !== logRequestRef.current) return;
      setLogError(e.message || 'Could not load notification history.');
    } finally {
      if (requestId === logRequestRef.current) setLogLoading(false);
    }
  };

  useEffect(() => {
    fetchUnifiedLogs(logFiltersRef.current);
    return () => { logRequestRef.current += 1; };
  }, [logStartDate, logEndDate, logStatusFilter, logSeverityFilter]);

  // Direct Name Update
  const handleSaveProfileName = async (e) => {
    e.preventDefault();
    if (!fullName.trim()) return;
    setProfileSaving(true);
    setError(null);
    setSuccessMsg(null);
    try {
      await api.user.updateProfile({ full_name: fullName.trim() });
      setSuccessMsg('Full name updated successfully!');
      await loadAllData();
      setTimeout(() => setSuccessMsg(null), 4000);
    } catch (err) {
      setError(err.message || 'Failed to update profile name.');
    } finally {
      setProfileSaving(false);
    }
  };

  // Direct Change Password
  const handleChangePasswordSubmit = async (e) => {
    e.preventDefault();
    setError(null);
    setSuccessMsg(null);

    if (!oldPassword || !newPassword || !confirmPassword) {
      setError('All password fields are required.');
      return;
    }

    if (newPassword !== confirmPassword) {
      setError('New password and confirmation do not match.');
      return;
    }

    const valRes = validatePassword(newPassword);
    if (!valRes.valid) {
      setError('New password does not meet the strong security policy rules.');
      return;
    }

    setPwSaving(true);
    try {
      await api.auth.changePassword(oldPassword, newPassword);
      setSuccessMsg('Password changed successfully!');
      setOldPassword('');
      setNewPassword('');
      setConfirmPassword('');
      setTimeout(() => setSuccessMsg(null), 5000);
    } catch (err) {
      setError(err.message || 'Failed to change password.');
    } finally {
      setPwSaving(false);
    }
  };

  // Submit Sensitive Change Request for Admin Approval
  const handleSubmitChangeRequest = async (e) => {
    e.preventDefault();
    if (requestType === 'password_change') return handleChangePasswordSubmit(e);
    setReqSubmitting(true);
    setError(null);
    setSuccessMsg(null);

    try {
      let payload = {};
      if (requestType === 'email_change') {
        if (!reqEmail.trim()) throw new Error('New email address is required.');
        payload = { email: reqEmail.trim() };
      } else if (requestType === 'phone_change') {
        if (!reqPhone.trim()) throw new Error('New phone number is required.');
        payload = { phone_number: reqPhone.trim() };
      } else if (requestType === 'role_change') {
        payload = { role: 'admin' };
      } else if (requestType === 'menu_access') {
        payload = { allowed_menus: reqMenus };
      }

      const res = await api.user.submitChangeRequest(requestType, payload);
      setSuccessMsg(res.message || 'Request submitted successfully. Waiting for administrator approval.');
      setReqEmail('');
      setReqPhone('');
      setNewPassword('');
      setConfirmPassword('');
      setOldPassword('');
      await loadAllData();
      setTimeout(() => setSuccessMsg(null), 5000);
    } catch (err) {
      setError(err.message || 'Failed to submit change request.');
    } finally {
      setReqSubmitting(false);
    }
  };

  const toggleReqMenu = (key) => {
    setReqMenus(prev => prev.includes(key) ? prev.filter(m => m !== key) : [...prev, key]);
  };

  const handleCheckboxChange = (code) => {
    setSelectedAlerts(prev => prev.includes(code) ? prev.filter(c => c !== code) : [...prev, code].sort());
  };

  const handleSubmitAlertPrefs = async (e) => {
    e.preventDefault();
    setSaving(true);
    setError(null);
    setSuccessMsg(null);
    try {
      await api.user.updateAlertPreferences(selectedAlerts);
      setSuccessMsg('Alert preferences update request submitted for admin approval.');
      await loadAllData();
      setTimeout(() => setSuccessMsg(null), 4000);
    } catch (err) {
      setError(err.message || 'Failed to save alert preferences.');
    } finally {
      setSaving(false);
    }
  };

  const handleChannelRequest = async (channel, action) => {
    setActionLoading(true);
    setError(null);
    setSuccessMsg(null);
    try {
      await api.user.requestChannelChange(channel, action);
      setSuccessMsg(`Channel transition request (${action.toUpperCase()}) submitted for admin review.`);
      await loadAllData();
      setTimeout(() => setSuccessMsg(null), 4000);
    } catch (err) {
      setError(err.message || 'Failed to request channel changes.');
    } finally {
      setActionLoading(false);
    }
  };

  // User Initials
  const getInitials = (name) => {
    if (!name) return 'U';
    const parts = name.trim().split(' ');
    if (parts.length >= 2) return (parts[0][0] + parts[parts.length - 1][0]).toUpperCase();
    return name.slice(0, 2).toUpperCase();
  };

  return (
    <div className={`min-h-screen w-full flex flex-col font-display overflow-y-auto ${isDark ? 'bg-[#060814] text-white' : 'bg-slate-50 text-slate-900'}`}>
      {/* Header Banner */}
      <header className={`border-b backdrop-blur-md px-8 py-6 flex flex-col md:flex-row justify-between items-start md:items-center gap-4 ${isDark ? 'border-[#16223A] bg-[#0A112B]/80' : 'border-slate-200 bg-white/80'}`}>
        <div className="flex items-center gap-4">
          <div className="w-14 h-14 rounded-2xl bg-gradient-to-tr from-purple-600 via-blue-600 to-indigo-500 p-0.5 shadow-lg shadow-purple-500/20">
            <div className={`w-full h-full rounded-[14px] flex items-center justify-center font-black text-xl text-purple-400 tracking-wider ${isDark ? 'bg-[#0A112B]' : 'bg-white'}`}>
              {getInitials(userState?.full_name)}
            </div>
          </div>

          <div>
            <div className="flex items-center gap-2.5">
              <h1 className={`text-xl font-bold tracking-tight ${isDark ? 'text-white' : 'text-slate-900'}`}>{userState?.full_name || 'User Profile'}</h1>
              <span className={`px-2.5 py-0.5 rounded-full text-[9px] font-black uppercase tracking-widest border ${
                userState?.role === 'admin'
                  ? (isDark ? 'bg-purple-950/40 border-purple-500/40 text-purple-400' : 'bg-purple-100 border-purple-300 text-purple-700')
                  : (isDark ? 'bg-blue-950/40 border-blue-500/40 text-blue-400' : 'bg-blue-100 border-blue-300 text-blue-700')
              }`}>
                {userState?.role || 'USER'}
              </span>
            </div>
            <p className={`text-xs font-light font-body mt-0.5 ${isDark ? 'text-[#A6B0D0]' : 'text-slate-500'}`}>{userState?.email} · Account Status: <span className="text-emerald-400 font-semibold">Active &amp; Approved</span></p>
          </div>
        </div>

        <a
          href="/"
          className={`px-4 py-2 transition-all rounded-xl text-xs font-semibold tracking-wide cursor-pointer flex items-center gap-2 border ${isDark ? 'bg-[#0A112B] border-[#16223A] hover:bg-[#0F1A2E] hover:border-[#16223A]' : 'bg-white border-slate-300 hover:bg-slate-50 hover:border-slate-400'}`}
        >
          ← Return to Airspace Map
        </a>
      </header>

      {/* Main Content Area */}
      <div className="flex-1 max-w-6xl w-full mx-auto p-6 md:p-10 pb-32 space-y-6">
        {/* Notifications */}
        {error && (
          <div className="p-4 rounded-xl bg-red-950/20 border border-red-500/30 text-red-400 text-xs font-semibold flex items-center justify-between">
            <div className="flex items-center gap-2">
              <span>🚨</span>
              <div>{error}</div>
            </div>
            <button onClick={() => setError(null)} className="text-red-500 hover:text-red-200 cursor-pointer">✕</button>
          </div>
        )}

        {successMsg && (
          <div className="p-4 rounded-xl bg-emerald-950/20 border border-emerald-500/30 text-emerald-400 text-xs font-semibold flex items-center justify-between">
            <div className="flex items-center gap-2">
              <span>✅</span>
              <div>{successMsg}</div>
            </div>
            <button onClick={() => setSuccessMsg(null)} className="text-emerald-500 hover:text-emerald-200 cursor-pointer">✕</button>
          </div>
        )}

        {/* Navigation Tabs */}
        <div className={`flex gap-2 font-display text-xs font-bold border-b ${isDark ? 'border-[#16223A]' : 'border-slate-200'}`}>
          <button
            onClick={() => setActiveTab('info')}
            className={`pb-3 px-4 border-b-2 transition-all cursor-pointer flex items-center gap-2 ${activeTab === 'info' ? 'border-purple-500 text-purple-400' : `border-transparent ${isDark ? 'text-[#A6B0D0] hover:text-white' : 'text-slate-500 hover:text-slate-900'}`}`}
          >
            <span>👤</span> Personal Info &amp; Clearance Requests
          </button>


          <button
            onClick={() => setActiveTab('alerts')}
            className={`pb-3 px-4 border-b-2 transition-all cursor-pointer flex items-center gap-2 ${activeTab === 'alerts' ? 'border-purple-500 text-purple-400' : `border-transparent ${isDark ? 'text-[#A6B0D0] hover:text-white' : 'text-slate-500 hover:text-slate-900'}`}`}
          >
            <span>📢</span> Alert Rules &amp; Channels
          </button>

          <button
            onClick={() => setActiveTab('logs')}
            className={`pb-3 px-4 border-b-2 transition-all cursor-pointer flex items-center gap-2 ${activeTab === 'logs' ? 'border-purple-500 text-purple-400' : `border-transparent ${isDark ? 'text-[#A6B0D0] hover:text-white' : 'text-slate-500 hover:text-slate-900'}`}`}
          >
            <span>📜</span> Security Alerts &amp; Notifications Log
          </button>
        </div>

        {/* TAB 1: Personal Info & Requests */}
        {activeTab === 'info' && (
          <div className="space-y-6 font-body">
            {/* Direct Name Update Card */}
            <div className={`p-6 rounded-2xl space-y-4 shadow-xl border ${isDark ? 'bg-[#0A112B] border-[#16223A]' : 'bg-white border-slate-200'}`}>
              <h2 className={`text-xs font-bold uppercase tracking-wider font-display ${isDark ? 'text-[#EEEEF5]' : 'text-slate-900'}`}>Personal Profile Details</h2>

              <form onSubmit={handleSaveProfileName} className="grid grid-cols-1 sm:grid-cols-2 gap-4">
                <div>
                  <label className={`block text-[10px] font-bold uppercase mb-1 ${isDark ? 'text-[#A6B0D0]' : 'text-slate-500'}`}>Full Name (Directly Editable)</label>
                  <div className="flex gap-2">
                    <input
                      type="text"
                      required
                      value={fullName}
                      onChange={e => setFullName(e.target.value)}
                      className={`flex-1 rounded-xl px-4 py-2.5 text-xs focus:outline-none focus:border-purple-500 border ${isDark ? 'bg-[#060814] border-[#16223A] text-white' : 'bg-white border-slate-300 text-slate-900'}`}
                    />
                    <button
                      type="submit"
                      disabled={profileSaving}
                      className="px-4 py-2.5 bg-purple-600 hover:bg-purple-500 rounded-xl text-xs font-bold text-white cursor-pointer disabled:opacity-50 transition-all shadow-md shadow-purple-500/10"
                    >
                      {profileSaving ? 'Saving...' : 'Save Name'}
                    </button>
                  </div>
                </div>

                <div>
                  <label className={`block text-[10px] font-bold uppercase mb-1 ${isDark ? 'text-[#A6B0D0]' : 'text-slate-500'}`}>Email Address</label>
                  <div className={`px-4 py-2.5 rounded-xl text-xs font-mono border ${isDark ? 'bg-[#060814] border-[#16223A] text-[#EEEEF5]' : 'bg-slate-50 border-slate-200 text-slate-900'}`}>
                    {userState?.email}
                  </div>
                </div>

                <div>
                  <label className={`block text-[10px] font-bold uppercase mb-1 ${isDark ? 'text-[#A6B0D0]' : 'text-slate-500'}`}>Phone Number</label>
                  <div className={`px-4 py-2.5 rounded-xl text-xs font-mono border ${isDark ? 'bg-[#060814] border-[#16223A] text-[#EEEEF5]' : 'bg-slate-50 border-slate-200 text-slate-900'}`}>
                    {userState?.phone_number || 'N/A'}
                  </div>
                </div>

                <div>
                  <label className={`block text-[10px] font-bold uppercase mb-1 ${isDark ? 'text-[#A6B0D0]' : 'text-slate-500'}`}>Role Clearance Tier</label>
                  <div className={`px-4 py-2.5 rounded-xl text-xs font-bold text-purple-400 uppercase tracking-widest border border-purple-500/30 ${isDark ? 'bg-[#060814]' : 'bg-slate-50'}`}>
                    {userState?.role}
                  </div>
                </div>
              </form>
            </div>

            {/* Request Sensitive Updates / Admin Clearance */}
            <div className={`p-6 rounded-2xl space-y-4 shadow-xl border ${isDark ? 'bg-[#0A112B] border-[#16223A]' : 'bg-white border-slate-200'}`}>
              <div>
                <h2 className={`text-xs font-bold uppercase tracking-wider font-display ${isDark ? 'text-[#EEEEF5]' : 'text-slate-900'}`}>Request Sensitive Detail &amp; Access Changes</h2>
                <p className={`text-[11px] ${isDark ? 'text-[#8492D3]' : 'text-slate-400'}`}>Sensitive changes (Email, Phone, Admin Role, Extra Menu Clearances) require administrator approval before taking effect.</p>
              </div>

              <form onSubmit={handleSubmitChangeRequest} className="space-y-4">
                <div>
                  <label className={`block text-[10px] font-bold uppercase mb-1.5 ${isDark ? 'text-[#A6B0D0]' : 'text-slate-500'}`}>Select Change Request Type</label>
                  <select
                    value={requestType}
                    onChange={e => setRequestType(e.target.value)}
                    className={`w-full rounded-xl px-4 py-2.5 text-xs focus:outline-none focus:border-purple-500 font-bold cursor-pointer border ${isDark ? 'bg-[#060814] border-[#16223A] text-white' : 'bg-white border-slate-300 text-slate-900'}`}
                  >
                    <option value="email_change">Request Email Address Change</option>
                    <option value="phone_change">Request Phone Number Change</option>
                    <option value="role_change">Request Admin Role Promotion</option>
                    <option value="menu_access">Request Additional Menu Access Clearances</option>
                    <option value="password_change">🔑 Change Password (Immediate, Current Password Required)</option>
                  </select>
                </div>

                {requestType === 'email_change' && (
                  <div>
                    <label className={`block text-[10px] font-bold uppercase mb-1 ${isDark ? 'text-[#A6B0D0]' : 'text-slate-500'}`}>Desired New Email Address</label>
                    <input
                      type="email"
                      required
                      placeholder="new.email@airspace.net"
                      value={reqEmail}
                      onChange={e => setReqEmail(e.target.value)}
                      className={`w-full rounded-xl px-4 py-2.5 text-xs focus:outline-none focus:border-purple-500 border ${isDark ? 'bg-[#060814] border-[#16223A] text-white' : 'bg-white border-slate-300 text-slate-900'}`}
                    />
                  </div>
                )}

                {requestType === 'phone_change' && (
                  <div>
                    <label className={`block text-[10px] font-bold uppercase mb-1 ${isDark ? 'text-[#A6B0D0]' : 'text-slate-500'}`}>Desired New Phone Number</label>
                    <input
                      type="tel"
                      required
                      placeholder="+91 98765 43210"
                      value={reqPhone}
                      onChange={e => setReqPhone(e.target.value)}
                      className={`w-full rounded-xl px-4 py-2.5 text-xs focus:outline-none focus:border-purple-500 border ${isDark ? 'bg-[#060814] border-[#16223A] text-white' : 'bg-white border-slate-300 text-slate-900'}`}
                    />
                  </div>
                )}

                {requestType === 'role_change' && (
                  <div className="p-3.5 bg-purple-950/20 border border-purple-500/30 rounded-xl text-xs text-purple-300">
                    👑 Requesting promotion to <strong className="uppercase">ADMIN</strong> role. Admins gain access to the Admin Control Panel and user management tools.
                  </div>
                )}

                {requestType === 'menu_access' && (
                  <div>
                    <label className={`block text-[10px] font-bold uppercase mb-2 ${isDark ? 'text-[#A6B0D0]' : 'text-slate-500'}`}>Request Menu Access Permissions</label>
                    <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                      {SYSTEM_MENUS.map(m => (
                        <label key={m.key} className={`flex items-center gap-2.5 p-3 rounded-xl border cursor-pointer ${isDark ? 'border-[#16223A] bg-[#060814]' : 'border-slate-200 bg-slate-50'}`}>
                          <input
                            type="checkbox"
                            checked={reqMenus.includes(m.key)}
                            onChange={() => toggleReqMenu(m.key)}
                            className={`rounded text-purple-600 focus:ring-0 cursor-pointer border ${isDark ? 'border-[#16223A]' : 'border-slate-300'}`}
                          />
                          <span className="text-xs font-semibold">{m.label}</span>
                        </label>
                      ))}
                    </div>
                  </div>
                )}

                {requestType === 'password_change' && (
                  <div className="space-y-4 pt-1">
                    <div>
                      <label className={`block text-[10px] font-bold uppercase mb-1 ${isDark ? 'text-[#A6B0D0]' : 'text-slate-500'}`}>Current Password</label>
                      <div className="relative">
                        <input
                          type={showOldPw ? 'text' : 'password'}
                          required
                          value={oldPassword}
                          onChange={e => setOldPassword(e.target.value)}
                          className={`w-full rounded-xl px-4 py-2.5 text-xs focus:outline-none focus:border-purple-500 pr-10 border ${isDark ? 'bg-[#060814] border-[#16223A] text-white' : 'bg-white border-slate-300 text-slate-900'}`}
                        />
                        <button type="button" onClick={() => setShowOldPw(!showOldPw)} className={`absolute right-3 top-2.5 text-xs cursor-pointer ${isDark ? 'text-[#8492D3] hover:text-white' : 'text-slate-400 hover:text-slate-900'}`}>
                          {showOldPw ? '🙈' : '👁️'}
                        </button>
                      </div>
                    </div>

                    <div>
                      <label className={`block text-[10px] font-bold uppercase mb-1 ${isDark ? 'text-[#A6B0D0]' : 'text-slate-500'}`}>New Strong Password</label>
                      <div className="relative">
                        <input
                          type={showNewPw ? 'text' : 'password'}
                          required
                          value={newPassword}
                          onChange={e => setNewPassword(e.target.value)}
                          className={`w-full rounded-xl px-4 py-2.5 text-xs focus:outline-none focus:border-purple-500 pr-10 border ${isDark ? 'bg-[#060814] border-[#16223A] text-white' : 'bg-white border-slate-300 text-slate-900'}`}
                        />
                        <button type="button" onClick={() => setShowNewPw(!showNewPw)} className={`absolute right-3 top-2.5 text-xs cursor-pointer ${isDark ? 'text-[#8492D3] hover:text-white' : 'text-slate-400 hover:text-slate-900'}`}>
                          {showNewPw ? '🙈' : '👁️'}
                        </button>
                      </div>
                    </div>

                    {/* Strength Indicators */}
                    {newPassword && (() => {
                      const passedCount = PASSWORD_RULES.filter(r => r.test(newPassword)).length;
                      return (
                        <div className={`space-y-2 p-3 rounded-xl border ${isDark ? 'bg-[#060814] border-[#16223A]' : 'bg-slate-50 border-slate-200'}`}>
                          <div className="flex gap-1.5 h-1.5 w-full">
                            {[1, 2, 3, 4, 5].map(step => (
                              <div
                                key={step}
                                className={`flex-1 rounded-full transition-all ${
                                  passedCount >= step
                                    ? passedCount >= 5 ? 'bg-emerald-500' : passedCount >= 3 ? 'bg-amber-500' : 'bg-red-500'
                                    : (isDark ? 'bg-[#0F1A2E]' : 'bg-slate-200')
                                }`}
                              />
                            ))}
                          </div>

                          <div className="grid grid-cols-2 gap-1 text-[10px]">
                            {PASSWORD_RULES.map(rule => {
                              const ok = rule.test(newPassword);
                              return (
                                <div key={rule.id} className={ok ? 'text-emerald-400 font-semibold' : (isDark ? 'text-[#8492D3]' : 'text-slate-400')}>
                                  {ok ? '✓' : '✗'} {rule.label}
                                </div>
                              );
                            })}
                          </div>
                        </div>
                      );
                    })()}

                    <div>
                      <label className={`block text-[10px] font-bold uppercase mb-1 ${isDark ? 'text-[#A6B0D0]' : 'text-slate-500'}`}>Confirm New Password</label>
                      <div className="relative">
                        <input
                          type={showConfirmPw ? 'text' : 'password'}
                          required
                          value={confirmPassword}
                          onChange={e => setConfirmPassword(e.target.value)}
                          className={`w-full rounded-xl px-4 py-2.5 text-xs focus:outline-none focus:border-purple-500 pr-10 border ${isDark ? 'bg-[#060814] border-[#16223A] text-white' : 'bg-white border-slate-300 text-slate-900'}`}
                        />
                        <button type="button" onClick={() => setShowConfirmPw(!showConfirmPw)} className={`absolute right-3 top-2.5 text-xs cursor-pointer ${isDark ? 'text-[#8492D3] hover:text-white' : 'text-slate-400 hover:text-slate-900'}`}>
                          {showConfirmPw ? '🙈' : '👁️'}
                        </button>
                      </div>
                    </div>
                  </div>
                )}

                <div className="flex justify-end pt-1">
                  <button
                    type="submit"
                    disabled={reqSubmitting || pwSaving}
                    className="px-5 py-2.5 bg-purple-600 hover:bg-purple-500 rounded-xl text-xs font-bold text-white cursor-pointer shadow-md shadow-purple-500/10 disabled:opacity-50"
                  >
                    {requestType === 'password_change' ? (pwSaving ? 'Changing Password...' : 'Change Password') : reqSubmitting ? 'Submitting Request...' : 'Submit Request for Admin Approval'}
                  </button>
                </div>
              </form>
            </div>

            {/* My Requests History Queue */}
            <div className="space-y-3 font-body">
              <h2 className={`text-xs font-bold uppercase tracking-wider border-b pb-1.5 font-display ${isDark ? 'text-[#A6B0D0] border-[#16223A]' : 'text-slate-500 border-slate-200'}`}>My Submitted Change Requests</h2>

              {myRequests.length === 0 ? (
                <div className={`py-6 text-center text-xs ${isDark ? 'text-zinc-600' : 'text-slate-400'}`}>No change requests submitted yet.</div>
              ) : (
                <div className={`border rounded-2xl overflow-hidden shadow-xl ${isDark ? 'border-[#16223A] bg-[#0A112B]' : 'border-slate-200 bg-white'}`}>
                  <table className="w-full text-left text-xs border-collapse">
                    <thead>
                      <tr className={`border-b text-[9px] font-bold uppercase tracking-widest ${isDark ? 'bg-[#0A112B] border-[#16223A] text-[#A6B0D0]' : 'bg-white border-slate-200 text-slate-500'}`}>
                        <th className="px-6 py-3.5">Submitted Date</th>
                        <th className="px-6 py-3.5">Request Type</th>
                        <th className="px-6 py-3.5">Requested Details</th>
                        <th className="px-6 py-3.5 text-right">Approval Status</th>
                      </tr>
                    </thead>
                    <tbody className={`divide-y ${isDark ? 'divide-zinc-850 text-[#EEEEF5]' : 'divide-slate-200 text-slate-900'}`}>
                      {myRequests.map(r => (
                        <tr key={r.id} className={isDark ? 'hover:bg-[#0F1A2E]/10' : 'hover:bg-slate-50'}>
                          <td className={`px-6 py-4 font-mono ${isDark ? 'text-[#A6B0D0]' : 'text-slate-500'}`}>{formatDateTime(r.created_at, undefined, { seconds: true })}</td>
                          <td className="px-6 py-4 uppercase font-bold text-[9px] text-purple-400">{r.request_type}</td>
                          <td className={`px-6 py-4 font-mono ${isDark ? 'text-[#EEEEF5]' : 'text-slate-900'}`}>
                            {r.request_type === 'email_change' && <span>New email: {r.requested_data.email}</span>}
                            {r.request_type === 'phone_change' && <span>New phone: {r.requested_data.phone_number}</span>}
                            {r.request_type === 'role_change' && <span>Role: {r.requested_data.role}</span>}
                            {r.request_type === 'menu_access' && <span>Menus: {(r.requested_data.allowed_menus || []).join(', ')}</span>}
                            {r.request_type === 'password_change' && <span>Requested password update (Masked for security)</span>}
                          </td>
                          <td className="px-6 py-4 text-right font-bold">
                            {r.status === 'approved' && <span className="px-2.5 py-1 rounded-full bg-emerald-950/40 border border-emerald-500/40 text-emerald-400 text-[9px]">✓ APPROVED</span>}
                            {r.status === 'rejected' && <span className="px-2.5 py-1 rounded-full bg-red-950/40 border border-red-500/40 text-red-400 text-[9px]">✕ REJECTED</span>}
                            {r.status === 'pending' && <span className="px-2.5 py-1 rounded-full bg-amber-950/40 border border-amber-500/40 text-amber-400 text-[9px] animate-pulse">⏳ PENDING REVIEW</span>}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          </div>
        )}


        {/* TAB 3: Alert Rules & Channels */}
        {activeTab === 'alerts' && (
          <div className="space-y-6 font-body">
            {requestedAlerts !== null && (
              <div className="p-4 rounded-xl bg-amber-950/20 border border-amber-500/30 text-amber-300 text-xs font-semibold space-y-1">
                <div className="flex items-center gap-2">
                  <span>⏳</span>
                  <div>Preferences Change Pending Admin Review</div>
                </div>
                <div className={`text-[10px] font-light pl-6 ${isDark ? 'text-[#A6B0D0]' : 'text-slate-500'}`}>
                  Active rules in enforcement: {activeAlerts.map(c => `Code ${c}`).join(', ')}. Your new selection is queued for approval.
                </div>
              </div>
            )}

            {/* Channels Grid */}
            <div className={`space-y-4 p-6 rounded-2xl shadow-xl border ${isDark ? 'bg-[#0A112B] border-[#16223A]' : 'bg-white border-slate-200'}`}>
              <h2 className={`text-xs font-bold uppercase tracking-wider border-b pb-2 font-display ${isDark ? 'text-[#EEEEF5] border-[#16223A]' : 'text-slate-900 border-slate-200'}`}>Alert Delivery Channels</h2>

              <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
                {/* Email Channel Card */}
                <div className={`p-4 rounded-xl border space-y-3 ${isDark ? 'bg-[#060814] border-[#16223A]' : 'bg-slate-50 border-slate-200'}`}>
                  <div className="flex items-center justify-between text-xs">
                    <span className={`font-medium ${isDark ? 'text-[#A6B0D0]' : 'text-slate-500'}`}>Email Alerts Status:</span>
                    {emailApproved ? (
                      emailRequested === false ? (
                        <span className="px-2 py-0.5 rounded-full bg-red-950/20 border border-red-500/30 text-red-400 text-[9px] font-bold uppercase">Stop Pending Review</span>
                      ) : (
                        <span className="px-2 py-0.5 rounded-full bg-emerald-950/20 border border-emerald-500/30 text-emerald-400 text-[9px] font-bold uppercase animate-pulse">Approved</span>
                      )
                    ) : (
                      emailRequested === true ? (
                        <span className="px-2 py-0.5 rounded-full bg-amber-950/20 border border-amber-500/30 text-amber-400 text-[9px] font-bold uppercase animate-pulse">Request Pending</span>
                      ) : (
                        <span className={`px-2 py-0.5 rounded-full border text-[9px] font-bold uppercase ${isDark ? 'bg-[#0A112B] border-[#16223A] text-[#8492D3]' : 'bg-white border-slate-200 text-slate-400'}`}>Disabled</span>
                      )
                    )}
                  </div>

                  <div className="flex justify-end pt-1">
                    {emailApproved ? (
                      <button
                        onClick={() => handleChannelRequest('email', 'stop')}
                        disabled={actionLoading || emailRequested === false}
                        className="px-3 py-1.5 bg-red-950/40 border border-red-500/30 text-red-400 hover:bg-red-900/20 rounded-lg text-[10px] font-bold uppercase tracking-wider transition-colors disabled:opacity-50 cursor-pointer"
                      >
                        {emailRequested === false ? 'Stop Requested' : 'Stop Email Alerts'}
                      </button>
                    ) : (
                      <button
                        onClick={() => handleChannelRequest('email', 'start')}
                        disabled={actionLoading || emailRequested === true}
                        className="px-3 py-1.5 bg-emerald-950/40 border border-emerald-500/30 text-emerald-400 hover:bg-emerald-900/20 rounded-lg text-[10px] font-bold uppercase tracking-wider transition-colors disabled:opacity-50 cursor-pointer"
                      >
                        {emailRequested === true ? 'Request Pending' : 'Request Email Alerts'}
                      </button>
                    )}
                  </div>
                </div>

                {/* SMS Channel Card */}
                <div className={`p-4 rounded-xl border space-y-3 ${isDark ? 'bg-[#060814] border-[#16223A]' : 'bg-slate-50 border-slate-200'}`}>
                  <div className="flex items-center justify-between text-xs">
                    <span className={`font-medium ${isDark ? 'text-[#A6B0D0]' : 'text-slate-500'}`}>SMS Alerts Status:</span>
                    {smsApproved ? (
                      smsRequested === false ? (
                        <span className="px-2 py-0.5 rounded-full bg-red-950/20 border border-red-500/30 text-red-400 text-[9px] font-bold uppercase">Stop Pending Review</span>
                      ) : (
                        <span className="px-2 py-0.5 rounded-full bg-emerald-950/20 border border-emerald-500/30 text-emerald-400 text-[9px] font-bold uppercase animate-pulse">Approved</span>
                      )
                    ) : (
                      smsRequested === true ? (
                        <span className="px-2 py-0.5 rounded-full bg-amber-950/20 border border-amber-500/30 text-amber-400 text-[9px] font-bold uppercase animate-pulse">Request Pending</span>
                      ) : (
                        <span className={`px-2 py-0.5 rounded-full border text-[9px] font-bold uppercase ${isDark ? 'bg-[#0A112B] border-[#16223A] text-[#8492D3]' : 'bg-white border-slate-200 text-slate-400'}`}>Disabled</span>
                      )
                    )}
                  </div>

                  <div className="flex justify-end pt-1">
                    {smsApproved ? (
                      <button
                        onClick={() => handleChannelRequest('sms', 'stop')}
                        disabled={actionLoading || smsRequested === false}
                        className="px-3 py-1.5 bg-red-950/40 border border-red-500/30 text-red-400 hover:bg-red-900/20 rounded-lg text-[10px] font-bold uppercase tracking-wider transition-colors disabled:opacity-50 cursor-pointer"
                      >
                        {smsRequested === false ? 'Stop Requested' : 'Stop SMS Alerts'}
                      </button>
                    ) : (
                      <button
                        onClick={() => handleChannelRequest('sms', 'start')}
                        disabled={actionLoading || smsRequested === true}
                        className="px-3 py-1.5 bg-emerald-950/40 border border-emerald-500/30 text-emerald-400 hover:bg-emerald-900/20 rounded-lg text-[10px] font-bold uppercase tracking-wider transition-colors disabled:opacity-50 cursor-pointer"
                      >
                        {smsRequested === true ? 'Request Pending' : 'Request SMS Alerts'}
                      </button>
                    )}
                  </div>
                </div>
              </div>
            </div>

            {/* Checklist Form */}
            <div className={`space-y-4 p-6 rounded-2xl shadow-xl border ${isDark ? 'bg-[#0A112B] border-[#16223A]' : 'bg-white border-slate-200'}`}>
              <h2 className={`text-xs font-bold uppercase tracking-wider border-b pb-2 font-display ${isDark ? 'text-[#EEEEF5] border-[#16223A]' : 'text-slate-900 border-slate-200'}`}>Alert Filter Selection</h2>

              {loading ? (
                <div className={`py-6 text-center text-xs ${isDark ? 'text-[#8492D3]' : 'text-slate-400'}`}>Loading configurations...</div>
              ) : (
                <form onSubmit={handleSubmitAlertPrefs} className="space-y-3 font-body">
                  {ALERT_TYPES.map(item => (
                    <div key={item.code} className={`flex items-start gap-3 p-3.5 rounded-xl transition-all border ${isDark ? 'hover:bg-[#0A112B]/20 border-[#16223A]/60 bg-[#060814]' : 'hover:bg-slate-100 border-slate-200 bg-slate-50'}`}>
                      <input
                        type="checkbox"
                        id={`alert-${item.code}`}
                        checked={selectedAlerts.includes(item.code)}
                        onChange={() => handleCheckboxChange(item.code)}
                        className={`rounded focus:ring-purple-500 text-purple-600 h-4.5 w-4.5 mt-0.5 cursor-pointer border ${isDark ? 'border-[#16223A] bg-[#0A112B]' : 'border-slate-300 bg-white'}`}
                      />
                      <label htmlFor={`alert-${item.code}`} className="flex-1 select-none cursor-pointer">
                        <div className={`text-xs font-bold flex items-center gap-1.5 ${isDark ? 'text-white' : 'text-slate-900'}`}>
                          <span className={`px-1.5 py-0.5 rounded font-mono text-[10px] ${isDark ? 'bg-[#0F1A2E] text-[#A6B0D0]' : 'bg-slate-100 text-slate-500'}`}>Code {item.code}</span>
                          {item.name}
                        </div>
                        <div className={`text-[10px] mt-1 leading-relaxed ${isDark ? 'text-[#8492D3]' : 'text-slate-400'}`}>{item.desc}</div>
                      </label>
                    </div>
                  ))}

                  <div className="flex justify-end pt-2">
                    <button
                      type="submit"
                      disabled={saving}
                      className="px-5 py-2.5 bg-purple-600 hover:bg-purple-500 rounded-xl text-xs font-bold text-white tracking-wide transition-all shadow-md shadow-purple-500/10 cursor-pointer disabled:opacity-50"
                    >
                      {saving ? 'Submitting...' : 'Save Selected Alert Preferences'}
                    </button>
                  </div>
                </form>
              )}
            </div>
          </div>
        )}

        {/* TAB 3: Consolidated Security Alerts & Threat Notifications Log */}
        {activeTab === 'logs' && (() => {
          const filteredRows = unifiedLogs.filter(item => {
            if (logCategory === 'dispatches' && item.category !== 'dispatch') return false;
            if (logCategory === 'notifications' && item.category !== 'notification') return false;
            if (logStatusFilter !== 'all' && item.category === 'dispatch' && item.status !== logStatusFilter) return false;
            if (logSeverityFilter !== 'all' && item.category === 'notification' && item.severity !== logSeverityFilter) return false;
            if (logSearchQuery.trim()) {
              const q = logSearchQuery.toLowerCase();
              const matchTitle = item.title.toLowerCase().includes(q);
              const matchRecipient = item.recipient.toLowerCase().includes(q);
              const matchDetails = (item.details || '').toLowerCase().includes(q);
              if (!matchTitle && !matchRecipient && !matchDetails) return false;
            }
            return true;
          });

          return (
            <div className="space-y-4 font-body">
              <div className="flex flex-col sm:flex-row justify-between items-start sm:items-center gap-4">
                <div>
                  <h2 className={`text-xs font-bold uppercase tracking-wider font-display flex items-center gap-2 ${isDark ? 'text-[#EEEEF5]' : 'text-slate-900'}`}>
                    <span>📜 Consolidated Security Alerts &amp; Notifications Log</span>
                    <span className="px-2 py-0.5 rounded-full bg-purple-950/40 border border-purple-500/30 text-purple-400 text-[10px] font-mono font-bold">
                      {filteredRows.length} Total Log Records {!logStartDate && !logEndDate ? '(All History)' : (logStartDate === logEndDate ? '(Today)' : `(${formatDate(logStartDate)} to ${formatDate(logEndDate)})`)}
                    </span>
                  </h2>
                  <p className={`text-[10px] ${isDark ? 'text-[#8492D3]' : 'text-slate-400'}`}>All email/SMS dispatches and airspace threat notifications merged with live filters and infinite scrolling.</p>
                </div>

                {logError && <div role="alert" className="rounded-lg border border-rose-500/40 bg-rose-950/40 px-3 py-2 text-xs text-rose-300">{logError}</div>}

                {/* Quick Date Presets */}
                <div className={`flex items-center gap-1.5 p-1 border rounded-xl text-[10px] font-bold ${isDark ? 'bg-[#0A112B] border-[#16223A]' : 'bg-white border-slate-200'}`}>
                  <button
                    onClick={() => {
                      const today = new Date().toISOString().split('T')[0];
                      setLogStartDate(today);
                      setLogEndDate(today);
                    }}
                    className={`px-2.5 py-1 hover:bg-purple-600 hover:text-white rounded-lg transition-colors cursor-pointer ${isDark ? 'bg-[#0A112B] text-[#A6B0D0]' : 'bg-white text-slate-500'}`}
                  >
                    Today
                  </button>
                  <button
                    onClick={() => {
                      const end = new Date().toISOString().split('T')[0];
                      const d = new Date();
                      d.setDate(d.getDate() - 7);
                      const start = d.toISOString().split('T')[0];
                      setLogStartDate(start);
                      setLogEndDate(end);
                    }}
                    className={`px-2.5 py-1 hover:bg-purple-600 hover:text-white rounded-lg transition-colors cursor-pointer ${isDark ? 'bg-[#0A112B] text-[#A6B0D0]' : 'bg-white text-slate-500'}`}
                  >
                    Last 7 Days
                  </button>
                  <button
                    onClick={() => {
                      setLogStartDate('');
                      setLogEndDate('');
                    }}
                    className={`px-2.5 py-1 hover:bg-purple-600 hover:text-white rounded-lg transition-colors cursor-pointer ${isDark ? 'bg-[#0A112B] text-[#A6B0D0]' : 'bg-white text-slate-500'}`}
                  >
                    All Time
                  </button>
                </div>
              </div>

              {/* Master Filter Controls Grid */}
              <div className={`p-4 rounded-2xl grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-6 gap-3 items-end border ${isDark ? 'bg-[#0A112B] border-[#16223A]' : 'bg-white border-slate-200'}`}>
                <div>
                  <label className={`block text-[9px] font-bold uppercase mb-1 ${isDark ? 'text-[#A6B0D0]' : 'text-slate-500'}`}>Log Type</label>
                  <select
                    value={logCategory}
                    onChange={e => {
                      const val = e.target.value;
                      setLogCategory(val);
                      if (val === 'dispatches') setLogSeverityFilter('all');
                      if (val === 'notifications') setLogStatusFilter('all');
                    }}
                    className={`w-full rounded-xl px-3 py-2 text-xs focus:outline-none focus:border-purple-500 font-bold cursor-pointer border ${isDark ? 'bg-[#060814] border-[#16223A] text-white' : 'bg-white border-slate-300 text-slate-900'}`}
                  >
                    <option value="all">All Security &amp; Threat Logs</option>
                    <option value="dispatches">Email &amp; SMS Dispatches</option>
                    <option value="notifications">Airspace Threat Notifications</option>
                  </select>
                </div>

                <div>
                  <label className={`block text-[9px] font-bold uppercase mb-1 ${isDark ? 'text-[#A6B0D0]' : 'text-slate-500'}`}>Start Date</label>
                  <DateInput
                    type="date"
                    min={MIN_DB_DATE}
                    max={getTodayDateStr()}
                    value={logStartDate}
                    onChange={e => setLogStartDate(e.target.value)}
                    style={{ colorScheme: isDark ? 'dark' : 'light' }}
                    className={`w-full rounded-xl px-3 py-1.5 text-xs focus:outline-none focus:border-purple-500 cursor-pointer border ${isDark ? 'bg-[#060814] border-[#16223A] text-white' : 'bg-white border-slate-300 text-slate-900'}`}
                  />
                </div>

                <div>
                  <label className={`block text-[9px] font-bold uppercase mb-1 ${isDark ? 'text-[#A6B0D0]' : 'text-slate-500'}`}>End Date</label>
                  <DateInput
                    type="date"
                    min={MIN_DB_DATE}
                    max={getTodayDateStr()}
                    value={logEndDate}
                    onChange={e => setLogEndDate(e.target.value)}
                    style={{ colorScheme: isDark ? 'dark' : 'light' }}
                    className={`w-full rounded-xl px-3 py-1.5 text-xs focus:outline-none focus:border-purple-500 cursor-pointer border ${isDark ? 'bg-[#060814] border-[#16223A] text-white' : 'bg-white border-slate-300 text-slate-900'}`}
                  />
                </div>

                <div>
                  <label className={`block text-[9px] font-bold uppercase mb-1 ${isDark ? 'text-[#A6B0D0]' : 'text-slate-500'}`}>
                    Dispatch Status {logCategory === 'notifications' && <span className={`text-[8px] ${isDark ? 'text-zinc-600' : 'text-slate-400'}`}>(Disabled)</span>}
                  </label>
                  <select
                    value={logStatusFilter}
                    onChange={e => setLogStatusFilter(e.target.value)}
                    disabled={logCategory === 'notifications'}
                    className={`w-full rounded-xl px-3 py-2 text-xs focus:outline-none focus:border-purple-500 font-bold disabled:opacity-40 disabled:cursor-not-allowed border ${isDark ? 'bg-[#060814] border-[#16223A] text-white disabled:bg-[#0A112B]/50' : 'bg-white border-slate-300 text-slate-900 disabled:bg-slate-100'}`}
                  >
                    <option value="all">All Statuses</option>
                    <option value="sent">✓ Success Only (Sent)</option>
                    <option value="failed">✕ Failed Only (Error)</option>
                  </select>
                </div>

                <div>
                  <label className={`block text-[9px] font-bold uppercase mb-1 ${isDark ? 'text-[#A6B0D0]' : 'text-slate-500'}`}>
                    Threat Severity {logCategory === 'dispatches' && <span className={`text-[8px] ${isDark ? 'text-zinc-600' : 'text-slate-400'}`}>(Disabled)</span>}
                  </label>
                  <select
                    value={logSeverityFilter}
                    onChange={e => setLogSeverityFilter(e.target.value)}
                    disabled={logCategory === 'dispatches'}
                    className={`w-full rounded-xl px-3 py-2 text-xs focus:outline-none focus:border-purple-500 font-bold uppercase disabled:opacity-40 disabled:cursor-not-allowed border ${isDark ? 'bg-[#060814] border-[#16223A] text-white disabled:bg-[#0A112B]/50' : 'bg-white border-slate-300 text-slate-900 disabled:bg-slate-100'}`}
                  >
                    <option value="all">ALL SEVERITIES</option>
                    <option value="critical">🔴 CRITICAL ONLY</option>
                    <option value="high">🟠 HIGH ONLY</option>
                    <option value="medium">🟡 MEDIUM ONLY</option>
                    <option value="low">🟢 LOW ONLY</option>
                  </select>
                </div>

                <div className="flex gap-2">
                  <button
                    onClick={() => fetchUnifiedLogs()}
                    disabled={logLoading}
                    className="flex-1 px-3 py-2 bg-purple-600 hover:bg-purple-500 text-white font-bold text-xs rounded-xl transition-all cursor-pointer shadow-md shadow-purple-500/10"
                  >
                    {logLoading ? 'Filtering...' : 'Apply Filter'}
                  </button>
                  <button
                    onClick={() => {
                      setLogCategory('all');
                      setLogStatusFilter('all');
                      setLogSeverityFilter('all');
                      setLogStartDate('');
                      setLogEndDate('');
                      setLogSearchQuery('');
                    }}
                    className={`px-3 py-2 font-bold text-xs rounded-xl transition-all cursor-pointer border ${isDark ? 'bg-[#0A112B] border-[#16223A] hover:bg-[#0F1A2E] text-[#A6B0D0] hover:text-white' : 'bg-white border-slate-300 hover:bg-slate-50 text-slate-500 hover:text-slate-900'}`}
                  >
                    Reset
                  </button>
                </div>
              </div>

              {/* Search Bar */}
              <div className="relative">
                <input
                  type="text"
                  placeholder="🔍 Search log by callsign, email, hex, anomaly type, or description..."
                  value={logSearchQuery}
                  onChange={e => setLogSearchQuery(e.target.value)}
                  className={`w-full rounded-xl px-4 py-2.5 text-xs focus:outline-none focus:border-purple-500 border ${isDark ? 'bg-[#0A112B] border-[#16223A] text-white' : 'bg-white border-slate-300 text-slate-900'}`}
                />
              </div>

              {/* Scrollable Container with Scroller for Viewing Till End */}
              {logLoading ? (
                <div className={`py-8 text-center text-xs ${isDark ? 'text-[#8492D3]' : 'text-slate-400'}`}>Querying consolidated logs database...</div>
              ) : filteredRows.length === 0 ? (
                <div className={`py-12 text-center text-xs rounded-2xl border ${isDark ? 'text-[#8492D3] bg-[#0A112B] border-[#16223A]' : 'text-slate-400 bg-white border-slate-200'}`}>
                  No security dispatches or threat notifications match your selected filters.
                </div>
              ) : (
                <div className={`rounded-2xl shadow-xl overflow-hidden border ${isDark ? 'border-[#16223A] bg-[#0A112B]' : 'border-slate-200 bg-white'}`}>
                  <div className="max-h-[600px] overflow-y-auto overflow-x-auto scrollbar-thin">
                    <table className="w-full text-left text-xs border-collapse">
                      <thead className={`sticky top-0 z-10 border-b text-[9px] font-bold uppercase tracking-widest shadow-sm ${isDark ? 'bg-[#0A112B] border-[#16223A] text-[#A6B0D0]' : 'bg-white border-slate-200 text-slate-500'}`}>
                        <tr>
                          <th className="px-6 py-3.5">Timestamp (Latest First)</th>
                          <th className="px-6 py-3.5">Log Category</th>
                          <th className="px-6 py-3.5">Target / Callsign</th>
                          <th className="px-6 py-3.5">Details / Summary</th>
                          <th className="px-6 py-3.5 text-right">Status / Severity</th>
                        </tr>
                      </thead>
                      <tbody className={`divide-y ${isDark ? 'divide-zinc-850 text-[#EEEEF5]' : 'divide-slate-200 text-slate-900'}`}>
                        {filteredRows.map(row => {
                          const isDispatch = row.category === 'dispatch';
                          return (
                            <tr
                              key={row.id}
                              onClick={() => {
                                const link = row.category !== 'dispatch' ? adsbAlertLink(row.raw, adsbPath('/')) : null;
                                if (link) { window.location.href = link; return; }
                                const hexMatch = row.raw?.hex || row.raw?.callsign || row.title;
                                if (hexMatch) {
                                  window.location.href = `${adsbPath('/')}?hex=${encodeURIComponent(hexMatch)}`;
                                }
                              }}
                              className="hover:bg-purple-950/20 cursor-pointer transition-colors"
                              title="Click to view flight details on map"
                            >
                              <td className={`px-6 py-4 font-mono text-[10px] ${isDark ? 'text-[#A6B0D0]' : 'text-slate-500'}`}>
                                {formatDateTime(row.timestamp, undefined, { seconds: true })}
                              </td>
                              <td className="px-6 py-4">
                                {isDispatch ? (
                                  <span className="px-2 py-0.5 rounded bg-blue-950/40 border border-blue-500/30 text-blue-400 text-[9px] font-bold uppercase">
                                    📩 DISPATCH
                                  </span>
                                ) : (
                                  <span className={`px-2 py-0.5 rounded border text-[9px] font-bold uppercase ${isDark ? 'bg-purple-950/40 border-purple-500/30 text-purple-400' : 'bg-purple-100 border-purple-300 text-purple-700'}`}>
                                    🚨 THREAT ANOMALY
                                  </span>
                                )}
                              </td>
                              <td className={`px-6 py-4 font-mono font-bold ${isDark ? 'text-white' : 'text-slate-900'}`}>
                                <div>{row.title}</div>
                                <div className={`text-[9px] ${isDark ? 'text-[#8492D3]' : 'text-slate-400'}`}>{row.recipient}</div>
                              </td>
                              <td className={`px-6 py-4 leading-relaxed max-w-md ${isDark ? 'text-[#EEEEF5]' : 'text-slate-900'}`}>
                                {row.details}
                              </td>
                              <td className="px-6 py-4 text-right font-bold">
                                {isDispatch ? (
                                  row.status === 'sent' ? (
                                    <span className={`px-2.5 py-1 rounded-full border text-[9px] uppercase ${isDark ? 'bg-emerald-950/40 border-emerald-500/40 text-emerald-400' : 'bg-emerald-100 border-emerald-300 text-emerald-700'}`}>✓ SUCCESS (SENT)</span>
                                  ) : (
                                    <span className={`px-2.5 py-1 rounded-full border text-[9px] uppercase ${isDark ? 'bg-red-950/40 border-red-500/40 text-red-400' : 'bg-red-100 border-red-300 text-red-700'}`}>✕ FAILED (ERROR)</span>
                                  )
                                ) : (
                                  <span className={`px-2.5 py-1 rounded-full border text-[9px] font-bold uppercase ${
                                    row.severity === 'critical'
                                      ? (isDark ? 'bg-red-950/40 border-red-500/40 text-red-400' : 'bg-red-100 border-red-300 text-red-700')
                                      : row.severity === 'high'
                                        ? (isDark ? 'bg-orange-950/40 border-orange-500/40 text-orange-400' : 'bg-orange-100 border-orange-300 text-orange-700')
                                        : row.severity === 'medium'
                                          ? (isDark ? 'bg-amber-950/40 border-amber-500/40 text-amber-400' : 'bg-amber-100 border-amber-300 text-amber-700')
                                          : (isDark ? 'bg-emerald-950/40 border-emerald-500/40 text-emerald-400' : 'bg-emerald-100 border-emerald-300 text-emerald-700')
                                  }`}>
                                    {row.severity}
                                  </span>
                                )}
                              </td>
                            </tr>
                          );
                        })}
                      </tbody>
                    </table>
                  </div>
                </div>
              )}
            </div>
          );
        })()}
      </div>
    </div>
  );
}
