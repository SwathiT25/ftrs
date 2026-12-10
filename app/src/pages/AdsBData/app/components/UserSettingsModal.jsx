import { useState, useEffect, useCallback, useRef } from 'react';
import { api } from '../lib/api';
import { motion, AnimatePresence } from 'framer-motion';
import { startVisiblePolling } from '../../../../lib/visiblePollingLoop';
import { useTheme } from '../context/ThemeContext';
import { formatDateTime } from '../../../../lib/dateFormat'

const SYSTEM_MENUS = [
  { key: 'dashboard', label: 'Dashboard / Live Radar Map' },
  { key: 'chat', label: 'AI Intelligence Engine' },
  { key: 'statistics', label: 'Statistics & Analytics' },
  { key: 'alerts', label: 'Alerts & Notifications' },
];

export default function UserSettingsModal(props) {
  return <AccountUserSettingsModal key={props.currentUser?.id || props.currentUser?.email || 'signed-out'} {...props} />;
}

function AccountUserSettingsModal({ currentUser, onClose }) {
  const { isDark } = useTheme();
  const [activeTab, setActiveTab] = useState('profile'); // 'profile', 'alert_rules', 'alert_history'

  // User Profile Self Edit State
  const [fullName, setFullName] = useState(currentUser.full_name || '');

  // User Change Request Form States
  const [requestType, setRequestType] = useState('email_change'); // 'email_change', 'phone_change', 'role_change', 'menu_access'
  const [reqEmail, setReqEmail] = useState('');
  const [reqPhone, setReqPhone] = useState('');
  const [reqRole, setReqRole] = useState('admin');
  const [reqMenus, setReqMenus] = useState(currentUser.allowed_menus || ['dashboard', 'chat', 'statistics', 'alerts']);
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
  
  const [alertHistory, setAlertHistory] = useState([]);
  
  const [loading, setLoading] = useState(true);
  const [profileSaving, setProfileSaving] = useState(false);
  const [saving, setSaving] = useState(false);
  const [actionLoading, setActionLoading] = useState(false);
  const [error, setError] = useState(null);
  const [successMsg, setSuccessMsg] = useState(null);
  const settingsRequestRef = useRef(0);
  const settingsAliveRef = useRef(true);
  const preferencesHydratedRef = useRef(false);
  const alertDraftEditedRef = useRef(false);

  const ALERT_TYPES = [
    { code: 1, name: "Aircraft Behaviour Alert", desc: "Triggers on sudden altitude/speed shifts or circling behavior." },
    { code: 2, name: "Aircraft Attack Alert", desc: "Triggers on parallel movements (interceptions) or combat status." },
    { code: 3, name: "Emergency Alert", desc: "Triggers when transponders report emergency squawk codes (7500, 7600, 7700)." },
    { code: 4, name: "Communication Alert", desc: "Triggers on signal loss or radar telemetry dropouts." },
    { code: 5, name: "Restricted Airspace Alert", desc: "Triggers when flights enter inner geofenced restricted boundaries." }
  ];

  const loadAllData = useCallback(async (silent = false) => {
    if (!settingsAliveRef.current) return;
    const requestId = ++settingsRequestRef.current;
    const current = () => settingsAliveRef.current && requestId === settingsRequestRef.current;
    if (!silent) setLoading(true);
    setError(null);
    try {
      // Alert preferences
      const prefs = await api.user.getAlertPreferences();
      if (!current()) return;
      const active = prefs.selected_alerts || [1, 2, 3, 4, 5];
      const pending = prefs.requested_alerts;
      if (!silent || (!preferencesHydratedRef.current && !alertDraftEditedRef.current)) {
        setSelectedAlerts(pending != null ? pending : active);
      }
      preferencesHydratedRef.current = true;
      setActiveAlerts(active);
      setRequestedAlerts(pending);
      setEmailApproved(prefs.email_alerts_approved || false);
      setSmsApproved(prefs.sms_alerts_approved || false);
      setEmailRequested(prefs.email_alerts_requested);
      setSmsRequested(prefs.sms_alerts_requested);

      // Change requests
      try {
        const reqs = await api.user.getChangeRequests();
        if (!current()) return;
        setMyRequests(reqs || []);
      } catch (e) { }

      // History
      const history = await api.user.getAlertHistory();
      if (!current()) return;
      setAlertHistory(history || []);
    } catch (err) {
      if (current()) setError(err.message || 'Failed to retrieve user configurations.');
    } finally {
      if (current()) setLoading(false);
    }
  }, []);

  useEffect(() => {
    settingsAliveRef.current = true;
    let initial = true;
    const stopPolling = startVisiblePolling(() => {
      const silent = !initial;
      initial = false;
      return loadAllData(silent);
    }, { intervalMs: 30000 });
    return () => {
      settingsAliveRef.current = false;
      settingsRequestRef.current += 1;
      stopPolling();
    };
  }, [loadAllData]);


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
      setTimeout(() => setSuccessMsg(null), 4000);
    } catch (err) {
      setError(err.message || 'Failed to update profile name.');
    } finally {
      setProfileSaving(false);
    }
  };

  // Submit Sensitive Change Request for Admin Approval
  const handleSubmitChangeRequest = async (e) => {
    e.preventDefault();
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
    alertDraftEditedRef.current = true;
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

  return (
    <div className="fixed inset-0 z-[4000] flex items-center justify-center p-4 bg-black/65 backdrop-blur-sm">
      <motion.div
        initial={{ scale: 0.95, opacity: 0 }}
        animate={{ scale: 1, opacity: 1 }}
        exit={{ scale: 0.95, opacity: 0 }}
        className={`w-full max-w-3xl rounded-3xl shadow-2xl overflow-hidden font-display relative flex flex-col max-h-[88vh] ${isDark ? 'bg-[#121214] border border-zinc-800 text-white' : 'bg-white border border-slate-200 text-slate-900'}`}
      >
        {/* Top glow line */}
        <div className="absolute top-0 left-0 right-0 h-[2px] bg-gradient-to-r from-transparent via-purple-500/50 to-transparent" />

        {/* Header */}
        <div className={`px-6 py-5 border-b flex items-center justify-between ${isDark ? 'border-zinc-850 bg-[#141416]/50' : 'border-slate-200 bg-slate-50'}`}>
          <div>
            <h2 className="text-sm font-bold tracking-wider uppercase">User Profile &amp; Clearance Requests</h2>
            <p className={`text-[10px] font-light font-body mt-0.5 ${isDark ? 'text-zinc-500' : 'text-slate-500'}`}>Manage personal details, request credential/role changes for admin approval, and set alert rules</p>
          </div>
          <button onClick={onClose} className={`transition-colors text-sm cursor-pointer ${isDark ? 'text-zinc-500 hover:text-white' : 'text-slate-400 hover:text-slate-900'}`}>✕</button>
        </div>

        {/* Sub-Navigation Tabs */}
        <div className={`flex border-b px-6 text-xs font-bold font-display ${isDark ? 'border-zinc-850 bg-[#101012]' : 'border-slate-200 bg-slate-50'}`}>
          <button
            onClick={() => setActiveTab('profile')}
            className={`py-3 px-4 border-b-2 transition-all cursor-pointer ${activeTab === 'profile' ? 'border-purple-500 text-purple-400' : `border-transparent ${isDark ? 'text-zinc-400 hover:text-white' : 'text-slate-500 hover:text-slate-900'}`}`}
          >
            👤 Profile &amp; Clearance Requests
          </button>
          <button
            onClick={() => setActiveTab('alert_rules')}
            className={`py-3 px-4 border-b-2 transition-all cursor-pointer ${activeTab === 'alert_rules' ? 'border-purple-500 text-purple-400' : `border-transparent ${isDark ? 'text-zinc-400 hover:text-white' : 'text-slate-500 hover:text-slate-900'}`}`}
          >
            📢 Alert Rules &amp; Channels
          </button>
          <button
            onClick={() => setActiveTab('alert_history')}
            className={`py-3 px-4 border-b-2 transition-all cursor-pointer ${activeTab === 'alert_history' ? 'border-purple-500 text-purple-400' : `border-transparent ${isDark ? 'text-zinc-400 hover:text-white' : 'text-slate-500 hover:text-slate-900'}`}`}
          >
            📜 Dispatch Log
          </button>
        </div>

        {/* Scrollable Content */}
        <div className="p-6 overflow-y-auto space-y-6 custom-scrollbar flex-1">
          {error && (
            <div className="p-4 rounded-xl bg-red-950/20 border border-red-500/30 text-red-400 text-xs font-semibold flex items-center gap-2">
              <span>🚨</span>
              <div className="flex-1">{error}</div>
            </div>
          )}

          {successMsg && (
            <div className="p-4 rounded-xl bg-emerald-950/20 border border-emerald-500/30 text-emerald-400 text-xs font-semibold flex items-center gap-2">
              <span>✅</span>
              <div className="flex-1">{successMsg}</div>
            </div>
          )}

          {/* TAB 1: Profile & Clearance Requests */}
          {activeTab === 'profile' && (
            <div className="space-y-6 font-body">
              {/* Profile Card & Self Name Edit */}
              <div className={`p-5 rounded-2xl space-y-4 ${isDark ? 'bg-[#161619] border border-zinc-850' : 'bg-slate-50 border border-slate-200'}`}>
                <h3 className={`text-xs font-bold uppercase tracking-wider font-display ${isDark ? 'text-zinc-400' : 'text-slate-500'}`}>Personal Profile Details</h3>

                <form onSubmit={handleSaveProfileName} className="grid grid-cols-1 sm:grid-cols-2 gap-4">
                  <div>
                    <label className={`block text-[10px] font-bold uppercase mb-1 ${isDark ? 'text-zinc-400' : 'text-slate-500'}`}>Full Name (Directly Editable)</label>
                    <div className="flex gap-2">
                      <input
                        type="text"
                        required
                        value={fullName}
                        onChange={e => setFullName(e.target.value)}
                        className={`flex-1 rounded-xl px-3 py-2 text-xs focus:outline-none focus:border-purple-500 border ${isDark ? 'bg-[#18181b] border-zinc-800 text-white' : 'bg-white border-slate-300 text-slate-900'}`}
                      />
                      <button
                        type="submit"
                        disabled={profileSaving}
                        className="px-3.5 py-2 bg-purple-600 hover:bg-purple-500 rounded-xl text-xs font-bold text-white cursor-pointer disabled:opacity-50"
                      >
                        {profileSaving ? '...' : 'Save'}
                      </button>
                    </div>
                  </div>

                  <div>
                    <label className={`block text-[10px] font-bold uppercase mb-1 ${isDark ? 'text-zinc-400' : 'text-slate-500'}`}>Current Email Address</label>
                    <div className={`px-3 py-2 rounded-xl text-xs font-mono border ${isDark ? 'bg-[#18181b] border-zinc-850 text-zinc-300' : 'bg-white border-slate-200 text-slate-700'}`}>
                      {currentUser.email}
                    </div>
                  </div>

                  <div>
                    <label className={`block text-[10px] font-bold uppercase mb-1 ${isDark ? 'text-zinc-400' : 'text-slate-500'}`}>Current Phone Number</label>
                    <div className={`px-3 py-2 rounded-xl text-xs font-mono border ${isDark ? 'bg-[#18181b] border-zinc-850 text-zinc-300' : 'bg-white border-slate-200 text-slate-700'}`}>
                      {currentUser.phone_number || 'N/A'}
                    </div>
                  </div>

                  <div>
                    <label className={`block text-[10px] font-bold uppercase mb-1 ${isDark ? 'text-zinc-400' : 'text-slate-500'}`}>Current Role Clearance</label>
                    <div className={`px-3 py-2 border border-purple-500/30 rounded-xl text-xs font-bold text-purple-400 uppercase tracking-widest ${isDark ? 'bg-[#18181b]' : 'bg-white'}`}>
                      {currentUser.role}
                    </div>
                  </div>
                </form>
              </div>

              {/* Request Sensitive Updates / Admin Clearance */}
              <div className={`p-5 rounded-2xl space-y-4 ${isDark ? 'bg-[#141416] border border-zinc-850' : 'bg-slate-50 border border-slate-200'}`}>
                <div>
                  <h3 className={`text-xs font-bold uppercase tracking-wider font-display ${isDark ? 'text-zinc-300' : 'text-slate-700'}`}>Request Sensitive Detail &amp; Access Changes</h3>
                  <p className={`text-[11px] ${isDark ? 'text-zinc-500' : 'text-slate-500'}`}>Sensitive changes (Email, Phone, Admin Role, Extra Menu Access) require administrator approval before taking effect.</p>
                </div>

                <form onSubmit={handleSubmitChangeRequest} className="space-y-4">
                  <div>
                    <label className={`block text-[10px] font-bold uppercase mb-1.5 ${isDark ? 'text-zinc-400' : 'text-slate-500'}`}>Select Change Request Type</label>
                    <select
                      value={requestType}
                      onChange={e => setRequestType(e.target.value)}
                      className={`w-full rounded-xl px-4 py-2.5 text-xs focus:outline-none focus:border-purple-500 font-bold border ${isDark ? 'bg-[#18181b] border-zinc-800 text-white' : 'bg-white border-slate-300 text-slate-900'}`}
                    >
                      <option value="email_change">Request Email Address Change</option>
                      <option value="phone_change">Request Phone Number Change</option>
                      <option value="role_change">Request Admin Role Promotion</option>
                      <option value="menu_access">Request Additional Menu Access Clearances</option>
                    </select>
                  </div>

                  {requestType === 'email_change' && (
                    <div>
                      <label className={`block text-[10px] font-bold uppercase mb-1 ${isDark ? 'text-zinc-400' : 'text-slate-500'}`}>Desired New Email Address</label>
                      <input
                        type="email"
                        required
                        placeholder="new.email@airspace.net"
                        value={reqEmail}
                        onChange={e => setReqEmail(e.target.value)}
                        className={`w-full rounded-xl px-4 py-2.5 text-xs focus:outline-none focus:border-purple-500 border ${isDark ? 'bg-[#18181b] border-zinc-800 text-white' : 'bg-white border-slate-300 text-slate-900'}`}
                      />
                    </div>
                  )}

                  {requestType === 'phone_change' && (
                    <div>
                      <label className={`block text-[10px] font-bold uppercase mb-1 ${isDark ? 'text-zinc-400' : 'text-slate-500'}`}>Desired New Phone Number</label>
                      <input
                        type="tel"
                        required
                        placeholder="+91 98765 43210"
                        value={reqPhone}
                        onChange={e => setReqPhone(e.target.value)}
                        className={`w-full rounded-xl px-4 py-2.5 text-xs focus:outline-none focus:border-purple-500 border ${isDark ? 'bg-[#18181b] border-zinc-800 text-white' : 'bg-white border-slate-300 text-slate-900'}`}
                      />
                    </div>
                  )}

                  {requestType === 'role_change' && (
                    <div className="p-3 bg-purple-950/20 border border-purple-500/30 rounded-xl text-xs text-purple-300">
                      👑 Requesting promotion to <strong className="uppercase">ADMIN</strong> role. Admins gain access to the Admin Control Panel and user provisioning capabilities.
                    </div>
                  )}

                  {requestType === 'menu_access' && (
                    <div>
                      <label className={`block text-[10px] font-bold uppercase mb-2 ${isDark ? 'text-zinc-400' : 'text-slate-500'}`}>Request Menu Access Permissions</label>
                      <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                        {SYSTEM_MENUS.map(m => (
                          <label key={m.key} className={`flex items-center gap-2.5 p-2.5 rounded-xl border cursor-pointer ${isDark ? 'border-zinc-800 bg-[#18181b]' : 'border-slate-300 bg-white'}`}>
                            <input
                              type="checkbox"
                              checked={reqMenus.includes(m.key)}
                              onChange={() => toggleReqMenu(m.key)}
                              className={`rounded text-purple-600 focus:ring-0 cursor-pointer ${isDark ? 'border-zinc-700' : 'border-slate-300'}`}
                            />
                            <span className="text-xs font-semibold">{m.label}</span>
                          </label>
                        ))}
                      </div>
                    </div>
                  )}

                  <div className="flex justify-end pt-1">
                    <button
                      type="submit"
                      disabled={reqSubmitting}
                      className="px-5 py-2.5 bg-purple-600 hover:bg-purple-500 rounded-xl text-xs font-bold text-white cursor-pointer shadow-md shadow-purple-500/10 disabled:opacity-50"
                    >
                      {reqSubmitting ? 'Submitting Request...' : 'Submit Request for Admin Approval'}
                    </button>
                  </div>
                </form>
              </div>

              {/* My Pending & Past Requests Queue */}
              <div className="space-y-3 font-body">
                <h3 className={`text-xs font-bold uppercase tracking-wider border-b pb-1.5 font-display ${isDark ? 'text-zinc-400 border-zinc-850' : 'text-slate-500 border-slate-200'}`}>My Change Requests History</h3>

                {myRequests.length === 0 ? (
                  <div className={`py-6 text-center text-xs ${isDark ? 'text-zinc-600' : 'text-slate-400'}`}>No change requests submitted yet.</div>
                ) : (
                  <div className={`rounded-xl overflow-hidden shadow-inner border ${isDark ? 'border-zinc-850' : 'border-slate-200'}`}>
                    <table className="w-full text-left text-xs border-collapse">
                      <thead>
                        <tr className={`border-b text-[9px] font-bold uppercase tracking-widest ${isDark ? 'bg-[#141416] border-zinc-850 text-zinc-500' : 'bg-slate-50 border-slate-200 text-slate-500'}`}>
                          <th className="px-4 py-2">Submitted Date</th>
                          <th className="px-4 py-2">Request Type</th>
                          <th className="px-4 py-2">Details</th>
                          <th className="px-4 py-2 text-right">Status</th>
                        </tr>
                      </thead>
                      <tbody className={`divide-y ${isDark ? 'divide-zinc-850 text-zinc-300' : 'divide-slate-200 text-slate-700'}`}>
                        {myRequests.map(r => (
                          <tr key={r.id} className={isDark ? 'hover:bg-zinc-800/10' : 'hover:bg-slate-50'}>
                            <td className={`px-4 py-2.5 font-mono ${isDark ? 'text-zinc-400' : 'text-slate-500'}`}>{formatDateTime(r.created_at, undefined, { seconds: true })}</td>
                            <td className="px-4 py-2.5 uppercase font-bold text-[9px] text-purple-400">{r.request_type}</td>
                            <td className={`px-4 py-2.5 font-mono ${isDark ? 'text-zinc-300' : 'text-slate-700'}`}>
                              {r.request_type === 'email_change' && <span>New email: {r.requested_data.email}</span>}
                              {r.request_type === 'phone_change' && <span>New phone: {r.requested_data.phone_number}</span>}
                              {r.request_type === 'role_change' && <span>Role: {r.requested_data.role}</span>}
                              {r.request_type === 'menu_access' && <span>Menus: {(r.requested_data.allowed_menus || []).join(', ')}</span>}
                            </td>
                            <td className="px-4 py-2.5 text-right font-bold">
                              {r.status === 'approved' && <span className="text-emerald-400">✓ APPROVED</span>}
                              {r.status === 'rejected' && <span className="text-red-400">✕ REJECTED</span>}
                              {r.status === 'pending' && <span className="text-amber-400 animate-pulse">⏳ PENDING</span>}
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

          {/* TAB 2: Alert Rules & Channels */}
          {activeTab === 'alert_rules' && (
            <div className="space-y-6 font-body">
              {requestedAlerts !== null && (
                <div className="p-4 rounded-xl bg-amber-950/20 border border-amber-500/30 text-amber-300 text-xs font-semibold space-y-1">
                  <div className="flex items-center gap-2">
                    <span>⏳</span>
                    <div>Preferences Change Pending Admin Review</div>
                  </div>
                  <div className={`text-[10px] font-light pl-6 ${isDark ? 'text-zinc-400' : 'text-amber-700/80'}`}>
                    Active rules in enforcement: {activeAlerts.map(c => `Code ${c}`).join(', ')}. Your new selection is queued for approval.
                  </div>
                </div>
              )}

              {/* Channels Requests Grid */}
              <div className="space-y-4">
                <h3 className={`text-xs font-bold uppercase tracking-wider border-b pb-1.5 font-display ${isDark ? 'text-zinc-400 border-zinc-850' : 'text-slate-500 border-slate-200'}`}>Alert Delivery Channels</h3>

                <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
                  {/* Email Channel Card */}
                  <div className={`p-4 rounded-xl space-y-3 border ${isDark ? 'bg-[#141416] border-zinc-850' : 'bg-slate-50 border-slate-200'}`}>
                    <div className="flex items-center justify-between text-xs">
                      <span className={`font-medium ${isDark ? 'text-zinc-400' : 'text-slate-600'}`}>Email Alerts Status:</span>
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
                          <span className={`px-2 py-0.5 rounded-full text-[9px] font-bold uppercase border ${isDark ? 'bg-zinc-900 border-zinc-800 text-zinc-500' : 'bg-slate-100 border-slate-300 text-slate-500'}`}>Disabled</span>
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
                  <div className={`p-4 rounded-xl space-y-3 border ${isDark ? 'bg-[#141416] border-zinc-850' : 'bg-slate-50 border-slate-200'}`}>
                    <div className="flex items-center justify-between text-xs">
                      <span className={`font-medium ${isDark ? 'text-zinc-400' : 'text-slate-600'}`}>SMS Alerts Status:</span>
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
                          <span className={`px-2 py-0.5 rounded-full text-[9px] font-bold uppercase border ${isDark ? 'bg-zinc-900 border-zinc-800 text-zinc-500' : 'bg-slate-100 border-slate-300 text-slate-500'}`}>Disabled</span>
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

              {/* Preferences Checklist Form */}
              <div className="space-y-4">
                <h3 className={`text-xs font-bold uppercase tracking-wider border-b pb-1.5 font-display ${isDark ? 'text-zinc-400 border-zinc-850' : 'text-slate-500 border-slate-200'}`}>Alert Filter Selection</h3>

                {loading ? (
                  <div className={`py-6 text-center text-xs ${isDark ? 'text-zinc-500' : 'text-slate-500'}`}>Loading configurations...</div>
                ) : (
                  <form onSubmit={handleSubmitAlertPrefs} className="space-y-3 font-body">
                    {ALERT_TYPES.map(item => (
                      <div key={item.code} className={`flex items-start gap-3 p-3 rounded-xl transition-all border ${isDark ? 'hover:bg-zinc-850/20 border-zinc-850/50' : 'hover:bg-slate-50 border-slate-200'}`}>
                        <input
                          type="checkbox"
                          id={`alert-${item.code}`}
                          checked={selectedAlerts.includes(item.code)}
                          onChange={() => handleCheckboxChange(item.code)}
                          className={`rounded focus:ring-purple-500 text-purple-600 h-4.5 w-4.5 mt-0.5 cursor-pointer ${isDark ? 'border-zinc-800 bg-[#18181b]' : 'border-slate-300 bg-white'}`}
                        />
                        <label htmlFor={`alert-${item.code}`} className="flex-1 select-none cursor-pointer">
                          <div className={`text-xs font-bold flex items-center gap-1.5 ${isDark ? 'text-white' : 'text-slate-900'}`}>
                            <span className={`px-1.5 py-0.5 rounded font-mono text-[10px] ${isDark ? 'bg-zinc-800 text-zinc-400' : 'bg-slate-100 text-slate-500'}`}>Code {item.code}</span>
                            {item.name}
                          </div>
                          <div className={`text-[10px] mt-1 leading-relaxed ${isDark ? 'text-zinc-500' : 'text-slate-500'}`}>{item.desc}</div>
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

          {/* TAB 3: Alert History Logs */}
          {activeTab === 'alert_history' && (
            <div className="space-y-3 font-body">
              <h3 className={`text-xs font-bold uppercase tracking-wider border-b pb-1.5 font-display ${isDark ? 'text-zinc-400 border-zinc-850' : 'text-slate-500 border-slate-200'}`}>Dispatched Alerts Pushed To You</h3>

              {loading ? (
                <div className={`py-6 text-center text-xs ${isDark ? 'text-zinc-500' : 'text-slate-500'}`}>Querying alerts history...</div>
              ) : alertHistory.length === 0 ? (
                <div className={`py-6 text-center text-xs ${isDark ? 'text-zinc-650' : 'text-slate-400'}`}>No alerts logged under your profile address.</div>
              ) : (
                <div className={`rounded-xl overflow-hidden shadow-inner border ${isDark ? 'border-zinc-850' : 'border-slate-200'}`}>
                  <table className="w-full text-left text-xs border-collapse">
                    <thead>
                      <tr className={`border-b text-[9px] font-bold uppercase tracking-widest ${isDark ? 'bg-[#141416] border-zinc-850 text-zinc-500' : 'bg-slate-50 border-slate-200 text-slate-500'}`}>
                        <th className="px-4 py-2">Date/Time</th>
                        <th className="px-4 py-2 text-center">Code</th>
                        <th className="px-4 py-2">Channel</th>
                        <th className="px-4 py-2">Recipient Address</th>
                        <th className="px-4 py-2 text-right">Status</th>
                      </tr>
                    </thead>
                    <tbody className={`divide-y ${isDark ? 'divide-zinc-850 text-zinc-300 bg-[#0d0d0e]/25' : 'divide-slate-200 text-slate-700 bg-white'}`}>
                      {alertHistory.map(row => (
                        <tr key={row.id} className={isDark ? 'hover:bg-zinc-800/10' : 'hover:bg-slate-50'}>
                          <td className={`px-4 py-2.5 font-mono ${isDark ? 'text-zinc-400' : 'text-slate-500'}`}>
                            {formatDateTime(row.sent_at, undefined, { seconds: true })}
                          </td>
                          <td className="px-4 py-2.5 text-center">
                            <span className={`px-1.5 py-0.5 rounded font-mono text-[9px] border ${isDark ? 'bg-zinc-900 border-zinc-800 text-zinc-400' : 'bg-slate-100 border-slate-300 text-slate-500'}`}>
                              {row.alert_code}
                            </span>
                          </td>
                          <td className="px-4 py-2.5 uppercase font-semibold text-[9px] tracking-wider text-purple-400">
                            {row.channel}
                          </td>
                          <td className={`px-4 py-2.5 font-mono ${isDark ? 'text-zinc-400' : 'text-slate-500'}`}>
                            {row.recipient_address}
                          </td>
                          <td className="px-4 py-2.5 text-right font-bold">
                            {row.status === 'sent' ? (
                              <span className="text-emerald-400">SUCCESS</span>
                            ) : (
                              <span className="text-red-400">FAILED</span>
                            )}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          )}
        </div>

        {/* Footer */}
        <div className={`px-6 py-4 border-t flex justify-end ${isDark ? 'bg-[#141416]/50 border-zinc-850' : 'bg-slate-50 border-slate-200'}`}>
          <button
            onClick={onClose}
            className={`px-4 py-2 rounded-xl text-xs font-semibold tracking-wide cursor-pointer border ${isDark ? 'bg-zinc-900 border-zinc-800 hover:bg-zinc-800 text-white' : 'bg-white border-slate-300 hover:bg-slate-100 text-slate-900'}`}
          >
            Close
          </button>
        </div>
      </motion.div>
    </div>
  );
}
