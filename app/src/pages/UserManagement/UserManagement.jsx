import { useCallback, useEffect, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import TopBar from '../../layout/TopBar'
import { authFetch } from '../../auth/api'
import { useAuth } from '../../auth/AuthContext'
import { api } from '../AdsBData/app/lib/api'
import { useFlight } from '../AdsBData/app/context/FlightContext'
import { dateDaysAgoIST, todayIST } from '../../lib/platformDateHelpers'
import { getPasswordError, PASSWORD_MAX_LENGTH } from '../../lib/passwordValidator'
import AccessibleModal from '../../components/ui/AccessibleModal'
import ConfirmAction from '../../components/ui/ConfirmAction'
import DateInput from '../../components/DateInput'
import { formatDate as formatDay, formatDateTime } from '../../lib/dateFormat'

const EMPTY_FORM = { username: '', full_name: '', email: '', phone: '', password: '', role: 'user' }

function formatDate(iso) {
  if (!iso) return '—'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return '—'
  return formatDateTime(d)
}

function formatDuration(seconds, loginAt, logoutAt) {
  let diffSec = seconds
  if ((!diffSec || diffSec <= 0) && loginAt && !logoutAt) {
    diffSec = Math.floor((Date.now() - new Date(loginAt).getTime()) / 1000)
  }
  if (!diffSec || diffSec <= 0) return 'Active / In progress'
  const hrs = Math.floor(diffSec / 3600)
  const mins = Math.floor((diffSec % 3600) / 60)
  const secs = diffSec % 60
  const parts = []
  if (hrs > 0) parts.push(`${hrs}h`)
  if (mins > 0) parts.push(`${mins}m`)
  if (secs > 0 || parts.length === 0) parts.push(`${secs}s`)
  return logoutAt ? parts.join(' ') : `Active (${parts.join(' ')})`
}

export default function UserManagement() {
  const navigate = useNavigate();
  const { selectFlight } = useFlight();
  const { user: currentUser } = useAuth();
  const [activeTab, setActiveTab] = useState('accounts');

  const handleLogClick = useCallback((item) => {
    if (!item || !item.raw) return;
    const hex = item.raw.hex || item.raw.callsign;
    if (!hex) return;
    navigate('/');
    setTimeout(() => {
      selectFlight(hex, item.raw);
    }, 150);
  }, [navigate, selectFlight]);

  const [users, setUsers] = useState([])
  const [changeRequests, setChangeRequests] = useState([])
  const [auditLogs, setAuditLogs] = useState([])

  const [form, setForm] = useState(EMPTY_FORM)
  const [loading, setLoading] = useState(true)
  const [submitting, setSubmitting] = useState(false)
  const [busyId, setBusyId] = useState(null)
  const [error, setError] = useState('')
  const [success, setSuccess] = useState('')
  const [resetTarget, setResetTarget] = useState(null)
  const [resetPassword, setResetPassword] = useState('')
  const [resetConfirm, setResetConfirm] = useState('')
  const [resetError, setResetError] = useState('')
  const [resetSaving, setResetSaving] = useState(false)
  const [emailTarget, setEmailTarget] = useState(null)
  const [editEmail, setEditEmail] = useState('')
  const [accountSearch, setAccountSearch] = useState('')
  const [accountSort, setAccountSort] = useState('username')
  const [accountPage, setAccountPage] = useState(0)
  const [approvalSearch, setApprovalSearch] = useState('')
  const [approvalStatus, setApprovalStatus] = useState('pending')
  const [confirmAction, setConfirmAction] = useState(null)
  const [confirmBusy, setConfirmBusy] = useState(false)

  const loadUsers = useCallback(async () => {
    setLoading(true)
    try {
      const data = await authFetch('/api/users')
      setUsers(data.users || [])
      setError('')
    } catch (err) {
      setError(err.message)
    } finally {
      setLoading(false)
    }
  }, [])

  const loadChangeRequests = useCallback(async () => {
    try {
      const data = await authFetch('/api/admin/change-requests')
      setChangeRequests(data.requests || [])
    } catch (err) {
      console.error(err)
    }
  }, [])

  const loadAuditLogs = useCallback(async () => {
    try {
      const data = await authFetch('/api/admin/audit-logs')
      setAuditLogs(data.logs || [])
    } catch (err) {
      console.error(err)
    }
  }, [])

  const [flightSubTab, setFlightSubTab] = useState('rules')
  const [flightAlertUsers, setFlightAlertUsers] = useState([])
  const [flightRecipients, setFlightRecipients] = useState([])
  const [flightHistoryLogs, setFlightHistoryLogs] = useState([])
  const [recName, setRecName] = useState('')
  const [recEmail, setRecEmail] = useState('')
  const [recPhone, setRecPhone] = useState('')
  const [recSaving, setRecSaving] = useState(false)

  // Admin Unified Security Logs State
  const [adminUnifiedLogs, setAdminUnifiedLogs] = useState([])
  const [logCategory, setLogCategory] = useState('all')
  const [logStatusFilter, setLogStatusFilter] = useState('all')
  const [logSeverityFilter, setLogSeverityFilter] = useState('all')
  const [logStartDate, setLogStartDate] = useState('')
  const [logEndDate, setLogEndDate] = useState('')
  const [logSearchQuery, setLogSearchQuery] = useState('')
  const [logLoading, setLogLoading] = useState(false)

  const fetchAdminUnifiedLogs = useCallback(async (overrideStart = logStartDate, overrideEnd = logEndDate, overrideStatus = logStatusFilter, overrideSev = logSeverityFilter) => {
    setLogLoading(true)
    try {
      const [dispatches, notifs] = await Promise.all([
        api.admin.getAllAlertHistory({
          status: overrideStatus,
          startDate: overrideStart,
          endDate: overrideEnd,
        }).catch(() => []),
        api.notifications.getHistory({
          severity: overrideSev,
          startDate: overrideStart,
          endDate: overrideEnd,
        }).catch(() => []),
      ])

      const formattedDispatches = (dispatches || []).map(d => ({
        id: `dispatch_${d.id}`,
        timestamp: d.sent_at,
        category: 'dispatch',
        title: `Code ${d.alert_code} Alert (${(d.channel || '').toUpperCase()})`,
        recipient: `${d.full_name || 'User'} (${d.email || d.recipient_address || '—'})`,
        details: d.subject || d.message,
        status: d.status,
        severity: null,
        raw: d,
      }))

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
      )

      setAdminUnifiedLogs(combined)
    } catch {
      setAdminUnifiedLogs([])
    } finally {
      setLogLoading(false)
    }
  }, [logStartDate, logEndDate, logStatusFilter, logSeverityFilter])

  const loadFlightData = useCallback(async () => {
    try {
      const [uData, rData, hData] = await Promise.all([
        authFetch('/api/adsb/api/admin/alert-users').catch(() => []),
        authFetch('/api/adsb/api/alert-recipients').catch(() => []),
        authFetch('/api/adsb/api/admin/alert-history').catch(() => []),
      ])
      setFlightAlertUsers(uData || [])
      setFlightRecipients(rData || [])
      setFlightHistoryLogs(hData || [])
    } catch (err) {
      console.error(err)
    }
  }, [])

  useEffect(() => {
    loadUsers()
    loadChangeRequests()
    loadAuditLogs()
    loadFlightData()
    fetchAdminUnifiedLogs()
  }, [loadUsers, loadChangeRequests, loadAuditLogs, loadFlightData, fetchAdminUnifiedLogs])

  useEffect(() => {
    if (!success) return undefined
    const t = setTimeout(() => setSuccess(''), 4000)
    return () => clearTimeout(t)
  }, [success])

  const setField = (name) => (e) => setForm(prev => ({ ...prev, [name]: e.target.value }))

  const handleCreate = async (e) => {
    e.preventDefault()
    if (submitting) return
    setError('')
    setSuccess('')
    setSubmitting(true)
    try {
      const created = await authFetch('/api/users', {
        method: 'POST',
        body: JSON.stringify({
          username: form.username.trim(),
          full_name: form.full_name.trim(),
          email: form.email.trim(),
          phone: (form.phone || '').trim(),
          password: form.password,
          role: form.role,
        }),
      })
      setForm(EMPTY_FORM)
      setSuccess(`User "${created.username}" created with role ${created.role}.`)
      await loadUsers()
    } catch (err) {
      setError(err.message)
    } finally {
      setSubmitting(false)
    }
  }

  const handleToggleUserAlerts = async (userId, enable) => {
    setError('')
    try {
      await authFetch('/api/adsb/api/admin/alert-users/toggle', {
        method: 'POST',
        body: JSON.stringify({ user_id: userId, enable }),
      })

      const fu = flightAlertUsers.find(u => u.user_id === userId)
      const matchingReq = changeRequests.find(r => r.request_type === 'adsb_alerts' && (r.user_id === userId || (fu && r.email === fu.email)))
      if (matchingReq) {
        await authFetch(`/api/admin/change-requests/${matchingReq.id}/toggle`, {
          method: 'POST',
          body: JSON.stringify({ enable }),
        }).catch(() => {})
      }

      setSuccess(`Alerts ${enable ? 'ENABLED' : 'DISABLED/STOPPED'} for user.`)
      await loadFlightData()
      await loadChangeRequests()
    } catch (err) {
      setError(err.message || 'Failed toggling user alerts.')
    }
  }

  const rowAction = async (id, run, successMessage) => {
    setError('')
    setSuccess('')
    setBusyId(id)
    try {
      await run()
      setSuccess(successMessage)
      await loadUsers()
    } catch (err) {
      setError(err.message)
    } finally {
      setBusyId(null)
    }
  }

  const patchUser = (target, body, message) =>
    rowAction(
      target.id,
      () => authFetch(`/api/users/${target.id}`, { method: 'PATCH', body: JSON.stringify(body) }),
      message,
    )

  const handleEditEmail = (target) => {
    setEmailTarget(target)
    setEditEmail(target.email || '')
  }

  const submitEmailUpdate = async event => {
    event.preventDefault()
    const trimmed = editEmail.trim()
    if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(trimmed)) return
    await patchUser(emailTarget, { email: trimmed }, `Email updated for "${emailTarget.username}".`)
    setEmailTarget(null)
  }

  const handleResetPassword = (target) => {
    setResetTarget(target)
    setResetPassword('')
    setResetConfirm('')
    setResetError('')
  }

  const submitAdminPasswordReset = async (event) => {
    event.preventDefault()
    const policyError = getPasswordError(resetPassword)
    if (policyError) { setResetError(policyError); return }
    if (resetPassword !== resetConfirm) { setResetError('Passwords do not match.'); return }
    setResetSaving(true)
    try {
      await authFetch(`/api/users/${resetTarget.id}/password`, {
        method: 'POST', body: JSON.stringify({ new_password: resetPassword }),
      })
      setSuccess(`Password reset for "${resetTarget.username}".`)
      setResetTarget(null)
      setResetPassword('')
      setResetConfirm('')
    } catch (err) { setResetError(err.message || 'Password reset failed.') }
    finally { setResetSaving(false) }
  }

  const handleDelete = (target) => {
    setConfirmAction({
      title: 'Deactivate user?',
      message: `Deactivate user "${target.username}"? The user will be moved to the Deactivated Users list.`,
      confirmLabel: 'Deactivate',
      run: () => patchUser(target, { is_active: false }, `User "${target.username}" deactivated and moved to Deactivated Users list.`),
    })
  }

  const handlePermanentDelete = (target) => {
    setConfirmAction({
      title: 'Permanently delete user?',
      message: `Permanently delete user "${target.username}"? This action cannot be undone.`,
      confirmLabel: 'Delete permanently',
      danger: true,
      run: () => rowAction(
        target.id,
        () => authFetch(`/api/users/${target.id}`, { method: 'DELETE' }),
        `User "${target.username}" permanently deleted.`,
      ),
    })
  }

  const handleApproveRequest = async (reqId) => {
    setError('')
    try {
      await authFetch(`/api/admin/change-requests/${reqId}/approve`, { method: 'POST' })
      setSuccess(`Request #${reqId} approved successfully.`)
      await loadChangeRequests()
      await loadUsers()
      await loadFlightData()
    } catch (err) {
      setError(err.message)
    }
  }

  const handleRejectRequest = async (reqId) => {
    setError('')
    try {
      await authFetch(`/api/admin/change-requests/${reqId}/reject`, { method: 'POST' })
      setSuccess(`Request #${reqId} rejected.`)
      await loadChangeRequests()
      await loadFlightData()
    } catch (err) {
      setError(err.message)
    }
  }

  const handleAddRecipient = async (e) => {
    e.preventDefault()
    if (!recName.trim() || (!recEmail.trim() && !recPhone.trim())) {
      setError('Contact Name and Email or Phone is required.')
      return
    }
    setRecSaving(true)
    setError('')
    try {
      await authFetch('/api/adsb/api/alert-recipients', {
        method: 'POST',
        body: JSON.stringify({ name: recName.trim(), email: recEmail.trim(), phone: recPhone.trim() }),
      })
      setRecName('')
      setRecEmail('')
      setRecPhone('')
      setSuccess('External notification recipient added successfully.')
      await loadFlightData()
    } catch (err) {
      setError(err.message || 'Failed adding recipient.')
    } finally {
      setRecSaving(false)
    }
  }

  const handleDeleteRecipient = async (recId) => {
    setConfirmAction({
      title: 'Delete alert recipient?', message: 'This will remove the recipient from future alerts.',
      confirmLabel: 'Delete recipient', danger: true,
      run: async () => {
        setError('')
        try {
          await authFetch(`/api/adsb/api/alert-recipients/${recId}`, { method: 'DELETE' })
          setSuccess('Recipient deleted.')
          await loadFlightData()
        } catch (err) { setError(err.message) }
      },
    })
  }

  const handleApproveFlightPreferences = async (userId) => {
    setError('')
    try {
      await authFetch('/api/adsb/api/admin/alert-users/approve-preferences', {
        method: 'POST',
        body: JSON.stringify({ user_id: userId }),
      })
      setSuccess('Flight alert preferences approved for user.')
      await loadFlightData()
    } catch (err) {
      setError(err.message)
    }
  }

  const canCreate =
    form.username.trim().length > 0
    && form.email.trim().length > 0
    && (form.phone || '').trim().length > 0
    && !getPasswordError(form.password)
    && !submitting

  const sortedAccounts = users
    .filter(account => `${account.username || ''} ${account.full_name || ''} ${account.email || ''}`.toLowerCase().includes(accountSearch.trim().toLowerCase()))
    .sort((a, b) => String(a[accountSort] || '').localeCompare(String(b[accountSort] || '')))
  const accountPageSize = 25
  const visibleAccounts = sortedAccounts.slice(accountPage * accountPageSize, (accountPage + 1) * accountPageSize)
  const deactivatedAccounts = users
    .filter(account => !account.is_active && `${account.username || ''} ${account.full_name || ''} ${account.email || ''}`.toLowerCase().includes(accountSearch.trim().toLowerCase()))
    .sort((a, b) => String(a[accountSort] || '').localeCompare(String(b[accountSort] || '')))
  const visibleDeactivated = deactivatedAccounts.slice(accountPage * accountPageSize, (accountPage + 1) * accountPageSize)
  const visibleApprovals = changeRequests.filter(request => {
    const query = approvalSearch.trim().toLowerCase()
    return request.request_type !== 'adsb_alerts'
      && (approvalStatus === 'all' || request.status === approvalStatus)
      && `${request.username || ''} ${request.email || ''} ${request.request_type || ''}`.toLowerCase().includes(query)
  })

  return (
    <div className="um-shell">
      <TopBar pageTitle="Admin Panel & User Management" />
      <div className="um-page">
      <div className="um-header">
        <p className="um-subtitle">
          Manage user accounts, approve profile & module permission requests, monitor login activity, and configure flight security controls.
        </p>
        <button className="theme-toggle-btn" onClick={() => { loadUsers(); loadChangeRequests(); loadAuditLogs(); loadFlightData(); }} disabled={loading}>
          <span>{loading ? 'LOADING…' : 'REFRESH'}</span>
        </button>
      </div>

      <div style={{ display: 'flex', gap: '12px', marginBottom: '20px', borderBottom: '1px solid var(--border-dim)' }}>
        <button
          className={`um-btn ${activeTab === 'accounts' ? '' : 'um-btn-secondary'}`}
          style={{ borderRadius: '8px 8px 0 0', borderBottom: activeTab === 'accounts' ? '2px solid var(--blue-electric)' : 'none' }}
          onClick={() => { setAccountPage(0); setActiveTab('accounts') }}
        >
          ACCOUNTS ({users.length})
        </button>
        <button
          className={`um-btn ${activeTab === 'deactivated' ? '' : 'um-btn-secondary'}`}
          style={{ borderRadius: '8px 8px 0 0', borderBottom: activeTab === 'deactivated' ? '2px solid var(--blue-electric)' : 'none' }}
          onClick={() => { setAccountPage(0); setActiveTab('deactivated') }}
        >
          DEACTIVATED USERS ({users.filter(u => !u.is_active).length})
        </button>
        <button
          className={`um-btn ${activeTab === 'approvals' ? '' : 'um-btn-secondary'}`}
          style={{ borderRadius: '8px 8px 0 0', borderBottom: activeTab === 'approvals' ? '2px solid var(--blue-electric)' : 'none' }}
          onClick={() => setActiveTab('approvals')}
        >
          APPROVAL REQUESTS ({changeRequests.filter(r => r.status === 'pending').length} PENDING)
        </button>
        <button
          className={`um-btn ${activeTab === 'audit' ? '' : 'um-btn-secondary'}`}
          style={{ borderRadius: '8px 8px 0 0', borderBottom: activeTab === 'audit' ? '2px solid var(--blue-electric)' : 'none' }}
          onClick={() => setActiveTab('audit')}
        >
          USER ACTIVITY & AUDIT LOGS ({auditLogs.length})
        </button>
      </div>

      {error && <div className="um-alert-error" role="alert">{error}</div>}
      {success && <div className="um-alert-success" role="status">{success}</div>}

      {activeTab === 'accounts' && (
        <>
          <section className="um-panel">
            <h2 className="um-panel-title">ADD USER</h2>
            <form className="um-form" onSubmit={handleCreate}>
              <div className="um-field">
                <label className="um-label" htmlFor="um-username">USERNAME</label>
                <input
                  id="um-username"
                  className="um-input"
                  value={form.username}
                  onChange={setField('username')}
                  placeholder="jdoe"
                  autoComplete="off"
                  disabled={submitting}
                />
              </div>

              <div className="um-field">
                <label className="um-label" htmlFor="um-fullname">FULL NAME</label>
                <input
                  id="um-fullname"
                  className="um-input"
                  value={form.full_name}
                  onChange={setField('full_name')}
                  placeholder="Jane Doe"
                  autoComplete="off"
                  disabled={submitting}
                />
              </div>

              <div className="um-field">
                <label className="um-label" htmlFor="um-email">EMAIL *</label>
                <input
                  id="um-email"
                  className="um-input"
                  type="email"
                  value={form.email}
                  onChange={setField('email')}
                  placeholder="jane@example.com"
                  autoComplete="off"
                  required
                  disabled={submitting}
                />
              </div>

              <div className="um-field">
                <label className="um-label" htmlFor="um-phone">PHONE (+91) *</label>
                <input
                  id="um-phone"
                  className="um-input"
                  type="tel"
                  value={form.phone || ''}
                  onChange={setField('phone')}
                  placeholder="+91-9000000000"
                  pattern="\+91[0-9]{10}"
                  title="Enter Indian mobile number: +91 followed by 10 digits"
                  required
                  disabled={submitting}
                />
              </div>

              <div className="um-field">
                <label className="um-label" htmlFor="um-password">PASSWORD *</label>
                <input
                  id="um-password"
                  className="um-input"
                  type="password"
                  value={form.password}
                  onChange={setField('password')}
                  placeholder="8–128 characters"
                  autoComplete="new-password"
                  disabled={submitting}
                  maxLength={PASSWORD_MAX_LENGTH * 2}
                />
                <small>Password must be 8–128 characters; no character-class rules.</small>
                {form.password && <small aria-live="polite">{getPasswordError(form.password) || 'Password meets the policy.'}</small>}
              </div>

              <div className="um-field um-field-narrow">
                <label className="um-label" htmlFor="um-role">ROLE</label>
                <select
                  id="um-role"
                  className="um-select"
                  value={form.role}
                  onChange={setField('role')}
                  disabled={submitting}
                >
                  <option value="user">user</option>
                  <option value="admin">admin</option>
                </select>
              </div>

              <button className="um-btn" type="submit" disabled={!canCreate}>
                {submitting ? 'CREATING…' : 'CREATE USER'}
              </button>
            </form>
          </section>

          <section className="um-panel">
            <h2 className="um-panel-title">
              ACCOUNTS <span className="um-count">{users.length}</span>
            </h2>
            <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', marginBottom: 12 }}>
              <input className="um-input" style={{ minWidth: 280 }} aria-label="Search accounts" type="search" value={accountSearch} onChange={event => { setAccountSearch(event.target.value); setAccountPage(0) }} placeholder="Search username, name, email" />
              <label className="um-label" style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 0 }}>Sort accounts <select className="um-select" value={accountSort} onChange={event => setAccountSort(event.target.value)}><option value="username">Username</option><option value="full_name">Name</option><option value="email">Email</option></select></label>
            </div>

            {loading && <div className="um-empty">Loading accounts…</div>}

            {!loading && users.length === 0 && (
              <div className="um-empty">No accounts found.</div>
            )}

            {!loading && users.length > 0 && (
              <div className="um-table-scroll">
                <table className="intel-table">
                  <thead>
                    <tr>
                      <th>USERNAME</th>
                      <th>FULL NAME</th>
                      <th>EMAIL</th>
                      <th>ROLE</th>
                      <th>STATUS</th>
                      <th>CREATED</th>
                      <th>ACTIONS</th>
                    </tr>
                  </thead>
                  <tbody>
                    {visibleAccounts.map(u => {
                      const isSelf = currentUser && u.id === currentUser.id
                      const busy = busyId === u.id
                      return (
                        <tr key={u.id}>
                          <td className="um-cell-mono">{u.username}{isSelf && <span className="um-you">you</span>}</td>
                          <td>{u.full_name || '—'}</td>
                          <td>{u.email || '—'}</td>
                          <td>
                            <span className={`badge ${u.role === 'admin' ? 'badge-blue' : 'badge-cyan'}`}>
                              {u.role}
                            </span>
                          </td>
                          <td>
                            <span className={`badge ${u.is_active ? 'badge-green' : 'badge-red'}`}>
                              {u.is_active ? 'active' : 'disabled'}
                            </span>
                          </td>
                          <td className="um-cell-mono">{formatDate(u.created_at)}</td>
                          <td>
                            <div className="um-actions">
                              <button
                                className="um-btn-sm"
                                disabled={busy || isSelf}
                                onClick={() => patchUser(
                                  u,
                                  { role: u.role === 'admin' ? 'user' : 'admin' },
                                  `"${u.username}" is now ${u.role === 'admin' ? 'a user' : 'an admin'}.`,
                                )}
                              >
                                {u.role === 'admin' ? 'MAKE USER' : 'MAKE ADMIN'}
                              </button>
                              <button
                                className="um-btn-sm"
                                disabled={busy || isSelf}
                                onClick={() => patchUser(
                                  u,
                                  { is_active: !u.is_active },
                                  `"${u.username}" ${u.is_active ? 'disabled' : 'enabled'}.`,
                                )}
                              >
                                {u.is_active ? 'DISABLE' : 'ENABLE'}
                              </button>
                              <button
                                className="um-btn-sm"
                                disabled={busy}
                                onClick={() => handleEditEmail(u)}
                              >
                                EDIT EMAIL
                              </button>
                              <button
                                className="um-btn-sm"
                                disabled={busy}
                                onClick={() => handleResetPassword(u)}
                              >
                                RESET PW
                              </button>
                              <button
                                className="um-btn-sm um-btn-danger"
                                disabled={busy || isSelf}
                                onClick={() => handleDelete(u)}
                              >
                                DELETE
                              </button>
                            </div>
                          </td>
                        </tr>
                      )
                    })}
                  </tbody>
                </table>
                <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'center', gap: 12, padding: 12 }}>
                  <button type="button" className="um-btn-sm" disabled={accountPage === 0} onClick={() => setAccountPage(page => Math.max(0, page - 1))}>Previous</button>
                  <span>Page {accountPage + 1} · {sortedAccounts.length} matching accounts</span>
                  <button type="button" className="um-btn-sm" disabled={(accountPage + 1) * accountPageSize >= sortedAccounts.length} onClick={() => setAccountPage(page => page + 1)}>Next</button>
                </div>
              </div>
            )}
          </section>
        </>
      )}


      {activeTab === 'deactivated' && (
        <section className="um-panel">
          <h2 className="um-panel-title">
            DEACTIVATED / DISMISSED USERS <span className="um-count">{users.filter(u => !u.is_active).length}</span>
          </h2>
          <div style={{ display: 'flex', gap: 8, marginBottom: 12 }}>
            <input aria-label="Search deactivated accounts" type="search" value={accountSearch} onChange={event => { setAccountSearch(event.target.value); setAccountPage(0) }} placeholder="Search username, name, email" />
            <label>Sort <select value={accountSort} onChange={event => setAccountSort(event.target.value)}><option value="username">Username</option><option value="full_name">Name</option><option value="email">Email</option></select></label>
            <span>{deactivatedAccounts.length} matching accounts</span>
          </div>

          {loading && <div className="um-empty">Loading accounts…</div>}

          {!loading && users.filter(u => !u.is_active).length === 0 && (
            <div className="um-empty">No deactivated or dismissed users found.</div>
          )}

          {!loading && users.filter(u => !u.is_active).length > 0 && (
            <div className="um-table-scroll">
              <table className="intel-table">
                <thead>
                  <tr>
                    <th>USERNAME</th>
                    <th>FULL NAME</th>
                    <th>EMAIL</th>
                    <th>ROLE</th>
                    <th>STATUS</th>
                    <th>CREATED</th>
                    <th>ACTIONS</th>
                  </tr>
                </thead>
                <tbody>
                  {visibleDeactivated.map(u => {
                    const busy = busyId === u.id
                    return (
                      <tr key={u.id}>
                        <td className="um-cell-mono">{u.username}</td>
                        <td>{u.full_name || '—'}</td>
                        <td>{u.email || '—'}</td>
                        <td>
                          <span className={`badge ${u.role === 'admin' ? 'badge-blue' : 'badge-cyan'}`}>
                            {u.role}
                          </span>
                        </td>
                        <td>
                          <span className="badge badge-red">deactivated</span>
                        </td>
                        <td className="um-cell-mono">{formatDate(u.created_at)}</td>
                        <td>
                          <div className="um-actions">
                            <button
                              className="um-btn-sm"
                              style={{ background: 'var(--green-ok)', color: '#fff' }}
                              disabled={busy}
                              onClick={() => patchUser(u, { is_active: true }, `User "${u.username}" reactivated.`)}
                            >
                              REACTIVATE USER
                            </button>
                            <button
                              className="um-btn-sm um-btn-danger"
                              disabled={busy}
                              onClick={() => handlePermanentDelete(u)}
                            >
                              PERMANENTLY DELETE
                            </button>
                          </div>
                        </td>
                      </tr>
                    )
                  })}
                </tbody>
              </table>
              <div style={{ display: 'flex', justifyContent: 'center', gap: 12, padding: 12 }}>
                <button type="button" className="um-btn-sm" disabled={accountPage === 0} onClick={() => setAccountPage(page => Math.max(0, page - 1))}>Previous</button>
                <span>Page {accountPage + 1}</span>
                <button type="button" className="um-btn-sm" disabled={(accountPage + 1) * accountPageSize >= deactivatedAccounts.length} onClick={() => setAccountPage(page => page + 1)}>Next</button>
              </div>
            </div>
          )}
        </section>
      )}

      {activeTab === 'approvals' && (
        <section className="um-panel">
          <h2 className="um-panel-title">APPROVAL REQUESTS MANAGEMENT</h2>
          <div style={{ display: 'flex', gap: 8, marginBottom: 12 }}>
            <input aria-label="Search approval requests" type="search" value={approvalSearch} onChange={event => setApprovalSearch(event.target.value)} placeholder="Search user or request type" />
            <label>Status <select value={approvalStatus} onChange={event => setApprovalStatus(event.target.value)}><option value="pending">Pending</option><option value="approved">Approved</option><option value="rejected">Rejected</option><option value="all">All statuses</option></select></label>
          </div>
          {visibleApprovals.length === 0 ? (
            <div className="um-empty">No pending profile or module approval requests.</div>
          ) : (
            <div className="um-table-scroll">
              <table className="intel-table">
                <thead>
                  <tr>
                    <th>REQ ID</th>
                    <th>USER</th>
                    <th>TYPE</th>
                    <th>REQUESTED DETAILS</th>
                    <th>STATUS</th>
                    <th>SUBMITTED</th>
                    <th>ACTIONS</th>
                  </tr>
                </thead>
                <tbody>
                  {visibleApprovals.map((req) => (
                    <tr key={req.id}>
                      <td className="um-cell-mono">#{req.id}</td>
                      <td>
                        <strong>{req.username}</strong>
                        <div style={{ fontSize: '11px', color: 'var(--text-muted)' }}>{req.email}</div>
                      </td>
                      <td>
                        <span className={`badge ${req.request_type === 'profile_update' ? 'badge-blue' : 'badge-cyan'}`}>
                          {req.request_type === 'profile_update' ? 'PROFILE UPDATE' : 'MODULE ACCESS'}
                        </span>
                      </td>
                      <td>
                        <pre style={{ margin: 0, fontSize: '11px', whiteSpace: 'pre-wrap', color: 'var(--text-primary)' }}>
                          {JSON.stringify(req.payload, null, 2)}
                        </pre>
                      </td>
                      <td>
                        <span
                          className={`badge ${
                            req.status === 'approved'
                              ? 'badge-green'
                              : req.status === 'pending'
                              ? 'badge-yellow'
                              : 'badge-red'
                          }`}
                        >
                          {req.status.toUpperCase()}
                        </span>
                      </td>
                      <td className="um-cell-mono">{formatDate(req.created_at)}</td>
                      <td>
                        {req.status === 'pending' ? (
                          <div className="um-actions">
                            <button
                              className="um-btn-sm"
                              style={{ background: 'var(--green-ok)', color: '#fff' }}
                              onClick={() => handleApproveRequest(req.id)}
                            >
                              APPROVE
                            </button>
                            <button
                              className="um-btn-sm um-btn-danger"
                              onClick={() => handleRejectRequest(req.id)}
                            >
                              REJECT
                            </button>
                          </div>
                        ) : (
                          <span style={{ fontSize: '12px', color: 'var(--text-muted)' }}>PROCESSED</span>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>
      )}

      {activeTab === 'audit' && (
        <section className="um-panel">
          <h2 className="um-panel-title">USER ACTIVITY & LOGIN TIMINGS AUDIT LOGS</h2>
          {auditLogs.length === 0 ? (
            <div className="um-empty">No activity logs recorded yet.</div>
          ) : (
            <div className="um-table-scroll">
              <table className="intel-table">
                <thead>
                  <tr>
                    <th>LOG ID</th>
                    <th>USER / ROLE</th>
                    <th>ACCOUNT CREATED</th>
                    <th>LOGIN TIME</th>
                    <th>LOGOUT TIME</th>
                    <th>SESSION DURATION</th>
                  </tr>
                </thead>
                <tbody>
                  {auditLogs.map((log) => (
                    <tr key={log.id}>
                      <td className="um-cell-mono">#{log.id}</td>
                      <td>
                        <strong>{log.username}</strong> ({log.full_name || 'N/A'})
                        <div>
                          <span className={`badge ${log.role === 'admin' ? 'badge-blue' : 'badge-cyan'}`}>
                            {log.role}
                          </span>
                        </div>
                      </td>
                      <td className="um-cell-mono">{formatDate(log.account_created_at)}</td>
                      <td className="um-cell-mono" style={{ color: 'var(--green-ok)' }}>{formatDate(log.login_at)}</td>
                      <td className="um-cell-mono" style={{ color: log.logout_at ? 'var(--text-muted)' : 'var(--amber)' }}>
                        {log.logout_at ? formatDate(log.logout_at) : 'Active Session'}
                      </td>
                      <td className="um-cell-mono" style={{ fontWeight: '700', color: log.logout_at ? 'var(--blue-electric)' : 'var(--amber)' }}>
                        {formatDuration(log.session_duration_seconds, log.login_at, log.logout_at)}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>
      )}

      {activeTab === 'flight_controls' && (
        <section className="um-panel">
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '16px' }}>
            <h2 className="um-panel-title" style={{ margin: 0 }}>ADS-B FLIGHT SECURITY & SYSTEM CONTROLS</h2>
            <div style={{ display: 'flex', gap: '8px' }}>
              <button
                className={`um-btn-sm ${flightSubTab === 'rules' ? '' : 'um-btn-secondary'}`}
                onClick={() => setFlightSubTab('rules')}
              >
                ALERT RULES & CLEARANCE ({flightAlertUsers.length})
              </button>
              <button
                className={`um-btn-sm ${flightSubTab === 'recipients' ? '' : 'um-btn-secondary'}`}
                onClick={() => setFlightSubTab('recipients')}
              >
                EXTERNAL CONTACTS / RECIPIENTS ({flightRecipients.length})
              </button>
              <button
                className={`um-btn-sm ${flightSubTab === 'logs' ? '' : 'um-btn-secondary'}`}
                onClick={() => setFlightSubTab('logs')}
              >
                SECURITY ALERTS LOG ({flightHistoryLogs.length})
              </button>
            </div>
          </div>

          {flightSubTab === 'rules' && (
            <div>
              <p style={{ fontSize: '13px', color: 'var(--text-muted)', marginBottom: '16px' }}>
                Manage custom ADS-B tactical alert clearance rules, toggle alert status anytime to enable or stop alerts per user, and review pending approval requests.
              </p>

              <div className="um-table-scroll">
                <table className="intel-table">
                  <thead>
                    <tr>
                      <th>USER ID</th>
                      <th>USER</th>
                      <th>ROLE</th>
                      <th>APPROVED ALERT RULES</th>
                      <th>EMAIL NOTIFY</th>
                      <th>SMS NOTIFY</th>
                      <th>ADMIN ALERT CONTROL</th>
                      <th>STATUS</th>
                      <th>ACTIONS</th>
                    </tr>
                  </thead>
                  <tbody>
                    {flightAlertUsers.length === 0 ? (
                      <tr><td colSpan="9" style={{ textAlign: 'center', color: 'var(--text-muted)' }}>No users configured for alert rules.</td></tr>
                    ) : (
                      flightAlertUsers.map((fu) => {
                        const sel = fu.selected_alerts || []
                        const req = fu.requested_alerts || []
                        const hasPendingReq = req && req.length > 0
                        const emailApproved = fu.email_alerts_approved !== false
                        const smsApproved = fu.sms_alerts_approved === true
                        const isAlertsActive = emailApproved || smsApproved
                        const matchingReq = changeRequests.find(r => r.request_type === 'adsb_alerts' && (r.user_id === fu.user_id || r.email === fu.email))
                        const reqId = matchingReq ? matchingReq.id : fu.user_id

                        return (
                          <tr key={fu.user_id}>
                            <td className="um-cell-mono">#{reqId}</td>
                            <td>
                              <strong>{fu.full_name || fu.email}</strong>
                              <div style={{ fontSize: '11px', color: 'var(--text-muted)' }}>{fu.email}</div>
                            </td>
                            <td>
                              <span className={`badge ${fu.role === 'admin' ? 'badge-blue' : 'badge-cyan'}`}>
                                {fu.role || 'user'}
                              </span>
                            </td>
                            <td>
                              <div style={{ display: 'flex', gap: '4px', flexWrap: 'wrap' }}>
                                {sel.map(code => (
                                  <span key={code} className="badge badge-green">
                                    Rule #{code}
                                  </span>
                                ))}
                                {hasPendingReq && req.map(code => (
                                  <span key={code} className="badge badge-yellow">
                                    Req #{code}
                                  </span>
                                ))}
                              </div>
                            </td>
                            <td>
                              <span className={`badge ${emailApproved ? 'badge-green' : 'badge-red'}`}>
                                {emailApproved ? 'ON' : 'OFF'}
                              </span>
                            </td>
                            <td>
                              <span className={`badge ${smsApproved ? 'badge-green' : 'badge-red'}`}>
                                {smsApproved ? 'ON' : 'OFF'}
                              </span>
                            </td>
                            <td>
                              {isAlertsActive ? (
                                <button
                                  className="um-btn-sm um-btn-danger"
                                  style={{ fontWeight: 600 }}
                                  onClick={() => handleToggleUserAlerts(fu.user_id, false)}
                                >
                                  🛑 STOP / DISABLE ALERTS
                                </button>
                              ) : (
                                <button
                                  className="um-btn-sm"
                                  style={{ background: 'var(--green-ok)', color: '#fff', fontWeight: 600 }}
                                  onClick={() => handleToggleUserAlerts(fu.user_id, true)}
                                >
                                  ⚡ ENABLE ALERTS
                                </button>
                              )}
                            </td>
                            <td>
                              {hasPendingReq ? (
                                <span className="badge badge-yellow">PENDING REQUEST</span>
                              ) : isAlertsActive ? (
                                <span className="badge badge-green">APPROVED / ACTIVE</span>
                              ) : (
                                <span className="badge badge-red">DISABLED / STOPPED</span>
                              )}
                            </td>
                            <td>
                              <div className="um-actions">
                                {hasPendingReq && (
                                  <button
                                    className="um-btn-sm"
                                    style={{ background: 'var(--green-ok)', color: '#fff' }}
                                    onClick={() => handleApproveFlightPreferences(fu.user_id)}
                                  >
                                    APPROVE
                                  </button>
                                )}
                                {matchingReq && matchingReq.status === 'pending' && (
                                  <button
                                    className="um-btn-sm"
                                    style={{ background: 'var(--green-ok)', color: '#fff' }}
                                    onClick={() => handleApproveRequest(matchingReq.id)}
                                  >
                                    APPROVE REQ
                                  </button>
                                )}
                                <button
                                  className={`um-btn-sm ${isAlertsActive ? 'um-btn-danger' : ''}`}
                                  style={!isAlertsActive ? { background: 'var(--green-ok)', color: '#fff' } : {}}
                                  onClick={() => handleToggleUserAlerts(fu.user_id, !isAlertsActive)}
                                >
                                  {isAlertsActive ? 'DISABLE' : 'ENABLE'}
                                </button>
                              </div>
                            </td>
                          </tr>
                        )
                      })
                    )}
                  </tbody>
                </table>
              </div>
            </div>
          )}

          {flightSubTab === 'recipients' && (
            <div>
              <p style={{ fontSize: '13px', color: 'var(--text-muted)', marginBottom: '16px' }}>
                External notification recipients (not platform accounts) who receive ADS-B security alert emails and SMS messages.
              </p>

              <form className="um-form" onSubmit={handleAddRecipient} style={{ marginBottom: '20px' }}>
                <div className="um-field">
                  <label className="um-label" htmlFor="rec-name">NAME</label>
                  <input
                    id="rec-name"
                    className="um-input"
                    value={recName}
                    onChange={e => setRecName(e.target.value)}
                    placeholder="Ops Desk"
                    autoComplete="off"
                    disabled={recSaving}
                  />
                </div>
                <div className="um-field">
                  <label className="um-label" htmlFor="rec-email">EMAIL</label>
                  <input
                    id="rec-email"
                    className="um-input"
                    type="email"
                    value={recEmail}
                    onChange={e => setRecEmail(e.target.value)}
                    placeholder="ops@example.com"
                    autoComplete="off"
                    disabled={recSaving}
                  />
                </div>
                <div className="um-field">
                  <label className="um-label" htmlFor="rec-phone">PHONE</label>
                  <input
                    id="rec-phone"
                    className="um-input"
                    type="tel"
                    value={recPhone}
                    onChange={e => setRecPhone(e.target.value)}
                    placeholder="+91-9000000000"
                    autoComplete="off"
                    disabled={recSaving}
                  />
                </div>
                <button
                  className="um-btn"
                  type="submit"
                  disabled={recSaving || !recName.trim() || (!recEmail.trim() && !recPhone.trim())}
                >
                  {recSaving ? 'ADDING…' : 'ADD RECIPIENT'}
                </button>
              </form>

              <div className="um-table-scroll">
                <table className="intel-table">
                  <thead>
                    <tr>
                      <th>NAME</th>
                      <th>EMAIL</th>
                      <th>PHONE</th>
                      <th>ACTIONS</th>
                    </tr>
                  </thead>
                  <tbody>
                    {flightRecipients.length === 0 ? (
                      <tr><td colSpan="4" style={{ textAlign: 'center', color: 'var(--text-muted)' }}>No external recipients configured.</td></tr>
                    ) : (
                      flightRecipients.map((rec) => (
                        <tr key={rec.id}>
                          <td>{rec.name || '—'}</td>
                          <td>{rec.email || '—'}</td>
                          <td className="um-cell-mono">{rec.phone || '—'}</td>
                          <td>
                            <button
                              className="um-btn-sm um-btn-danger"
                              onClick={() => handleDeleteRecipient(rec.id)}
                            >
                              DELETE
                            </button>
                          </td>
                        </tr>
                      ))
                    )}
                  </tbody>
                </table>
              </div>
            </div>
          )}

          {flightSubTab === 'logs' && (() => {
            const filteredRows = adminUnifiedLogs.filter(item => {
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
              <div style={{ background: 'var(--bg-void)', border: '1px solid var(--border-dim)', padding: '16px', borderRadius: '12px' }}>
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '16px', flexWrap: 'wrap', gap: '12px' }}>
                  <div>
                    <h3 style={{ margin: 0, fontSize: '13px', fontWeight: '800', color: 'var(--text-primary)', letterSpacing: '0.5px', textTransform: 'uppercase', display: 'flex', alignItems: 'center', gap: '8px' }}>
                      <span>📜 CONSOLIDATED SECURITY ALERTS & THREAT NOTIFICATIONS LOG</span>
                      <span style={{ fontSize: '11px', background: 'rgba(168, 85, 247, 0.2)', border: '1px solid rgba(168, 85, 247, 0.4)', color: 'var(--purple)', padding: '2px 8px', borderRadius: '12px' }}>
                        {filteredRows.length} TOTAL LOG RECORDS {!logStartDate && !logEndDate ? '(ALL HISTORY)' : (logStartDate === logEndDate ? '(TODAY)' : `(${formatDay(logStartDate)} to ${formatDay(logEndDate)})`)}
                      </span>
                    </h3>
                    <p style={{ margin: '4px 0 0 0', fontSize: '11px', color: 'var(--text-muted)' }}>
                      Global audit trail combining all email/SMS security dispatches and threat notifications with date picker and search filters.
                    </p>
                  </div>

                  <div style={{ display: 'flex', gap: '6px', background: 'var(--bg-void)', padding: '4px', border: '1px solid var(--border-dim)', borderRadius: '8px', fontSize: '11px' }}>
                    <button
                      type="button"
                      onClick={() => {
                        const today = todayIST();
                        setLogStartDate(today);
                        setLogEndDate(today);
                        fetchAdminUnifiedLogs(today, today);
                      }}
                      className="um-btn-sm"
                      style={{ padding: '4px 10px', fontSize: '11px', background: logStartDate === todayIST() && logEndDate === todayIST() ? 'var(--purple)' : 'var(--bg-panel)' }}
                    >
                      Today
                    </button>
                    <button
                      type="button"
                      onClick={() => {
                        const end = todayIST();
                        const start = dateDaysAgoIST(7);
                        setLogStartDate(start);
                        setLogEndDate(end);
                        fetchAdminUnifiedLogs(start, end);
                      }}
                      className="um-btn-sm"
                      style={{ padding: '4px 10px', fontSize: '11px', background: logStartDate && logEndDate && logStartDate !== logEndDate ? 'var(--purple)' : 'var(--bg-panel)' }}
                    >
                      Last 7 Days
                    </button>
                    <button
                      type="button"
                      onClick={() => {
                        setLogStartDate('');
                        setLogEndDate('');
                        fetchAdminUnifiedLogs('', '');
                      }}
                      className="um-btn-sm"
                      style={{ padding: '4px 10px', fontSize: '11px', background: !logStartDate && !logEndDate ? 'var(--purple)' : 'var(--bg-panel)' }}
                    >
                      All Time
                    </button>
                  </div>
                </div>

                {/* Filter Bar */}
                <div style={{ background: 'var(--bg-panel)', border: '1px solid var(--border-dim)', padding: '16px', borderRadius: '10px', marginBottom: '16px', display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(140px, 1fr))', gap: '12px', alignItems: 'end' }}>
                  <div>
                    <label className="um-label">LOG TYPE</label>
                    <select
                      value={logCategory}
                      onChange={e => {
                        const val = e.target.value;
                        setLogCategory(val);
                        if (val === 'dispatches') setLogSeverityFilter('all');
                        if (val === 'notifications') setLogStatusFilter('all');
                      }}
                      className="um-input"
                      style={{ width: '100%', padding: '6px 10px', fontSize: '12px' }}
                    >
                      <option value="all">All Security & Threat Logs</option>
                      <option value="dispatches">Email & SMS Dispatches</option>
                      <option value="notifications">Threat Anomaly Alerts</option>
                    </select>
                  </div>

                  <div>
                    <label className="um-label">START DATE</label>
                    <DateInput
                      type="date"
                      value={logStartDate}
                      max={todayIST()}
                      onChange={e => setLogStartDate(e.target.value)}
                      className="um-input"
                      style={{ width: '100%', padding: '6px 10px', fontSize: '12px' }}
                    />
                  </div>

                  <div>
                    <label className="um-label">END DATE</label>
                    <DateInput
                      type="date"
                      value={logEndDate}
                      max={todayIST()}
                      onChange={e => setLogEndDate(e.target.value)}
                      className="um-input"
                      style={{ width: '100%', padding: '6px 10px', fontSize: '12px' }}
                    />
                  </div>

                  <div>
                    <label className="um-label">DISPATCH STATUS</label>
                    <select
                      value={logStatusFilter}
                      onChange={e => setLogStatusFilter(e.target.value)}
                      disabled={logCategory === 'notifications'}
                      className="um-input"
                      style={{ width: '100%', padding: '6px 10px', fontSize: '12px', opacity: logCategory === 'notifications' ? 0.4 : 1 }}
                    >
                      <option value="all">All Statuses</option>
                      <option value="sent">SUCCESS (SENT)</option>
                      <option value="failed">FAILED (ERROR)</option>
                      <option value="pending">PENDING / SKIPPED</option>
                    </select>
                  </div>

                  <div>
                    <label className="um-label">THREAT SEVERITY</label>
                    <select
                      value={logSeverityFilter}
                      onChange={e => setLogSeverityFilter(e.target.value)}
                      disabled={logCategory === 'dispatches'}
                      className="um-input"
                      style={{ width: '100%', padding: '6px 10px', fontSize: '12px', opacity: logCategory === 'dispatches' ? 0.4 : 1 }}
                    >
                      <option value="all">ALL SEVERITIES</option>
                      <option value="critical">CRITICAL</option>
                      <option value="high">HIGH</option>
                      <option value="medium">MEDIUM</option>
                      <option value="low">LOW</option>
                      <option value="info">INFO</option>
                    </select>
                  </div>

                  <div style={{ display: 'flex', gap: '8px' }}>
                    <button
                      type="button"
                      onClick={() => fetchAdminUnifiedLogs()}
                      className="um-btn"
                      style={{ flex: 1, padding: '8px', fontSize: '12px', background: 'var(--purple)' }}
                    >
                      Apply Filter
                    </button>
                    <button
                      type="button"
                      onClick={() => {
                        setLogCategory('all');
                        setLogStatusFilter('all');
                        setLogSeverityFilter('all');
                        setLogStartDate('');
                        setLogEndDate('');
                        setLogSearchQuery('');
                        fetchAdminUnifiedLogs('', '', 'all', 'all');
                      }}
                      className="um-btn"
                      style={{ padding: '8px 12px', fontSize: '12px', background: 'var(--border-mid)' }}
                    >
                      Reset
                    </button>
                  </div>
                </div>

                {/* Search Bar */}
                <div style={{ marginBottom: '16px' }}>
                  <input
                    type="text"
                    value={logSearchQuery}
                    onChange={e => setLogSearchQuery(e.target.value)}
                    placeholder="🔍 Search master logs by user name, email, flight callsign, hex, or description..."
                    className="um-input"
                    style={{ width: '100%', padding: '10px 14px', fontSize: '13px' }}
                  />
                </div>

                {/* Table */}
                <div className="um-table-scroll">
                  <table className="intel-table">
                    <thead>
                      <tr>
                        <th>TIMESTAMP (LATEST FIRST)</th>
                        <th>LOG TYPE</th>
                        <th>TARGET / RECIPIENT</th>
                        <th>DETAILS / SUMMARY</th>
                        <th>STATUS / SEVERITY</th>
                      </tr>
                    </thead>
                    <tbody>
                      {logLoading ? (
                        <tr>
                          <td colSpan="5" style={{ padding: '24px', textAlign: 'center', color: 'var(--text-muted)' }}>
                            Loading master security logs...
                          </td>
                        </tr>
                      ) : filteredRows.length === 0 ? (
                        <tr>
                          <td colSpan="5" style={{ padding: '24px', textAlign: 'center', color: 'var(--text-muted)' }}>
                            No security logs match your selected filter criteria.
                          </td>
                        </tr>
                      ) : (
                        filteredRows.map((item) => {
                          const isDispatch = item.category === 'dispatch';
                          const isSuccess = item.status === 'sent';
                          const isHigh = item.severity === 'high' || item.severity === 'critical';
                          return (
                            <tr key={item.id} className="cursor-pointer hover:bg-slate-800/60 transition-colors" onClick={() => handleLogClick(item)}>
                              <td className="um-cell-mono" style={{ color: 'var(--text-secondary)' }}>
                                {item.timestamp ? formatDateTime(item.timestamp, undefined, { seconds: true }) : 'N/A'}
                              </td>
                              <td>
                                <span className={`badge ${isDispatch ? 'badge-blue' : 'badge-purple'}`}>
                                  {isDispatch ? '📬 DISPATCH' : '🚨 THREAT ANOMALY'}
                                </span>
                              </td>
                              <td style={{ color: 'var(--text-primary)' }}>
                                <strong>{item.title}</strong>
                                <div className="um-cell-mono" style={{ fontSize: '11px', color: 'var(--text-muted)' }}>{item.recipient}</div>
                              </td>
                              <td style={{ color: 'var(--text-muted)', maxWidth: '360px' }}>
                                {item.details}
                              </td>
                              <td>
                                {isDispatch ? (
                                  <span className={`badge ${isSuccess ? 'badge-green' : 'badge-red'}`}>
                                    {isSuccess ? '✓ SUCCESS (SENT)' : '✕ FAILED (ERROR)'}
                                  </span>
                                ) : (
                                  <span className={`badge ${isHigh ? 'badge-red' : 'badge-cyan'}`}>
                                    {(item.severity || 'INFO').toUpperCase()}
                                  </span>
                                )}
                              </td>
                            </tr>
                          );
                        })
                      )}
                    </tbody>
                  </table>
                </div>
              </div>
            );
          })()}
      </section>
      )}
      </div>
      <AccessibleModal open={Boolean(resetTarget)} title={resetTarget ? `Reset password for ${resetTarget.username}` : ''} onClose={() => { if (!resetSaving) setResetTarget(null) }}>
          <form onSubmit={submitAdminPasswordReset}>
            <p>Use 8–128 characters. No character-class rules are required.</p>
            {resetError && <div role="alert" className="um-alert-error">{resetError}</div>}
            <label className="um-label" htmlFor="admin-reset-password">NEW PASSWORD</label>
            <input id="admin-reset-password" className="um-input" type="password" autoComplete="new-password" value={resetPassword} maxLength={PASSWORD_MAX_LENGTH * 2} onChange={event => setResetPassword(event.target.value)} required />
            <label className="um-label" htmlFor="admin-reset-confirm">CONFIRM NEW PASSWORD</label>
            <input id="admin-reset-confirm" className="um-input" type="password" autoComplete="new-password" value={resetConfirm} maxLength={PASSWORD_MAX_LENGTH * 2} onChange={event => setResetConfirm(event.target.value)} required />
            {resetPassword && <p aria-live="polite">{getPasswordError(resetPassword) || 'Password meets the policy.'}</p>}
            <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8, marginTop: 16 }}>
              <button type="button" className="um-btn um-btn-secondary" disabled={resetSaving} onClick={() => setResetTarget(null)}>CANCEL</button>
              <button type="submit" className="um-btn" disabled={resetSaving || Boolean(getPasswordError(resetPassword)) || resetPassword !== resetConfirm}>{resetSaving ? 'RESETTING…' : 'CONFIRM RESET'}</button>
            </div>
          </form>
      </AccessibleModal>
      <AccessibleModal open={Boolean(emailTarget)} title={emailTarget ? `Update email for ${emailTarget.username}` : ''} onClose={() => setEmailTarget(null)}>
          <form onSubmit={submitEmailUpdate}>
            <label className="um-label" htmlFor="edit-user-email">EMAIL ADDRESS</label>
            <input id="edit-user-email" className="um-input" type="email" required autoComplete="email" value={editEmail} onChange={event => setEditEmail(event.target.value)} />
            <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8, marginTop: 16 }}>
              <button type="button" className="um-btn um-btn-secondary" onClick={() => setEmailTarget(null)}>CANCEL</button>
              <button type="submit" className="um-btn" disabled={!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(editEmail.trim())}>SAVE EMAIL</button>
            </div>
          </form>
      </AccessibleModal>
      <ConfirmAction
        open={Boolean(confirmAction)}
        title={confirmAction?.title}
        danger={confirmAction?.danger}
        confirmLabel={confirmAction?.confirmLabel}
        busy={confirmBusy}
        onCancel={() => { if (!confirmBusy) setConfirmAction(null) }}
        onConfirm={async () => {
          if (!confirmAction || confirmBusy) return
          setConfirmBusy(true)
          try { await confirmAction.run() }
          finally { setConfirmAction(null); setConfirmBusy(false) }
        }}
      >
        {confirmAction?.message}
      </ConfirmAction>
    </div>
  )
}
