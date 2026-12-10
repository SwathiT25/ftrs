import { useState, useEffect, useCallback, useRef } from 'react';
import { useSearchParams } from 'react-router-dom';
import { api } from '../lib/api';
import { MIN_DB_DATE, getTodayDateStr } from '../lib/flightUtils';
import { motion, AnimatePresence } from 'framer-motion';
import CustomDateRangePicker from '../components/CustomDateRangePicker';
import { startVisiblePolling } from '../../../../lib/visiblePollingLoop';
import DateInput from '../../../../components/DateInput'
import { formatDate, formatDateTime, formatTime } from '../../../../lib/dateFormat'

// Available System Menus for RBAC
const SYSTEM_MENUS = [
  { key: 'dashboard', label: 'Dashboard / Live Radar Map', desc: 'Live ADS-B tracking map and tactical flight view' },
  { key: 'chat', label: 'AI Intelligence Engine', desc: 'LLM analyst chat interface for natural query analysis' },
  { key: 'statistics', label: 'Statistics & Analytics', desc: 'Fleet analytics, route movements, and country charts' },
  { key: 'admin', label: 'Admin Control Panel', desc: 'User directory, user requests, and system alerts' },
  { key: 'alerts', label: 'Alerts & Notifications', desc: 'Header notification bell and real-time popups' },
];

const ROLES = [
  { key: 'admin', label: 'Admin', color: 'bg-purple-950/30 border-purple-500/30 text-purple-400' },
  { key: 'user', label: 'User', color: 'bg-[#0A112B] border-[#16223A] text-[#A6B0D0]' },
];

export default function AdminPanel({ onClose }) {
  const [searchParams] = useSearchParams();
  const [activeTab, setActiveTab] = useState(() => searchParams.get('tab') || 'users'); // 'users', 'user_requests', 'deactivated', 'rbac', 'resets', 'alert_prefs', 'contacts', 'logs'

  useEffect(() => {
    const tabParam = searchParams.get('tab');
    if (tabParam) {
      setActiveTab(tabParam);
    }
  }, [searchParams]);

  const [userSubFilter, setUserSubFilter] = useState('active'); // 'active', 'pending', 'all'

  // Server Data
  const [users, setUsers] = useState([]);
  const [activeUsers, setActiveUsers] = useState([]);
  const [deactivatedUsers, setDeactivatedUsers] = useState([]);
  const [pendingUsers, setPendingUsers] = useState([]);

  const [userRequests, setUserRequests] = useState([]);
  const [resetRequests, setResetRequests] = useState([]);
  const [alertUsers, setAlertUsers] = useState([]);
  const [recipients, setRecipients] = useState([]);
  const [globalLogs, setGlobalLogs] = useState([]);
  const [rolePermissions, setRolePermissions] = useState({});

  // Metrics
  const [totalRegistered, setTotalRegistered] = useState(0);
  const [pendingApprovalCount, setPendingApprovalCount] = useState(0);
  const [deactivatedCount, setDeactivatedCount] = useState(0);

  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);
  const [successMsg, setSuccessMsg] = useState(null);

  // Form states for adding user
  const [showAddForm, setShowAddForm] = useState(false);
  const [addEmail, setAddEmail] = useState('');
  const [addPassword, setAddPassword] = useState('');
  const [addFullName, setAddFullName] = useState('');
  const [addPhoneNumber, setAddPhoneNumber] = useState('');
  const [addRole, setAddRole] = useState('user');
  const [addIsApproved, setAddIsApproved] = useState(true);
  const [addLoading, setAddLoading] = useState(false);

  // Form states for Edit User Modal
  const [editingUser, setEditingUser] = useState(null);
  const [editFullName, setEditFullName] = useState('');
  const [editEmail, setEditEmail] = useState('');
  const [editPhoneNumber, setEditPhoneNumber] = useState('');
  const [editRole, setEditRole] = useState('user');
  const [editIsApproved, setEditIsApproved] = useState(true);
  const [editIsActive, setEditIsActive] = useState(true);
  const [editAllowedMenus, setEditAllowedMenus] = useState([]);
  const [editLoading, setEditLoading] = useState(false);

  // Form states for external recipient
  const [recName, setRecName] = useState('');
  const [recEmail, setRecEmail] = useState('');
  const [recPhone, setRecPhone] = useState('');
  const [recSaving, setRecSaving] = useState(false);

  const ALERT_NAMES = {
    1: "Code 1 - Kinematics",
    2: "Code 2 - Intercept",
    3: "Code 3 - Emergency",
    4: "Code 4 - Comms Lost",
    5: "Code 5 - Geofence"
  };

  const [lastUpdated, setLastUpdated] = useState(null);
  const adminRequestRef = useRef(0);
  const adminAliveRef = useRef(true);
  const logRequestRef = useRef(0);
  const logLoaderRef = useRef(null);
  const permissionsHydratedRef = useRef(false);
  const permissionsDraftEditedRef = useRef(false);

  const loadAllData = useCallback(async (silent = false) => {
    if (!adminAliveRef.current) return;
    const requestId = ++adminRequestRef.current;
    const current = () => adminAliveRef.current && requestId === adminRequestRef.current;
    if (!silent) setLoading(true);
    setError(null);

    try {
      const uData = await api.admin.getUsers();
      if (!current()) return;
      setUsers(uData.users || []);
      setActiveUsers(uData.active_users || []);
      setDeactivatedUsers(uData.deactivated_users || []);
      setPendingUsers(uData.pending_users || []);
      setTotalRegistered(uData.total_registered || 0);
      setPendingApprovalCount(uData.pending_approval || 0);
      setDeactivatedCount(uData.deactivated_count || 0);

      try {
        const uReqs = await api.admin.getChangeRequests();
        if (!current()) return;
        setUserRequests(uReqs || []);
      } catch (e) {
        if (!current()) return;
        setUserRequests([]);
      }

      const resets = await api.admin.getResetRequests();
      if (!current()) return;
      setResetRequests(resets || []);

      const aUsers = await api.admin.getAlertUsers();
      if (!current()) return;
      setAlertUsers(aUsers || []);

      try {
        const rPerms = await api.admin.getRolePermissions();
        if (!current()) return;
        if (!silent || (!permissionsHydratedRef.current && !permissionsDraftEditedRef.current)) {
          setRolePermissions(rPerms.permissions || {});
        }
        permissionsHydratedRef.current = true;
      } catch (e) { }

      try {
        const recs = await api.alertRecipients.getAll();
        if (!current()) return;
        setRecipients(recs || []);
      } catch (e) { }

      if (!current()) return;
      await logLoaderRef.current?.();
      if (!current()) return;
      setLastUpdated(new Date());
    } catch (err) {
      if (current()) setError(err.message || 'Failed to retrieve admin dashboard records.');
    } finally {
      if (current()) setLoading(false);
    }
  }, []);

  useEffect(() => {
    adminAliveRef.current = true;
    let initial = true;
    const stopPolling = startVisiblePolling(() => {
      const silent = !initial;
      initial = false;
      return loadAllData(silent);
    }, { intervalMs: 15000 });
    return () => {
      adminAliveRef.current = false;
      adminRequestRef.current += 1;
      logRequestRef.current += 1;
      stopPolling();
    };
  }, [loadAllData]);

  // Auto-dismiss success messages after 4s
  useEffect(() => {
    if (successMsg) {
      const t = setTimeout(() => setSuccessMsg(null), 4000);
      return () => clearTimeout(t);
    }
  }, [successMsg]);



  const [unifiedLogs, setUnifiedLogs] = useState([]);
  const [logCategory, setLogCategory] = useState('all'); // 'all', 'dispatches', 'notifications'
  const [logStatusFilter, setLogStatusFilter] = useState('all'); // 'all', 'sent', 'failed'
  const [logSeverityFilter, setLogSeverityFilter] = useState('all'); // 'all', 'critical', 'high', 'medium', 'low'
  const [logStartDate, setLogStartDate] = useState('');
  const [logEndDate, setLogEndDate] = useState('');
  const [logSearchQuery, setLogSearchQuery] = useState('');
  const [logLoading, setLogLoading] = useState(false);

  const fetchUnifiedLogs = async (overrideStart = logStartDate, overrideEnd = logEndDate, overrideStatus = logStatusFilter, overrideSev = logSeverityFilter) => {
    if (!adminAliveRef.current) return;
    const requestId = ++logRequestRef.current;
    const current = () => adminAliveRef.current && requestId === logRequestRef.current;
    setLogLoading(true);
    try {
      const [dispatches, notifs] = await Promise.all([
        api.admin.getAllAlertHistory({
          status: overrideStatus,
          startDate: overrideStart,
          endDate: overrideEnd,
        }),
        api.notifications.getHistory({
          severity: overrideSev,
          startDate: overrideStart,
          endDate: overrideEnd,
        }),
      ]);
      if (!current()) return;

      const formattedDispatches = (dispatches || []).map(d => ({
        id: `dispatch_${d.id}`,
        timestamp: d.sent_at,
        category: 'dispatch',
        title: `Code ${d.alert_code} Alert (${d.channel.toUpperCase()})`,
        recipient: `${d.full_name} (${d.recipient_address})`,
        details: d.subject || d.message,
        status: d.status,
        severity: null,
        raw: d,
      }));

      const formattedNotifs = (notifs || []).map(n => ({
        id: `notif_${n.id}`,
        timestamp: n.detected_at,
        category: 'notification',
        title: `${n.anomaly_type} (${n.callsign || n.hex})`,
        recipient: `HEX: ${n.hex}`,
        details: n.description,
        status: 'detected',
        severity: n.severity_level,
        raw: n,
      }));

      const combined = [...formattedDispatches, ...formattedNotifs].sort(
        (a, b) => new Date(b.timestamp) - new Date(a.timestamp)
      );

      setUnifiedLogs(combined);
    } catch (e) {
      if (current()) setUnifiedLogs([]);
    } finally {
      if (current()) setLogLoading(false);
    }
  };
  logLoaderRef.current = fetchUnifiedLogs;

  // Quick Role Change / Promotion handler
  const handleRoleChange = async (userId, newRole) => {
    setError(null);
    setSuccessMsg(null);
    try {
      const res = await api.admin.changeRole(userId, newRole);
      setSuccessMsg(res.message || `User role updated to ${newRole}`);
      await loadAllData();
    } catch (err) {
      setError(err.message || 'Failed to update role.');
    }
  };

  // Quick Deactivate / Dismiss handler
  const handleDeactivateUser = async (userId) => {
    if (!window.confirm('Deactivate/dismiss this user? They will no longer have access to the dashboard.')) return;
    setError(null);
    setSuccessMsg(null);
    try {
      await api.admin.deactivateUser(userId);
      setSuccessMsg('User account deactivated/dismissed.');
      await loadAllData();
    } catch (err) {
      setError(err.message || 'Failed to deactivate user.');
    }
  };

  // Reactivate User handler
  const handleReactivateUser = async (userId) => {
    setError(null);
    setSuccessMsg(null);
    try {
      await api.admin.reactivateUser(userId);
      setSuccessMsg('User account reactivated successfully!');
      await loadAllData();
    } catch (err) {
      setError(err.message || 'Failed to reactivate user.');
    }
  };

  // User Request Approval Handlers
  const handleApproveUserRequest = async (requestId) => {
    setError(null);
    setSuccessMsg(null);
    try {
      await api.admin.approveChangeRequest(requestId);
      setSuccessMsg('User change request approved and applied.');
      await loadAllData();
    } catch (err) {
      setError(err.message || 'Failed to approve request.');
    }
  };

  const handleRejectUserRequest = async (requestId) => {
    setError(null);
    setSuccessMsg(null);
    try {
      await api.admin.rejectChangeRequest(requestId);
      setSuccessMsg('User change request rejected.');
      await loadAllData();
    } catch (err) {
      setError(err.message || 'Failed to reject request.');
    }
  };

  // Open Edit User Modal
  const openEditModal = (user) => {
    setEditingUser(user);
    setEditFullName(user.full_name || '');
    setEditEmail(user.email || '');
    setEditPhoneNumber(user.phone_number || '');
    setEditRole(user.role || 'user');
    setEditIsApproved(user.is_approved);
    setEditIsActive(user.is_active);
    setEditAllowedMenus(user.allowed_menus || ['dashboard', 'chat', 'statistics', 'alerts']);
  };

  // Save Edit User Form
  const handleSaveEditUser = async (e) => {
    e.preventDefault();
    if (!editingUser) return;
    setEditLoading(true);
    setError(null);
    setSuccessMsg(null);

    try {
      await api.admin.updateUser(editingUser.id, {
        full_name: editFullName,
        email: editEmail,
        phone_number: editPhoneNumber,
        role: editRole,
        is_approved: editIsApproved,
        is_active: editIsActive,
        allowed_menus: editRole === 'admin' ? editAllowedMenus : editAllowedMenus.filter(m => m !== 'admin'),
      });
      setSuccessMsg(`Information for ${editFullName || editEmail} updated successfully.`);
      setEditingUser(null);
      await loadAllData();
    } catch (err) {
      setError(err.message || 'Failed to update user information.');
    } finally {
      setEditLoading(false);
    }
  };

  // Toggle menu checkbox in edit modal
  const toggleEditMenu = (menuKey) => {
    if (menuKey === 'admin' && editRole !== 'admin') return; // Cannot check admin menu for non-admin
    setEditAllowedMenus(prev =>
      prev.includes(menuKey) ? prev.filter(m => m !== menuKey) : [...prev, menuKey]
    );
  };

  // Save Role Permissions default
  const handleSaveRolePermissions = async (roleKey, menusList) => {
    setError(null);
    setSuccessMsg(null);
    try {
      await api.admin.saveRolePermissions(roleKey, menusList);
      setSuccessMsg(`Default menu permissions updated for role '${roleKey}'.`);
      await loadAllData();
    } catch (err) {
      setError(err.message || 'Failed to save role permissions.');
    }
  };

  // Toggle menu for role permission matrix
  const toggleRoleMenu = (roleKey, menuKey) => {
    if (roleKey !== 'admin' && menuKey === 'admin') return; // Admin panel only for admin role
    permissionsDraftEditedRef.current = true;
    setRolePermissions(prev => {
      const current = prev[roleKey] || ['dashboard', 'chat', 'statistics', 'alerts'];
      const updated = current.includes(menuKey)
        ? current.filter(m => m !== menuKey)
        : [...current, menuKey];
      return { ...prev, [roleKey]: updated };
    });
  };

  const handleApproveUser = async (userId) => {
    setError(null);
    setSuccessMsg(null);
    try {
      await api.admin.approveUser(userId);
      setSuccessMsg('User account approved.');
      await loadAllData();
    } catch (err) {
      setError(err.message || 'Failed to approve user.');
    }
  };

  const handleDeleteUser = async (userId) => {
    if (!window.confirm('Permanently remove this user from the database?')) return;
    setError(null);
    setSuccessMsg(null);
    try {
      await api.admin.deleteUser(userId);
      setSuccessMsg('User deleted permanently.');
      await loadAllData();
    } catch (err) {
      setError(err.message || 'Failed to delete user.');
    }
  };

  const handleApproveReset = async (requestId) => {
    setError(null);
    setSuccessMsg(null);
    try {
      await api.admin.approveResetRequest(requestId);
      setSuccessMsg('Reset password request approved.');
      await loadAllData();
    } catch (err) {
      setError(err.message || 'Failed to approve reset.');
    }
  };

  const handleRejectReset = async (requestId) => {
    setError(null);
    setSuccessMsg(null);
    try {
      await api.admin.rejectResetRequest(requestId);
      setSuccessMsg('Reset password request rejected.');
      await loadAllData();
    } catch (err) {
      setError(err.message || 'Failed to reject reset.');
    }
  };

  const handleAddExternalRecipient = async (e) => {
    e.preventDefault();
    if (!recName.trim()) return;
    setRecSaving(true);
    setError(null);
    try {
      await api.alertRecipients.add({ name: recName.trim(), email: recEmail.trim() || null, phone: recPhone.trim() || null });
      setRecName(''); setRecEmail(''); setRecPhone('');
      setSuccessMsg('External contact added successfully.');
      await loadAllData();
    } catch (err) {
      setError(err.message);
    } finally {
      setRecSaving(false);
    }
  };

  const handleDeleteContact = async (id) => {
    if (!window.confirm('Delete this external recipient?')) return;
    setError(null);
    setSuccessMsg(null);
    try {
      await api.alertRecipients.delete(id);
      setSuccessMsg('External contact deleted.');
      await loadAllData();
    } catch (err) {
      setError(err.message);
    }
  };

  const handleAddUserSubmit = async (e) => {
    e.preventDefault();
    setError(null);
    setSuccessMsg(null);
    setAddLoading(true);
    try {
      if (!addEmail || !addPassword || !addFullName || !addPhoneNumber) {
        throw new Error('All fields are required.');
      }
      await api.admin.addUser(addEmail, addPassword, addFullName, addPhoneNumber, addRole, addIsApproved);
      setSuccessMsg(`Account ${addEmail} created successfully.`);
      setAddEmail(''); setAddPassword(''); setAddFullName(''); setAddPhoneNumber(''); setAddRole('user'); setAddIsApproved(true);
      setShowAddForm(false);
      await loadAllData();
    } catch (err) {
      setError(err.message || 'Failed to add user.');
    } finally {
      setAddLoading(false);
    }
  };

  const displayedUsers = userSubFilter === 'active'
    ? activeUsers
    : userSubFilter === 'pending'
      ? pendingUsers
      : users;

  return (
    <div className="min-h-screen w-full bg-[#060814] text-white flex flex-col font-display overflow-hidden">
      {/* Header Bar */}
      <header className="border-b border-[#16223A] bg-[#0A112B]/60 backdrop-blur-md px-6 py-4 flex items-center justify-between z-10 flex-shrink-0">
        <div className="flex items-center gap-3">
          <div className="p-2 bg-purple-950/40 border border-purple-500/20 rounded-xl">
            <svg className="w-5 h-5 text-purple-400" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
              <path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z" />
            </svg>
          </div>
          <div>
            <h1 className="text-lg font-bold tracking-tight text-white">Sentinel Administrative Room</h1>
            <p className="text-xs text-[#A6B0D0] font-light font-body">User directory, sensitive detail edit approvals, RBAC menu access, and security controls</p>
          </div>
        </div>

        {/* Live status bar + controls */}
        <div className="flex items-center gap-3">
          <div className="hidden md:flex items-center gap-4 px-4 py-2 bg-[#060814] border border-[#16223A] rounded-xl text-[10px] font-mono">
            <span className="flex items-center gap-1.5 text-emerald-400">
              <span className="w-1.5 h-1.5 rounded-full bg-emerald-400 animate-pulse" />
              <span className="font-bold">{activeUsers.length}</span> Active
            </span>
            <span className="text-[#1a2a45]">|</span>
            <span className="text-amber-400"><span className="font-bold">{pendingApprovalCount}</span> Pending</span>
            <span className="text-[#1a2a45]">|</span>
            <span className="text-red-400"><span className="font-bold">{deactivatedCount}</span> Deactivated</span>
          </div>
          {lastUpdated && (
            <span className="text-[10px] text-[#8492D3] font-mono hidden lg:block">
              Synced {formatTime(lastUpdated, undefined, { seconds: true })}
            </span>
          )}
          <button
            onClick={() => loadAllData()}
            disabled={loading}
            className="px-3 py-2 bg-[#0A112B] border border-[#16223A] hover:bg-purple-900/20 hover:border-purple-500/40 transition-all rounded-xl text-xs font-semibold cursor-pointer flex items-center gap-1.5 disabled:opacity-50"
          >
            <svg className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5"><path d="M23 4v6h-6"/><path d="M20.49 15a9 9 0 1 1-2.12-9.36L23 10"/></svg>
            {loading ? 'Refreshing...' : 'Refresh'}
          </button>
          <button
            onClick={onClose}
            className="px-4 py-2 bg-[#0A112B] border border-[#16223A] hover:bg-[#0F1A2E] transition-all rounded-xl text-xs font-semibold tracking-wide cursor-pointer"
          >
            ← Return to Airspace Map
          </button>
        </div>
      </header>

      {/* Main Room Body */}
      <div className="flex-1 flex overflow-hidden">
        {/* Left Side Control Panel */}
        <aside className="w-64 border-r border-[#16223A] bg-[#060814] p-4 flex flex-col justify-between flex-shrink-0">
          <div className="space-y-1">
            <div className="text-[10px] font-bold text-[#8492D3] uppercase tracking-widest px-3 mb-3">User &amp; Role Controls</div>

            <button
              onClick={() => setActiveTab('users')}
              className={`w-full text-left px-3 py-2.5 rounded-xl text-xs font-bold transition-all flex items-center justify-between ${
                activeTab === 'users' ? 'bg-purple-600 text-white shadow-md shadow-purple-500/10' : 'text-[#A6B0D0] hover:text-white hover:bg-[#0A112B]'
              }`}
            >
              <span className="flex items-center gap-2.5">
                <span>👤</span> User Management
              </span>
            </button>

            <button
              onClick={() => setActiveTab('user_requests')}
              className={`w-full text-left px-3 py-2.5 rounded-xl text-xs font-bold transition-all flex items-center justify-between ${
                activeTab === 'user_requests' ? 'bg-purple-600 text-white shadow-md shadow-purple-500/10' : 'text-[#A6B0D0] hover:text-white hover:bg-[#0A112B]'
              }`}
            >
              <span className="flex items-center gap-2.5">
                <span>📩</span> User Change Requests
              </span>
              {userRequests.length > 0 && (
                <span className="px-1.5 py-0.5 rounded-md bg-amber-500 text-black text-[9px] font-black">{userRequests.length}</span>
              )}
            </button>

            <button
              onClick={() => setActiveTab('deactivated')}
              className={`w-full text-left px-3 py-2.5 rounded-xl text-xs font-bold transition-all flex items-center justify-between ${
                activeTab === 'deactivated' ? 'bg-red-600 text-white shadow-md shadow-red-500/10' : 'text-[#A6B0D0] hover:text-white hover:bg-[#0A112B]'
              }`}
            >
              <span className="flex items-center gap-2.5">
                <span>🚫</span> Deactivated Users
              </span>
              {deactivatedCount > 0 && (
                <span className="px-1.5 py-0.5 rounded-md bg-red-950/60 border border-red-500/40 text-red-400 text-[9px] font-black">{deactivatedCount}</span>
              )}
            </button>

            <button
              onClick={() => setActiveTab('rbac')}
              className={`w-full text-left px-3 py-2.5 rounded-xl text-xs font-bold transition-all flex items-center gap-2.5 ${
                activeTab === 'rbac' ? 'bg-purple-600 text-white shadow-md shadow-purple-500/10' : 'text-[#A6B0D0] hover:text-white hover:bg-[#0A112B]'
              }`}
            >
              <span>🔒</span> Role &amp; Menu Access (RBAC)
            </button>

            <button
              onClick={() => setActiveTab('resets')}
              className={`w-full text-left px-3 py-2.5 rounded-xl text-xs font-bold transition-all flex items-center justify-between ${
                activeTab === 'resets' ? 'bg-purple-600 text-white shadow-md shadow-purple-500/10' : 'text-[#A6B0D0] hover:text-white hover:bg-[#0A112B]'
              }`}
            >
              <span className="flex items-center gap-2.5">
                <span>🔑</span> Password Resets
              </span>
              {resetRequests.length > 0 && (
                <span className="px-1.5 py-0.5 rounded-md bg-amber-500 text-black text-[9px] font-black">{resetRequests.length}</span>
              )}
            </button>

            <div className="text-[10px] font-bold text-[#8492D3] uppercase tracking-widest px-3 pt-6 mb-3">Alerts &amp; System</div>

            <button
              onClick={() => setActiveTab('alert_prefs')}
              className={`w-full text-left px-3 py-2.5 rounded-xl text-xs font-bold transition-all flex items-center justify-between ${
                activeTab === 'alert_prefs' ? 'bg-purple-600 text-white shadow-md shadow-purple-500/10' : 'text-[#A6B0D0] hover:text-white hover:bg-[#0A112B]'
              }`}
            >
              <span className="flex items-center gap-2.5">
                <span>📢</span> Alert Rules
              </span>
              {(() => {
                const pendingCount = alertUsers.filter(u =>
                  (u.email_alerts_requested !== null && u.email_alerts_requested !== undefined) ||
                  (u.sms_alerts_requested !== null && u.sms_alerts_requested !== undefined) ||
                  (u.requested_alerts && u.requested_alerts.length > 0)
                ).length;
                return pendingCount > 0 ? (
                  <span className="px-1.5 py-0.5 rounded-md bg-amber-500 text-black text-[8px] font-black">{pendingCount}</span>
                ) : null;
              })()}
            </button>

            <button
              onClick={() => setActiveTab('contacts')}
              className={`w-full text-left px-3 py-2.5 rounded-xl text-xs font-bold transition-all flex items-center gap-2.5 ${
                activeTab === 'contacts' ? 'bg-purple-600 text-white shadow-md shadow-purple-500/10' : 'text-[#A6B0D0] hover:text-white hover:bg-[#0A112B]'
              }`}
            >
              <span>📍</span> External Contacts
            </button>

            <button
              onClick={() => setActiveTab('logs')}
              className={`w-full text-left px-3 py-2.5 rounded-xl text-xs font-bold transition-all flex items-center gap-2.5 ${
                activeTab === 'logs' ? 'bg-purple-600 text-white shadow-md shadow-purple-500/10' : 'text-[#A6B0D0] hover:text-white hover:bg-[#0A112B]'
              }`}
            >
              <span>📜</span> Security Alerts &amp; Notifications Log
            </button>
          </div>

          <div className="p-3 bg-[#0A112B]/40 rounded-xl border border-[#16223A]">
            <div className="text-[10px] font-bold text-[#A6B0D0]">Security Engine</div>
            <div className="text-[11px] text-purple-400 font-semibold mt-1 flex items-center gap-1.5">
              <span className="w-1.5 h-1.5 rounded-full bg-purple-400 animate-pulse" />
              Role: USER &amp; ADMIN Only
            </div>
          </div>
        </aside>

        {/* Right Side Main Console */}
        <main className="flex-1 p-6 md:p-8 overflow-y-auto space-y-6 bg-[#060814]">
          {/* Notifications banner */}
          <AnimatePresence mode="wait">
            {error && (
              <motion.div
                initial={{ opacity: 0, y: -10 }}
                animate={{ opacity: 1, y: 0 }}
                exit={{ opacity: 0, y: -10 }}
                className="p-4 rounded-xl bg-red-950/20 border border-red-500/30 text-red-400 text-xs flex items-center justify-between"
              >
                <div className="flex items-center gap-2">
                  <span>🚨</span>
                  <div className="font-semibold">{error}</div>
                </div>
                <button onClick={() => setError(null)} className="text-red-500 hover:text-red-200 cursor-pointer">✕</button>
              </motion.div>
            )}

            {successMsg && (
              <motion.div
                initial={{ opacity: 0, y: -10 }}
                animate={{ opacity: 1, y: 0 }}
                exit={{ opacity: 0, y: -10 }}
                className="p-4 rounded-xl bg-emerald-950/20 border border-emerald-500/30 text-emerald-400 text-xs flex items-center justify-between"
              >
                <div className="flex items-center gap-2">
                  <span>✅</span>
                  <div className="font-semibold">{successMsg}</div>
                </div>
                <button onClick={() => setSuccessMsg(null)} className="text-emerald-500 hover:text-emerald-200 cursor-pointer">✕</button>
              </motion.div>
            )}
          </AnimatePresence>

          {/* TAB 1: User Management */}
          {activeTab === 'users' && (
            <div className="space-y-6">
              {/* Header Stats */}
              <div className="flex flex-col sm:flex-row justify-between items-start sm:items-center gap-4">
                <div>
                  <h2 className="text-base font-bold text-white uppercase tracking-wider">User Management</h2>
                  <p className="text-xs text-[#8492D3]">Manage user accounts, set roles (USER or ADMIN), and adjust menu clearances</p>
                </div>
                <div className="flex items-center gap-3">
                  <div className="flex p-1 bg-[#0A112B] rounded-xl border border-[#16223A] text-[11px] font-semibold">
                    <button
                      onClick={() => setUserSubFilter('active')}
                      className={`px-3.5 py-1.5 rounded-lg transition-all cursor-pointer ${userSubFilter === 'active' ? 'bg-purple-600 text-white shadow' : 'text-[#A6B0D0] hover:text-white'}`}
                    >
                      Active
                    </button>
                    <button
                      onClick={() => setUserSubFilter('pending')}
                      className={`px-3.5 py-1.5 rounded-lg transition-all cursor-pointer ${userSubFilter === 'pending' ? 'bg-amber-600 text-white shadow' : 'text-[#A6B0D0] hover:text-white'}`}
                    >
                      Pending
                    </button>
                  </div>

                  <button
                    onClick={() => setShowAddForm(!showAddForm)}
                    className="px-3.5 py-2 bg-purple-600 hover:bg-purple-500 text-white rounded-xl text-xs font-semibold cursor-pointer"
                  >
                    {showAddForm ? '✕ Cancel' : '＋ Add User'}
                  </button>
                </div>
              </div>

              {showAddForm && (
                <div className="bg-[#0A112B] border border-[#16223A] rounded-2xl p-5 space-y-4">
                  <h3 className="text-xs font-bold uppercase tracking-wider text-[#A6B0D0]">Provision New User</h3>
                  <form onSubmit={handleAddUserSubmit} className="grid grid-cols-1 sm:grid-cols-2 gap-4">
                    <input type="text" placeholder="Full Name" required value={addFullName} onChange={e => setAddFullName(e.target.value)}
                      className="bg-[#0A112B] border border-[#16223A] rounded-xl px-4 py-2 text-xs focus:outline-none" />
                    <input type="text" placeholder="Phone (+91 99999 88888)" required value={addPhoneNumber} onChange={e => setAddPhoneNumber(e.target.value)}
                      className="bg-[#0A112B] border border-[#16223A] rounded-xl px-4 py-2 text-xs focus:outline-none" />
                    <input type="email" placeholder="Email" required value={addEmail} onChange={e => setAddEmail(e.target.value)}
                      className="bg-[#0A112B] border border-[#16223A] rounded-xl px-4 py-2 text-xs focus:outline-none" />
                    <input type="password" placeholder="Password (Min 8, upper, number, special)" required value={addPassword} onChange={e => setAddPassword(e.target.value)}
                      className="bg-[#0A112B] border border-[#16223A] rounded-xl px-4 py-2 text-xs focus:outline-none" />
                    {/* ONLY USER AND ADMIN ROLES */}
                    <select value={addRole} onChange={e => setAddRole(e.target.value)}
                      className="bg-[#0A112B] border border-[#16223A] rounded-xl px-4 py-2 text-xs focus:outline-none font-bold uppercase">
                      <option value="user">USER</option>
                      <option value="admin">ADMIN</option>
                    </select>
                    <div className="flex items-center gap-2 select-none">
                      <input type="checkbox" id="addApp" checked={addIsApproved} onChange={e => setAddIsApproved(e.target.checked)} className="rounded cursor-pointer" />
                      <label htmlFor="addApp" className="text-xs text-[#A6B0D0] cursor-pointer">Pre-Approved Account</label>
                    </div>
                    <div className="sm:col-span-2 flex justify-end gap-3 pt-2">
                      <button type="submit" disabled={addLoading} className="px-5 py-2.5 bg-purple-600 hover:bg-purple-500 text-xs font-semibold rounded-xl text-white cursor-pointer">
                        {addLoading ? 'Creating...' : 'Create Account'}
                      </button>
                    </div>
                  </form>
                </div>
              )}

              <div className="bg-[#0A112B] border border-[#16223A]/80 rounded-2xl overflow-hidden shadow-xl">
                <table className="w-full text-left text-xs border-collapse font-body">
                  <thead>
                    <tr className="bg-[#0A112B] border-b border-[#16223A] text-[#A6B0D0] text-[9px] font-bold uppercase tracking-widest">
                      <th className="px-6 py-3.5">Name &amp; ID</th>
                      <th className="px-6 py-3.5">Email</th>
                      <th className="px-6 py-3.5">Phone</th>
                      <th className="px-6 py-3.5 text-center">Role Clearance</th>
                      <th className="px-6 py-3.5 text-center">Menu Access</th>
                      <th className="px-6 py-3.5 text-center">Status</th>
                      <th className="px-6 py-3.5 text-right">Actions</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-zinc-850 text-[#EEEEF5]">
                    {displayedUsers.map(u => (
                      <tr key={u.id} className="hover:bg-[#0F1A2E]/10 transition-colors">
                        <td className="px-6 py-4 font-semibold text-white">
                          <div>{u.full_name || 'N/A'}</div>
                          <div className="text-[10px] text-[#8492D3] font-light">ID #{u.id}</div>
                        </td>
                        <td className="px-6 py-4 text-[#A6B0D0]">{u.email}</td>
                        <td className="px-6 py-4 font-mono text-[#A6B0D0]">{u.phone_number || 'N/A'}</td>

                        {/* ONLY USER AND ADMIN IN ROLE SELECTION DROPDOWN */}
                        <td className="px-6 py-4 text-center">
                          <select
                            value={u.role === 'admin' ? 'admin' : 'user'}
                            onChange={(e) => handleRoleChange(u.id, e.target.value)}
                            className={`border rounded-lg px-2.5 py-1 text-[11px] font-bold uppercase focus:outline-none cursor-pointer ${
                              u.role === 'admin' ? 'bg-purple-950/40 border-purple-500/40 text-purple-400' : 'bg-[#0A112B] border-[#16223A] text-[#EEEEF5]'
                            }`}
                          >
                            <option value="user">USER</option>
                            <option value="admin">ADMIN</option>
                          </select>
                        </td>

                        {/* Menu Access Summary */}
                        <td className="px-6 py-4 text-center">
                          <div className="flex flex-wrap gap-1 justify-center max-w-xs">
                            {(u.allowed_menus || ['dashboard', 'chat', 'statistics', 'alerts']).map(m => (
                              <span key={m} className={`px-1.5 py-0.5 rounded border text-[8px] uppercase tracking-wider ${
                                m === 'admin' ? 'bg-purple-950/40 border-purple-500/30 text-purple-300 font-bold' : 'bg-[#0A112B] border-[#16223A] text-[#A6B0D0]'
                              }`}>
                                {m}
                              </span>
                            ))}
                          </div>
                        </td>

                        <td className="px-6 py-4 text-center">
                          {!u.is_active ? (
                            <span className="px-2 py-0.5 rounded-full bg-red-950/40 border border-red-500/40 text-red-400 text-[9px] font-bold">Deactivated</span>
                          ) : u.is_approved ? (
                            <span className="px-2 py-0.5 rounded-full bg-emerald-950/20 border border-emerald-500/30 text-emerald-400 text-[9px] font-bold">Active</span>
                          ) : (
                            <span className="px-2 py-0.5 rounded-full bg-amber-950/20 border border-amber-500/30 text-amber-400 text-[9px] font-bold animate-pulse">Pending Review</span>
                          )}
                        </td>

                        <td className="px-6 py-4 text-right">
                          <div className="inline-flex gap-2">
                            <button
                              onClick={() => openEditModal(u)}
                              className="px-2.5 py-1 bg-purple-600/20 border border-purple-500/30 hover:bg-purple-600 hover:text-white text-purple-300 font-bold text-[9px] rounded-lg transition-all cursor-pointer"
                              title="Edit user details and menu permissions"
                            >
                              ✏️ Edit Details
                            </button>

                            {!u.is_approved && u.is_active && (
                              <button onClick={() => handleApproveUser(u.id)} className="px-2.5 py-1 bg-emerald-600 hover:bg-emerald-500 text-white font-bold text-[9px] rounded-lg cursor-pointer">
                                Approve
                              </button>
                            )}

                            {u.is_active && (
                              <button
                                onClick={() => handleDeactivateUser(u.id)}
                                className="px-2.5 py-1 bg-[#0A112B] border border-[#16223A] hover:bg-red-950/40 hover:text-red-400 text-[#A6B0D0] font-bold text-[9px] rounded-lg transition-all cursor-pointer"
                                title="Deactivate user"
                              >
                                Deactivate
                              </button>
                            )}
                          </div>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}

          {/* TAB 2: User Pending Change Requests */}
          {activeTab === 'user_requests' && (
            <div className="space-y-6">
              <div>
                <h2 className="text-base font-bold text-white uppercase tracking-wider">Pending User Change &amp; Access Requests</h2>
                <p className="text-xs text-[#8492D3] font-body">Review user requests for sensitive profile updates (email, phone), admin role promotion, or additional menu access clearances.</p>
              </div>

              <div className="bg-[#0A112B] border border-[#16223A]/80 rounded-2xl overflow-hidden shadow-xl">
                {userRequests.length === 0 ? (
                  <div className="p-12 text-center text-[#8492D3] text-xs">No pending user change requests at this time.</div>
                ) : (
                  <table className="w-full text-left text-xs border-collapse font-body">
                    <thead>
                      <tr className="bg-[#0A112B] border-b border-[#16223A] text-[#A6B0D0] text-[9px] font-bold uppercase tracking-widest">
                        <th className="px-6 py-3.5">User</th>
                        <th className="px-6 py-3.5">Request Type</th>
                        <th className="px-6 py-3.5">Requested Changes</th>
                        <th className="px-6 py-3.5">Submitted Date</th>
                        <th className="px-6 py-3.5 text-right">Admin Action</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-zinc-850 text-[#EEEEF5]">
                      {userRequests.map(req => {
                        const typeLabels = {
                          email_change: '📧 Email Change',
                          phone_change: '📞 Phone Number Change',
                          role_change: '👑 Role Promotion (Admin)',
                          menu_access: '🔒 Menu Access Clearance',
                          password_change: '🔑 Password Change / Reset',
                        };
                        return (
                          <tr key={req.id} className="hover:bg-[#0F1A2E]/10">
                            <td className="px-6 py-4 font-semibold text-white">
                              <div>{req.user_full_name || req.user_email}</div>
                              <div className="text-[10px] text-[#8492D3]">{req.user_email}</div>
                            </td>
                            <td className="px-6 py-4">
                              <span className="px-2 py-0.5 rounded bg-purple-950/40 border border-purple-500/30 text-purple-300 text-[9px] font-bold uppercase">
                                {typeLabels[req.request_type] || req.request_type}
                              </span>
                            </td>
                            <td className="px-6 py-4 font-mono text-[#EEEEF5]">
                              {req.request_type === 'email_change' && <div>New Email: <span className="text-emerald-400 font-bold">{req.requested_data.email}</span></div>}
                              {req.request_type === 'phone_change' && <div>New Phone: <span className="text-emerald-400 font-bold">{req.requested_data.phone_number}</span></div>}
                              {req.request_type === 'role_change' && <div>Requested Role: <span className="text-purple-400 font-bold uppercase">{req.requested_data.role}</span></div>}
                              {req.request_type === 'password_change' && <div>Password Update: <span className="text-purple-400 font-bold">••••••••</span> (Masked for Security)</div>}
                              {req.request_type === 'menu_access' && (
                                <div className="flex flex-wrap gap-1">
                                  {(req.requested_data.allowed_menus || []).map(m => (
                                    <span key={m} className="px-1.5 py-0.5 rounded bg-[#0A112B] border border-[#16223A] text-[8px] uppercase text-[#A6B0D0]">{m}</span>
                                  ))}
                                </div>
                              )}
                            </td>
                            <td className="px-6 py-4 text-[#A6B0D0] font-mono text-[10px]">
                              {formatDateTime(req.created_at, undefined, { seconds: true })}
                            </td>
                            <td className="px-6 py-4 text-right">
                              <div className="inline-flex gap-2">
                                <button
                                  onClick={() => handleApproveUserRequest(req.id)}
                                  className="px-3 py-1 bg-emerald-600 hover:bg-emerald-500 text-white font-bold text-[10px] rounded-lg transition-all cursor-pointer"
                                >
                                  ✓ Approve &amp; Apply
                                </button>
                                <button
                                  onClick={() => handleRejectUserRequest(req.id)}
                                  className="px-2.5 py-1 bg-[#0A112B] border border-[#16223A] hover:bg-red-950/30 hover:text-red-400 text-[#A6B0D0] font-bold text-[10px] rounded-lg transition-all cursor-pointer"
                                >
                                  ✕ Reject
                                </button>
                              </div>
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                )}
              </div>
            </div>
          )}

          {/* TAB 3: Dedicated Deactivated Users List */}
          {activeTab === 'deactivated' && (
            <div className="space-y-6">
              <div>
                <h2 className="text-base font-bold text-white uppercase tracking-wider">Deactivated &amp; Dismissed Users</h2>
                <p className="text-xs text-[#8492D3]">Dedicated registry of revoked or deactivated user accounts. Easily reactivate accounts to restore access.</p>
              </div>

              <div className="bg-[#0A112B] border border-[#16223A]/80 rounded-2xl overflow-hidden shadow-xl">
                {deactivatedUsers.length === 0 ? (
                  <div className="p-12 text-center text-[#8492D3] text-xs">No deactivated or dismissed users in network.</div>
                ) : (
                  <table className="w-full text-left text-xs border-collapse font-body">
                    <thead>
                      <tr className="bg-[#0A112B] border-b border-[#16223A] text-[#A6B0D0] text-[9px] font-bold uppercase tracking-widest">
                        <th className="px-6 py-3.5">User Name</th>
                        <th className="px-6 py-3.5">Email</th>
                        <th className="px-6 py-3.5">Phone Number</th>
                        <th className="px-6 py-3.5 text-center">Previous Role</th>
                        <th className="px-6 py-3.5 text-center">Account Status</th>
                        <th className="px-6 py-3.5 text-right">Restoration Actions</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-zinc-850 text-[#EEEEF5]">
                      {deactivatedUsers.map(u => (
                        <tr key={u.id} className="hover:bg-[#0F1A2E]/10">
                          <td className="px-6 py-4 font-semibold text-white">{u.full_name || 'N/A'}</td>
                          <td className="px-6 py-4 text-[#A6B0D0]">{u.email}</td>
                          <td className="px-6 py-4 font-mono text-[#A6B0D0]">{u.phone_number || 'N/A'}</td>
                          <td className="px-6 py-4 text-center">
                            <span className="px-2 py-0.5 rounded-full bg-[#0A112B] border border-[#16223A] text-[#A6B0D0] text-[9px] font-bold uppercase">
                              {u.role}
                            </span>
                          </td>
                          <td className="px-6 py-4 text-center">
                            <span className="px-2.5 py-1 rounded-full bg-red-950/40 border border-red-500/40 text-red-400 text-[9px] font-bold uppercase tracking-wider">
                              Dismissed / Deactivated
                            </span>
                          </td>
                          <td className="px-6 py-4 text-right">
                            <div className="inline-flex gap-2">
                              <button
                                onClick={() => handleReactivateUser(u.id)}
                                className="px-3 py-1.5 bg-emerald-600 hover:bg-emerald-500 text-white font-bold text-[10px] rounded-xl transition-all cursor-pointer shadow-md shadow-emerald-600/10 flex items-center gap-1"
                              >
                                ↺ Reactivate User
                              </button>
                              <button
                                onClick={() => openEditModal(u)}
                                className="px-2.5 py-1 bg-[#0A112B] border border-[#16223A] hover:bg-[#0F1A2E] text-[#EEEEF5] font-bold text-[9px] rounded-lg cursor-pointer"
                              >
                                Edit
                              </button>
                              <button
                                onClick={() => handleDeleteUser(u.id)}
                                className="px-2.5 py-1 bg-[#0A112B] border border-[#16223A] hover:bg-red-950/20 hover:text-red-400 text-[#A6B0D0] font-bold text-[9px] rounded-lg cursor-pointer"
                              >
                                Delete
                              </button>
                            </div>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                )}
              </div>
            </div>
          )}

          {/* TAB 4: Role & Menu Access Matrix (RBAC) */}
          {activeTab === 'rbac' && (
            <div className="space-y-6">
              <div>
                <h2 className="text-base font-bold text-white uppercase tracking-wider">Role-Based Menu Access Control (RBAC)</h2>
                <p className="text-xs text-[#8492D3] font-body">Configure default menu access per role (USER vs ADMIN). Note: Admin Control Panel is strictly for ADMIN role.</p>
              </div>

              <div className="grid grid-cols-1 gap-6">
                {ROLES.map(r => {
                  const currentMenus = rolePermissions[r.key] || (r.key === 'admin' ? ['dashboard', 'chat', 'statistics', 'admin', 'alerts'] : ['dashboard', 'chat', 'statistics', 'alerts']);
                  return (
                    <div key={r.key} className="bg-[#0A112B] border border-[#16223A] rounded-2xl p-6 space-y-4">
                      <div className="flex justify-between items-center pb-4 border-b border-[#16223A]">
                        <div className="flex items-center gap-3">
                          <span className={`px-3 py-1 rounded-full text-xs font-black uppercase tracking-wider border ${r.color}`}>
                            Role: {r.label}
                          </span>
                          <span className="text-xs text-[#A6B0D0] font-light">Default system permissions for {r.label} clearance tier</span>
                        </div>
                        <button
                          onClick={() => handleSaveRolePermissions(r.key, currentMenus)}
                          className="px-4 py-1.5 bg-purple-600 hover:bg-purple-500 text-white rounded-xl text-xs font-semibold cursor-pointer shadow-md shadow-purple-500/10"
                        >
                          Save {r.label} Defaults
                        </button>
                      </div>

                      <div className="grid grid-cols-1 sm:grid-cols-2 md:grid-cols-3 gap-3">
                        {SYSTEM_MENUS.map(m => {
                          const isAdminOnlyMenu = m.key === 'admin';
                          const isDisabledForUser = r.key !== 'admin' && isAdminOnlyMenu;
                          const isChecked = currentMenus.includes(m.key) && !isDisabledForUser;

                          return (
                            <label
                              key={m.key}
                              className={`p-3.5 rounded-xl border flex items-start gap-3 transition-all ${
                                isDisabledForUser
                                  ? 'bg-[#060814]/40 border-zinc-900 text-zinc-600 cursor-not-allowed opacity-50'
                                  : isChecked
                                    ? 'bg-purple-950/20 border-purple-500/40 text-white cursor-pointer'
                                    : 'bg-[#0A112B]/30 border-[#16223A] text-[#8492D3] hover:border-[#16223A] cursor-pointer'
                              }`}
                            >
                              <input
                                type="checkbox"
                                disabled={isDisabledForUser}
                                checked={isChecked}
                                onChange={() => toggleRoleMenu(r.key, m.key)}
                                className="mt-0.5 rounded border-[#16223A] text-purple-600 focus:ring-0 cursor-pointer disabled:cursor-not-allowed"
                              />
                              <div>
                                <div className="text-xs font-bold flex items-center gap-1.5">
                                  {m.label}
                                  {isAdminOnlyMenu && <span className="text-[8px] px-1 py-0.2 bg-purple-950 text-purple-400 border border-purple-500/30 rounded font-mono">ADMIN ONLY</span>}
                                </div>
                                <div className="text-[10px] text-[#8492D3] leading-tight mt-0.5">{m.desc}</div>
                              </div>
                            </label>
                          );
                        })}
                      </div>
                    </div>
                  );
                })}
              </div>
            </div>
          )}

          {/* TAB 5: Password Reset Requests */}
          {activeTab === 'resets' && (
            <div className="space-y-6">
              <div>
                <h2 className="text-base font-bold text-white uppercase tracking-wider">Password Reset Queue</h2>
                <p className="text-xs text-[#8492D3]">Authorize user requests to reset credentials without security questions</p>
              </div>

              <div className="bg-[#0A112B] border border-[#16223A]/80 rounded-2xl overflow-hidden">
                {resetRequests.length === 0 ? (
                  <div className="p-12 text-center text-[#8492D3] text-xs">No pending reset requests.</div>
                ) : (
                  <table className="w-full text-left text-xs border-collapse">
                    <thead>
                      <tr className="bg-[#0A112B] border-b border-[#16223A] text-[#A6B0D0] text-[9px] font-bold uppercase tracking-widest">
                        <th className="px-6 py-3.5">User Email</th>
                        <th className="px-6 py-3.5">Requested Time</th>
                        <th className="px-6 py-3.5 text-center">Status</th>
                        <th className="px-6 py-3.5 text-right">Actions</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-zinc-850 text-[#EEEEF5] font-body">
                      {resetRequests.map(r => (
                        <tr key={r.id}>
                          <td className="px-6 py-4 font-semibold text-white">{r.user_email}</td>
                          <td className="px-6 py-4 text-[#A6B0D0]">{formatDateTime(r.created_at, undefined, { seconds: true })}</td>
                          <td className="px-6 py-4 text-center">
                            <span className="px-2 py-0.5 rounded-full bg-amber-950/20 border border-amber-500/30 text-amber-400 text-[9px] font-bold animate-pulse">Pending Review</span>
                          </td>
                          <td className="px-6 py-4 text-right">
                            <div className="inline-flex gap-2">
                              <button onClick={() => handleApproveReset(r.id)} className="px-2.5 py-1 bg-emerald-600 hover:bg-emerald-500 text-white font-bold text-[9px] rounded-lg cursor-pointer">Approve Reset</button>
                              <button onClick={() => handleRejectReset(r.id)} className="px-2.5 py-1 bg-[#0A112B] border border-[#16223A] hover:bg-red-950/20 hover:text-red-400 text-[#A6B0D0] font-bold text-[9px] rounded-lg cursor-pointer">Reject</button>
                            </div>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                )}
              </div>
            </div>
          )}

          {/* TAB 6: User Alert Preferences */}
          {activeTab === 'alert_prefs' && (
            <div className="space-y-6">
              <div>
                <h2 className="text-base font-bold text-white uppercase tracking-wider">User Alert Rules Administration</h2>
                <p className="text-xs text-[#8492D3]">View and approve user-requested email and SMS security alert preferences</p>
              </div>

              <div className="bg-[#0A112B] border border-[#16223A]/80 rounded-2xl overflow-hidden shadow-xl">
                <table className="w-full text-left text-xs border-collapse font-body">
                  <thead>
                    <tr className="bg-[#0A112B] border-b border-[#16223A] text-[#A6B0D0] text-[9px] font-bold uppercase tracking-widest">
                      <th className="px-6 py-3.5">User</th>
                      <th className="px-6 py-3.5">Selected Alert Codes</th>
                      <th className="px-6 py-3.5 text-center">Email Alerts</th>
                      <th className="px-6 py-3.5 text-center">SMS Alerts</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-zinc-850 text-[#EEEEF5]">
                    {alertUsers.map(u => {
                      const hasPendingEmail = u.email_alerts_requested !== null && u.email_alerts_requested !== undefined;
                      const hasPendingSms = u.sms_alerts_requested !== null && u.sms_alerts_requested !== undefined;
                      const hasPendingCodes = u.requested_alerts && u.requested_alerts.length > 0;
                      const hasPending = hasPendingEmail || hasPendingSms || hasPendingCodes;
                      return (
                        <tr key={u.user_id} className={`hover:bg-[#0F1A2E]/10 transition-colors ${hasPending ? 'bg-amber-950/5 border-l-2 border-l-amber-500/40' : ''}`}>
                          <td className="px-6 py-4 font-semibold text-white">
                            <div>{u.full_name || u.email}</div>
                            <div className="text-[10px] text-[#8492D3]">{u.email}</div>
                            {hasPending && (
                              <div className="mt-1.5 px-2 py-0.5 rounded-md bg-amber-500/15 border border-amber-500/30 text-amber-400 text-[8px] font-black uppercase tracking-wider inline-block animate-pulse">
                                ⚡ Pending Approval
                              </div>
                            )}
                          </td>
                          <td className="px-6 py-4">
                            <div className="flex flex-wrap gap-1">
                              {(u.selected_alerts || []).map(code => (
                                <span key={code} className="px-2 py-0.5 rounded bg-purple-950/40 border border-purple-500/20 text-purple-300 text-[9px] font-mono">
                                  {ALERT_NAMES[code] || `Code ${code}`}
                                </span>
                              ))}
                            </div>
                            {hasPendingCodes && (
                              <div className="mt-2 space-y-1.5">
                                <div className="text-[8px] text-amber-400 font-bold uppercase tracking-wider">Requested Code Change →</div>
                                <div className="flex flex-wrap gap-1">
                                  {u.requested_alerts.map(code => (
                                    <span key={code} className="px-2 py-0.5 rounded bg-amber-950/40 border border-amber-500/30 text-amber-300 text-[9px] font-mono">
                                      {ALERT_NAMES[code] || `Code ${code}`}
                                    </span>
                                  ))}
                                </div>
                                <button
                                  onClick={() => api.admin.approveUserPreferences(u.user_id).then(() => loadAllData())}
                                  className="mt-1 px-2.5 py-1 rounded-lg text-[9px] font-black bg-amber-500/20 border border-amber-500/50 text-amber-400 hover:bg-amber-500/30 transition-all cursor-pointer"
                                >
                                  ⚡ Approve Codes
                                </button>
                              </div>
                            )}
                          </td>
                          <td className="px-6 py-4 text-center">
                            {hasPendingEmail ? (
                              <div className="flex flex-col items-center gap-1.5">
                                <div className={`text-[8px] font-bold uppercase ${u.email_alerts_requested ? 'text-emerald-400' : 'text-red-400'}`}>
                                  {u.email_alerts_requested ? 'Request: Enable Email' : 'Request: Stop Email'}
                                </div>
                                <div className="flex gap-1.5">
                                  <button
                                    onClick={() => api.admin.approveUserChannel(u.user_id, 'email', u.email_alerts_requested).then(() => loadAllData())}
                                    className={`px-2.5 py-1 rounded-lg text-[9px] font-black transition-all cursor-pointer animate-pulse ${
                                      u.email_alerts_requested
                                        ? 'bg-emerald-500/20 border border-emerald-500/50 text-emerald-400 hover:bg-emerald-500/30'
                                        : 'bg-red-500/20 border border-red-500/50 text-red-400 hover:bg-red-500/30'
                                    }`}
                                  >
                                    ✓ Approve
                                  </button>
                                  <button
                                    onClick={() => api.admin.approveUserChannel(u.user_id, 'email', !u.email_alerts_requested).then(() => loadAllData())}
                                    className="px-2 py-1 rounded-lg text-[9px] font-bold bg-[#0A112B] border border-[#16223A] text-[#8492D3] hover:text-red-400 hover:border-red-500/30 transition-all cursor-pointer"
                                  >
                                    ✕ Reject
                                  </button>
                                </div>
                              </div>
                            ) : (
                              <button
                                onClick={() => api.admin.approveUserChannel(u.user_id, 'email', !u.email_alerts_approved).then(() => loadAllData())}
                                className={`px-3 py-1 rounded-lg text-[9px] font-bold transition-all cursor-pointer ${
                                  u.email_alerts_approved
                                    ? 'bg-emerald-950/40 border border-emerald-500/30 text-emerald-400 hover:bg-red-950/20 hover:text-red-400 hover:border-red-500/20'
                                    : 'bg-[#0A112B] border border-[#16223A] text-[#8492D3] hover:text-emerald-400 hover:border-emerald-500/30'
                                }`}
                              >
                                {u.email_alerts_approved ? '✓ Email Active' : '✕ Disabled'}
                              </button>
                            )}
                          </td>
                          <td className="px-6 py-4 text-center">
                            {hasPendingSms ? (
                              <div className="flex flex-col items-center gap-1.5">
                                <div className={`text-[8px] font-bold uppercase ${u.sms_alerts_requested ? 'text-emerald-400' : 'text-red-400'}`}>
                                  {u.sms_alerts_requested ? 'Request: Enable SMS' : 'Request: Stop SMS'}
                                </div>
                                <div className="flex gap-1.5">
                                  <button
                                    onClick={() => api.admin.approveUserChannel(u.user_id, 'sms', u.sms_alerts_requested).then(() => loadAllData())}
                                    className={`px-2.5 py-1 rounded-lg text-[9px] font-black transition-all cursor-pointer animate-pulse ${
                                      u.sms_alerts_requested
                                        ? 'bg-emerald-500/20 border border-emerald-500/50 text-emerald-400 hover:bg-emerald-500/30'
                                        : 'bg-red-500/20 border border-red-500/50 text-red-400 hover:bg-red-500/30'
                                    }`}
                                  >
                                    ✓ Approve
                                  </button>
                                  <button
                                    onClick={() => api.admin.approveUserChannel(u.user_id, 'sms', !u.sms_alerts_requested).then(() => loadAllData())}
                                    className="px-2 py-1 rounded-lg text-[9px] font-bold bg-[#0A112B] border border-[#16223A] text-[#8492D3] hover:text-red-400 hover:border-red-500/30 transition-all cursor-pointer"
                                  >
                                    ✕ Reject
                                  </button>
                                </div>
                              </div>
                            ) : (
                              <button
                                onClick={() => api.admin.approveUserChannel(u.user_id, 'sms', !u.sms_alerts_approved).then(() => loadAllData())}
                                className={`px-3 py-1 rounded-lg text-[9px] font-bold transition-all cursor-pointer ${
                                  u.sms_alerts_approved
                                    ? 'bg-emerald-950/40 border border-emerald-500/30 text-emerald-400 hover:bg-red-950/20 hover:text-red-400 hover:border-red-500/20'
                                    : 'bg-[#0A112B] border border-[#16223A] text-[#8492D3] hover:text-emerald-400 hover:border-emerald-500/30'
                                }`}
                              >
                                {u.sms_alerts_approved ? '✓ SMS Active' : '✕ Disabled'}
                              </button>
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

          {/* TAB 7: External Contact Recipients */}
          {activeTab === 'contacts' && (
            <div className="space-y-6">
              <div className="flex justify-between items-center">
                <div>
                  <h2 className="text-base font-bold text-white uppercase tracking-wider">External Contact Alert Recipients</h2>
                  <p className="text-xs text-[#8492D3]">Configure manual phone/email contacts for external security dispatch</p>
                </div>
              </div>

              <div className="bg-[#0A112B] border border-[#16223A] rounded-2xl p-5 space-y-4">
                <h3 className="text-xs font-bold uppercase tracking-wider text-[#A6B0D0]">Add External Recipient</h3>
                <form onSubmit={handleAddExternalRecipient} className="grid grid-cols-1 sm:grid-cols-3 gap-4">
                  <input type="text" placeholder="Recipient Name" required value={recName} onChange={e => setRecName(e.target.value)}
                    className="bg-[#0A112B] border border-[#16223A] rounded-xl px-4 py-2 text-xs focus:outline-none" />
                  <input type="email" placeholder="Email Address (Optional)" value={recEmail} onChange={e => setRecEmail(e.target.value)}
                    className="bg-[#0A112B] border border-[#16223A] rounded-xl px-4 py-2 text-xs focus:outline-none" />
                  <input type="text" placeholder="Phone Number (Optional)" value={recPhone} onChange={e => setRecPhone(e.target.value)}
                    className="bg-[#0A112B] border border-[#16223A] rounded-xl px-4 py-2 text-xs focus:outline-none" />
                  <div className="sm:col-span-3 flex justify-end">
                    <button type="submit" disabled={recSaving} className="px-5 py-2.5 bg-purple-600 hover:bg-purple-500 text-xs font-semibold rounded-xl text-white cursor-pointer">
                      {recSaving ? 'Adding...' : 'Add Recipient'}
                    </button>
                  </div>
                </form>
              </div>

              <div className="bg-[#0A112B] border border-[#16223A]/80 rounded-2xl overflow-hidden shadow-xl">
                <table className="w-full text-left text-xs border-collapse font-body">
                  <thead>
                    <tr className="bg-[#0A112B] border-b border-[#16223A] text-[#A6B0D0] text-[9px] font-bold uppercase tracking-widest">
                      <th className="px-6 py-3.5">Name</th>
                      <th className="px-6 py-3.5">Email</th>
                      <th className="px-6 py-3.5">Phone Number</th>
                      <th className="px-6 py-3.5 text-right">Actions</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-zinc-850 text-[#EEEEF5]">
                    {recipients.map(r => (
                      <tr key={r.id} className="hover:bg-[#0F1A2E]/10">
                        <td className="px-6 py-4 font-semibold text-white">{r.name}</td>
                        <td className="px-6 py-4 text-[#A6B0D0]">{r.email || 'N/A'}</td>
                        <td className="px-6 py-4 font-mono text-[#A6B0D0]">{r.phone || 'N/A'}</td>
                        <td className="px-6 py-4 text-right">
                          <button onClick={() => handleDeleteContact(r.id)} className="px-2.5 py-1 bg-[#0A112B] border border-[#16223A] hover:bg-red-950/20 hover:text-red-400 text-[#A6B0D0] font-bold text-[9px] rounded-lg cursor-pointer">Delete</button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}

          {/* TAB 8: Consolidated Security Alerts & Notifications Log */}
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
              <div className="space-y-6 font-body">
                <div className="flex flex-col sm:flex-row justify-between items-start sm:items-center gap-4">
                  <div>
                    <h2 className="text-base font-bold text-white uppercase tracking-wider flex items-center gap-2">
                      <span>Consolidated Security Alerts &amp; Threat Notifications Log</span>
                      <span className="px-2.5 py-0.5 rounded-full bg-purple-950/40 border border-purple-500/30 text-purple-400 text-xs font-mono font-bold">
                        {filteredRows.length} Total Log Records {!logStartDate && !logEndDate ? '(All History)' : (logStartDate === logEndDate ? '(Today)' : `(${formatDate(logStartDate)} to ${formatDate(logEndDate)})`)}
                      </span>
                    </h2>
                    <p className="text-xs text-[#8492D3]">Global audit trail combining all email/SMS security dispatches and threat notifications with date picker and search filters.</p>
                  </div>

                  {/* Date Quick Presets */}
                  <div className="flex items-center gap-1.5 bg-[#0A112B] p-1 border border-[#16223A] rounded-xl text-xs font-bold">
                    <button
                      onClick={() => {
                        const today = new Date().toISOString().split('T')[0];
                        setLogStartDate(today);
                        setLogEndDate(today);
                        fetchUnifiedLogs(today, today);
                      }}
                      className="px-3 py-1 bg-[#0A112B] hover:bg-purple-600 hover:text-white rounded-lg transition-colors cursor-pointer text-[#A6B0D0]"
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
                        fetchUnifiedLogs(start, end);
                      }}
                      className="px-3 py-1 bg-[#0A112B] hover:bg-purple-600 hover:text-white rounded-lg transition-colors cursor-pointer text-[#A6B0D0]"
                    >
                      Last 7 Days
                    </button>
                    <button
                      onClick={() => {
                        setLogStartDate('');
                        setLogEndDate('');
                        fetchUnifiedLogs('', '');
                      }}
                      className="px-3 py-1 bg-[#0A112B] hover:bg-purple-600 hover:text-white rounded-lg transition-colors cursor-pointer text-[#A6B0D0]"
                    >
                      All Time
                    </button>
                  </div>
                </div>

                {/* Filter Controls Grid */}
                <div className="bg-[#0A112B] border border-[#16223A] p-4 rounded-2xl grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-6 gap-3 items-end">
                  <div>
                    <label className="block text-[9px] font-bold text-[#A6B0D0] uppercase mb-1">Log Type</label>
                    <select
                      value={logCategory}
                      onChange={e => {
                        const val = e.target.value;
                        setLogCategory(val);
                        if (val === 'dispatches') setLogSeverityFilter('all');
                        if (val === 'notifications') setLogStatusFilter('all');
                      }}
                      className="w-full bg-[#0A112B] border border-[#16223A] rounded-xl px-3 py-2 text-xs text-white focus:outline-none focus:border-purple-500 font-bold cursor-pointer"
                    >
                      <option value="all">All Security &amp; Threat Logs</option>
                      <option value="dispatches">Email &amp; SMS Dispatches</option>
                      <option value="notifications">Airspace Threat Notifications</option>
                    </select>
                  </div>

                  <div>
                    <label className="block text-[9px] font-bold text-[#A6B0D0] uppercase mb-1">Start Date</label>
                    <DateInput
                      type="date"
                      min={MIN_DB_DATE}
                      max={getTodayDateStr()}
                      value={logStartDate}
                      onChange={e => setLogStartDate(e.target.value)}
                      className="w-full bg-[#0A112B] border border-[#16223A] rounded-xl px-3 py-1.5 text-xs text-white focus:outline-none focus:border-purple-500 cursor-pointer"
                    />
                  </div>

                  <div>
                    <label className="block text-[9px] font-bold text-[#A6B0D0] uppercase mb-1">End Date</label>
                    <DateInput
                      type="date"
                      min={MIN_DB_DATE}
                      max={getTodayDateStr()}
                      value={logEndDate}
                      onChange={e => setLogEndDate(e.target.value)}
                      className="w-full bg-[#0A112B] border border-[#16223A] rounded-xl px-3 py-1.5 text-xs text-white focus:outline-none focus:border-purple-500 cursor-pointer"
                    />
                  </div>

                  <div>
                    <label className="block text-[9px] font-bold text-[#A6B0D0] uppercase mb-1">
                      Dispatch Status {logCategory === 'notifications' && <span className="text-[8px] text-zinc-600">(Disabled)</span>}
                    </label>
                    <select
                      value={logStatusFilter}
                      onChange={e => setLogStatusFilter(e.target.value)}
                      disabled={logCategory === 'notifications'}
                      className="w-full bg-[#0A112B] border border-[#16223A] rounded-xl px-3 py-2 text-xs text-white focus:outline-none focus:border-purple-500 font-bold disabled:opacity-40 disabled:cursor-not-allowed disabled:bg-[#0A112B]/50"
                    >
                      <option value="all">All Statuses</option>
                      <option value="sent">✓ Success Only (Sent)</option>
                      <option value="failed">✕ Failed Only (Error)</option>
                    </select>
                  </div>

                  <div>
                    <label className="block text-[9px] font-bold text-[#A6B0D0] uppercase mb-1">
                      Threat Severity {logCategory === 'dispatches' && <span className="text-[8px] text-zinc-600">(Disabled)</span>}
                    </label>
                    <select
                      value={logSeverityFilter}
                      onChange={e => setLogSeverityFilter(e.target.value)}
                      disabled={logCategory === 'dispatches'}
                      className="w-full bg-[#0A112B] border border-[#16223A] rounded-xl px-3 py-2 text-xs text-white focus:outline-none focus:border-purple-500 font-bold uppercase disabled:opacity-40 disabled:cursor-not-allowed disabled:bg-[#0A112B]/50"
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
                        setTimeout(() => fetchUnifiedLogs('', '', 'all', 'all'), 10);
                      }}
                      className="px-3 py-2 bg-[#0A112B] border border-[#16223A] hover:bg-[#0F1A2E] text-[#A6B0D0] hover:text-white font-bold text-xs rounded-xl transition-all cursor-pointer"
                    >
                      Reset
                    </button>
                  </div>
                </div>

                {/* Search Bar */}
                <div className="relative">
                  <input
                    type="text"
                    placeholder="🔍 Search master logs by user name, email, flight callsign, hex, or description..."
                    value={logSearchQuery}
                    onChange={e => setLogSearchQuery(e.target.value)}
                    className="w-full bg-[#0A112B] border border-[#16223A] rounded-xl px-4 py-2.5 text-xs text-white focus:outline-none focus:border-purple-500"
                  />
                </div>

                {/* Scrollable Container with Scroller for Viewing Till End */}
                {logLoading ? (
                  <div className="py-12 text-center text-xs text-[#8492D3]">Querying master logs database...</div>
                ) : filteredRows.length === 0 ? (
                  <div className="py-12 text-center text-xs text-[#8492D3] bg-[#0A112B] border border-[#16223A] rounded-2xl">
                    No log records match your selected filters.
                  </div>
                ) : (
                  <div className="border border-[#16223A] rounded-2xl bg-[#0A112B] shadow-xl overflow-hidden">
                    <div className="max-h-[600px] overflow-y-auto overflow-x-auto scrollbar-thin">
                      <table className="w-full text-left text-xs border-collapse">
                        <thead className="sticky top-0 bg-[#0A112B] z-10 border-b border-[#16223A] text-[#A6B0D0] text-[9px] font-bold uppercase tracking-widest shadow-sm">
                          <tr>
                            <th className="px-6 py-3.5">Timestamp (Latest First)</th>
                            <th className="px-6 py-3.5">Log Type</th>
                            <th className="px-6 py-3.5">Target / Recipient</th>
                            <th className="px-6 py-3.5">Details / Summary</th>
                            <th className="px-6 py-3.5 text-right">Status / Severity</th>
                          </tr>
                        </thead>
                        <tbody className="divide-y divide-zinc-850 text-[#EEEEF5] font-body">
                          {filteredRows.map(row => {
                            const isDispatch = row.category === 'dispatch';
                            return (
                              <tr
                                key={row.id}
                                onClick={() => {
                                  const hexMatch = row.raw?.hex || row.raw?.callsign || row.title;
                                  if (hexMatch) {
                                    window.location.href = `/?hex=${encodeURIComponent(hexMatch)}`;
                                  }
                                }}
                                className="hover:bg-purple-950/20 cursor-pointer transition-colors"
                                title="Click to view flight details on map"
                              >
                                <td className="px-6 py-4 font-mono text-[#A6B0D0] text-[10px]">
                                  {formatDateTime(row.timestamp, undefined, { seconds: true })}
                                </td>
                                <td className="px-6 py-4">
                                  {isDispatch ? (
                                    <span className="px-2 py-0.5 rounded bg-blue-950/40 border border-blue-500/30 text-blue-400 text-[9px] font-bold uppercase">
                                      📩 DISPATCH
                                    </span>
                                  ) : (
                                    <span className="px-2 py-0.5 rounded bg-purple-950/40 border border-purple-500/30 text-purple-400 text-[9px] font-bold uppercase">
                                      🚨 THREAT ANOMALY
                                    </span>
                                  )}
                                </td>
                                <td className="px-6 py-4 font-mono font-bold text-white">
                                  <div>{row.title}</div>
                                  <div className="text-[9px] text-[#8492D3]">{row.recipient}</div>
                                </td>
                                <td className="px-6 py-4 text-[#EEEEF5] leading-relaxed max-w-md">
                                  {row.details}
                                </td>
                                <td className="px-6 py-4 text-right font-bold">
                                  {isDispatch ? (
                                    row.status === 'sent' ? (
                                      <span className="px-2.5 py-1 rounded-full bg-emerald-950/40 border border-emerald-500/40 text-emerald-400 text-[9px] uppercase">✓ SUCCESS (SENT)</span>
                                    ) : (
                                      <span className="px-2.5 py-1 rounded-full bg-red-950/40 border border-red-500/40 text-red-400 text-[9px] uppercase">✕ FAILED (ERROR)</span>
                                    )
                                  ) : (
                                    <span className={`px-2.5 py-1 rounded-full border text-[9px] font-bold uppercase ${
                                      row.severity === 'critical'
                                        ? 'bg-red-950/40 border-red-500/40 text-red-400'
                                        : row.severity === 'high'
                                          ? 'bg-orange-950/40 border-orange-500/40 text-orange-400'
                                          : row.severity === 'medium'
                                            ? 'bg-amber-950/40 border-amber-500/40 text-amber-400'
                                            : 'bg-emerald-950/40 border-emerald-500/40 text-emerald-400'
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
        </main>
      </div>

      {/* EDIT USER MODAL */}
      <AnimatePresence>
        {editingUser && (
          <div className="fixed inset-0 z-[5000] flex items-center justify-center p-4 bg-black/75 backdrop-blur-sm">
            <motion.div
              initial={{ scale: 0.95, opacity: 0 }}
              animate={{ scale: 1, opacity: 1 }}
              exit={{ scale: 0.95, opacity: 0 }}
              className="w-full max-w-lg bg-[#0A112B] border border-[#16223A] rounded-3xl shadow-2xl overflow-hidden font-display text-white relative"
            >
              <div className="px-6 py-5 border-b border-[#16223A] flex items-center justify-between bg-[#0A112B]/60">
                <div>
                  <h3 className="text-sm font-bold uppercase tracking-wider">Edit User Details &amp; Clearances</h3>
                  <p className="text-[11px] text-[#A6B0D0] font-light">ID #{editingUser.id} · {editingUser.email}</p>
                </div>
                <button onClick={() => setEditingUser(null)} className="text-[#8492D3] hover:text-white transition-colors cursor-pointer">✕</button>
              </div>

              <form onSubmit={handleSaveEditUser} className="p-6 space-y-4 font-body text-xs">
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
                  <div>
                    <label className="block text-[10px] font-bold text-[#A6B0D0] uppercase mb-1">Full Name</label>
                    <input
                      type="text"
                      required
                      value={editFullName}
                      onChange={e => setEditFullName(e.target.value)}
                      className="w-full bg-[#0A112B] border border-[#16223A] rounded-xl px-3.5 py-2.5 text-xs text-white focus:outline-none focus:border-purple-500"
                    />
                  </div>

                  <div>
                    <label className="block text-[10px] font-bold text-[#A6B0D0] uppercase mb-1">Phone Number</label>
                    <input
                      type="text"
                      required
                      value={editPhoneNumber}
                      onChange={e => setEditPhoneNumber(e.target.value)}
                      className="w-full bg-[#0A112B] border border-[#16223A] rounded-xl px-3.5 py-2.5 text-xs text-white focus:outline-none focus:border-purple-500"
                    />
                  </div>

                  <div className="sm:col-span-2">
                    <label className="block text-[10px] font-bold text-[#A6B0D0] uppercase mb-1">Email Address</label>
                    <input
                      type="email"
                      required
                      value={editEmail}
                      onChange={e => setEditEmail(e.target.value)}
                      className="w-full bg-[#0A112B] border border-[#16223A] rounded-xl px-3.5 py-2.5 text-xs text-white focus:outline-none focus:border-purple-500"
                    />
                  </div>

                  <div>
                    <label className="block text-[10px] font-bold text-[#A6B0D0] uppercase mb-1">Role Clearance Tier</label>
                    {/* ONLY USER AND ADMIN IN ROLE CLEARANCE TIER DROPDOWN */}
                    <select
                      value={editRole === 'admin' ? 'admin' : 'user'}
                      onChange={e => {
                        const newR = e.target.value;
                        setEditRole(newR);
                        if (newR !== 'admin') {
                          setEditAllowedMenus(prev => prev.filter(m => m !== 'admin'));
                        }
                      }}
                      className="w-full bg-[#0A112B] border border-[#16223A] rounded-xl px-3 py-2.5 text-xs text-white focus:outline-none focus:border-purple-500 font-bold uppercase cursor-pointer"
                    >
                      <option value="user">USER</option>
                      <option value="admin">ADMIN</option>
                    </select>
                  </div>

                  <div>
                    <label className="block text-[10px] font-bold text-[#A6B0D0] uppercase mb-1">Account Status</label>
                    <select
                      value={editIsActive ? (editIsApproved ? 'active' : 'pending') : 'deactivated'}
                      onChange={e => {
                        const val = e.target.value;
                        if (val === 'active') { setEditIsActive(true); setEditIsApproved(true); }
                        else if (val === 'pending') { setEditIsActive(true); setEditIsApproved(false); }
                        else { setEditIsActive(false); setEditIsApproved(true); }
                      }}
                      className="w-full bg-[#0A112B] border border-[#16223A] rounded-xl px-3 py-2.5 text-xs text-white focus:outline-none focus:border-purple-500 font-bold uppercase cursor-pointer"
                    >
                      <option value="active">Active &amp; Approved</option>
                      <option value="pending">Pending Approval</option>
                      <option value="deactivated">Deactivated / Dismissed</option>
                    </select>
                  </div>
                </div>

                {/* Specific Menu Access Checkboxes */}
                <div className="pt-2 border-t border-[#16223A]">
                  <label className="block text-[10px] font-bold text-[#A6B0D0] uppercase mb-2">Specific Menu Access Permissions (RBAC)</label>
                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                    {SYSTEM_MENUS.map(m => {
                      const isAdminOnly = m.key === 'admin';
                      const isDisabled = editRole !== 'admin' && isAdminOnly;
                      const isChecked = editAllowedMenus.includes(m.key) && !isDisabled;

                      return (
                        <label
                          key={m.key}
                          className={`p-2.5 rounded-xl border flex items-center gap-2.5 transition-all ${
                            isDisabled
                              ? 'bg-[#060814]/40 border-zinc-900 text-zinc-600 cursor-not-allowed opacity-50'
                              : isChecked
                                ? 'bg-purple-950/30 border-purple-500/40 text-white cursor-pointer'
                                : 'bg-[#0A112B]/30 border-[#16223A] text-[#8492D3] cursor-pointer'
                          }`}
                        >
                          <input
                            type="checkbox"
                            disabled={isDisabled}
                            checked={isChecked}
                            onChange={() => toggleEditMenu(m.key)}
                            className="rounded border-[#16223A] text-purple-600 focus:ring-0 cursor-pointer disabled:cursor-not-allowed"
                          />
                          <span className="text-[11px] font-semibold flex items-center gap-1">
                            {m.label}
                            {isAdminOnly && <span className="text-[8px] text-purple-400 font-mono font-bold">(ADMIN ONLY)</span>}
                          </span>
                        </label>
                      );
                    })}
                  </div>
                </div>

                <div className="flex justify-end gap-3 pt-4 border-t border-[#16223A]">
                  <button
                    type="button"
                    onClick={() => setEditingUser(null)}
                    className="px-4 py-2 bg-[#0A112B] border border-[#16223A] hover:bg-[#0F1A2E] rounded-xl text-xs font-semibold cursor-pointer"
                  >
                    Cancel
                  </button>
                  <button
                    type="submit"
                    disabled={editLoading}
                    className="px-5 py-2 bg-purple-600 hover:bg-purple-500 rounded-xl text-xs font-semibold text-white cursor-pointer shadow-lg shadow-purple-500/20"
                  >
                    {editLoading ? 'Saving...' : 'Save User Details'}
                  </button>
                </div>
              </form>
            </motion.div>
          </div>
        )}
      </AnimatePresence>
    </div>
  );
}
