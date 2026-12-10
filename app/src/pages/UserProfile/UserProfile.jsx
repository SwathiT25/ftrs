import { useCallback, useEffect, useRef, useState } from 'react'
import { useLocation, useNavigate } from 'react-router-dom'
import { adsbAlertLink } from '../../lib/adsbAlertLink'
import TopBar from '../../layout/TopBar'
import { authFetch } from '../../auth/api'
import { useAuth } from '../../auth/AuthContext'
import { MODULES } from '../../data/modules'
import { getPasswordError, PASSWORD_MAX_LENGTH } from '../../lib/passwordValidator'
import { api } from '../AdsBData/app/lib/api'
import styles from './UserProfile.module.css'
import { dateDaysAgoIST, todayIST } from '../../lib/platformDateHelpers'
import DateInput from '../../components/DateInput'
import AlertConfigPanel from '../../components/AlertConfigPanel'
import { formatDate, formatDateTime } from '../../lib/dateFormat'

export default function UserProfile() {
  const { user, token } = useAuth()
  const navigate = useNavigate()
  const userId = user?.id ?? user?.user_id ?? null
  const accountKey = JSON.stringify([userId, token ?? null])
  const account = useRef({ key: accountKey, generation: 0, mounted: true })
  if (account.current.key !== accountKey) {
    account.current.key = accountKey
    account.current.generation += 1
  }
  const requests = useRef({})
  const submitOwner = useRef(null)
  const [stateOwner, setStateOwner] = useState(accountKey)
  useEffect(() => {
    const lifecycle = account.current
    lifecycle.mounted = true
    return () => { lifecycle.mounted = false; lifecycle.generation += 1 }
  }, [])

  const startRequest = useCallback(channel => {
    const generation = account.current.generation
    const currentAccount = () => account.current.mounted && account.current.key === accountKey
    const id = currentAccount() ? (requests.current[channel] || 0) + 1 : -1
    if (id !== -1) requests.current[channel] = id
    const isCurrent = () => currentAccount() && generation === account.current.generation && requests.current[channel] === id
    const update = (setter, value) => setter(previous => isCurrent() ? value : previous)
    return { isCurrent, update }
  }, [accountKey])
  const location = useLocation()
  const [activeTab, setActiveTab] = useState(() => {
    const params = new URLSearchParams(location.search)
    return params.get('tab') || 'profile'
  })

  useEffect(() => {
    const params = new URLSearchParams(location.search)
    const tab = params.get('tab')
    if (tab) {
      setActiveTab(tab)
    }
  }, [location.search])

  const [fullName, setFullName] = useState(user?.full_name || '')
  const [email, setEmail] = useState(user?.email || '')
  const profileDirty = useRef({ owner: accountKey, fullName: false, email: false })
  const [currentPw, setCurrentPw] = useState('')
  const [newPw, setNewPw] = useState('')
  const [confirmPw, setConfirmPw] = useState('')

  const [modulesStatus, setModulesStatus] = useState([])
  const [loadingModules, setLoadingModules] = useState(false)
  const [modulesError, setModulesError] = useState('')

  // Flight Alert Preferences State
  const [submitting, setSubmitting] = useState(false)
  const [msg, setMsg] = useState({ type: '', text: '' })

  // Unified Security Logs State
  const [unifiedLogs, setUnifiedLogs] = useState([])
  const [logCategory, setLogCategory] = useState('all')
  const [logStatusFilter, setLogStatusFilter] = useState('all')
  const [logSeverityFilter, setLogSeverityFilter] = useState('all')
  const [logStartDate, setLogStartDate] = useState('')
  const [logEndDate, setLogEndDate] = useState('')
  const [logSearchQuery, setLogSearchQuery] = useState('')
  const [logLoading, setLogLoading] = useState(false)
  const [logError, setLogError] = useState('')

  const beginSubmission = () => {
    if (userId === null || submitOwner.current === accountKey || stateOwner !== accountKey) return null
    const request = startRequest('submit')
    if (!request.isCurrent()) return null
    submitOwner.current = accountKey
    request.update(setSubmitting, true)
    request.update(setMsg, { type: '', text: '' })
    return request
  }
  const finishSubmission = request => {
    if (request.isCurrent()) submitOwner.current = null
    request.update(setSubmitting, false)
  }

  const fetchUnifiedLogs = async (overrideStart = logStartDate, overrideEnd = logEndDate, overrideStatus = logStatusFilter, overrideSev = logSeverityFilter) => {
    const { isCurrent, update } = startRequest('logs')
    if (!isCurrent() || userId === null) return
    update(setLogLoading, true)
    update(setLogError, '')
    try {
      const [dispatches, notifs] = await Promise.all([
        api.user.getAlertHistory({
          status: overrideStatus,
          startDate: overrideStart,
          endDate: overrideEnd,
        }),
        api.notifications.getHistory({
          severity: overrideSev,
          startDate: overrideStart,
          endDate: overrideEnd,
        }),
      ])
      if (!isCurrent()) return

      const formattedDispatches = (dispatches || []).map(d => ({
        id: `dispatch_${d.id}`,
        timestamp: d.sent_at,
        category: 'dispatch',
        title: `Code ${d.alert_code} Alert (${(d.channel || '').toUpperCase()})`,
        recipient: d.recipient_address,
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

      update(setUnifiedLogs, combined)
    } catch (err) {
      update(setLogError, err.message || 'Could not load security logs. Apply the filter to retry.')
    } finally {
      update(setLogLoading, false)
    }
  }

  const loadModulePermissions = useCallback(async () => {
    const { isCurrent, update } = startRequest('modules')
    if (!isCurrent() || userId === null) return
    update(setLoadingModules, true)
    update(setModulesError, '')
    try {
      const res = await authFetch('/api/user/permissions')
      update(setModulesStatus, res.modules || [])
    } catch (err) {
      update(setModulesError, err.message || 'Could not load module permissions.')
    } finally {
      update(setLoadingModules, false)
    }
  }, [startRequest, userId])

  const logsLoader = useRef(fetchUnifiedLogs)
  logsLoader.current = fetchUnifiedLogs
  const visibleStateOwner = useRef(stateOwner)
  visibleStateOwner.current = stateOwner

  useEffect(() => {
    const generation = account.current.generation
    const update = (setter, value) => setter(previous => account.current.mounted && account.current.key === accountKey && account.current.generation === generation ? value : previous)
    if (profileDirty.current.owner !== accountKey) {
      profileDirty.current = { owner: accountKey, fullName: false, email: false }
      submitOwner.current = null
      update(setCurrentPw, '')
      update(setNewPw, '')
      update(setConfirmPw, '')
      update(setMsg, { type: '', text: '' })
      update(setSubmitting, false)
      update(setModulesStatus, [])
      update(setModulesError, '')
      update(setUnifiedLogs, [])
      update(setLogError, '')
      update(setLogLoading, false)
      update(setLogCategory, 'all')
      update(setLogStatusFilter, 'all')
      update(setLogSeverityFilter, 'all')
      update(setLogStartDate, '')
      update(setLogEndDate, '')
      update(setLogSearchQuery, '')
    }
    if (!profileDirty.current.fullName) update(setFullName, user?.full_name || '')
    if (!profileDirty.current.email) update(setEmail, user?.email || '')
    update(setStateOwner, accountKey)
    if (userId !== null) {
      void loadModulePermissions()
    } else {
      update(setLoadingModules, false)
    }
  }, [user, userId, accountKey, loadModulePermissions])

  useEffect(() => {
    if (activeTab === 'logs') {
      if (visibleStateOwner.current !== accountKey) logsLoader.current('', '', 'all', 'all')
      else logsLoader.current()
    }
  }, [activeTab, accountKey])

  const handleProfileSubmit = async (e) => {
    e.preventDefault()
    const request = beginSubmission()
    if (!request) return
    const { update } = request

    try {
      // Request change via Admin Approval
      await authFetch('/api/user/request-change', {
        method: 'POST',
        body: JSON.stringify({
          request_type: 'profile_update',
          payload: { full_name: fullName.trim(), email: email.trim() },
        }),
      })
      update(setMsg, {
        type: 'success',
        text: 'Profile update request submitted to Admin for approval.',
      })
    } catch (err) {
      update(setMsg, { type: 'error', text: err.message || 'Failed to submit profile request.' })
    } finally {
      finishSubmission(request)
    }
  }

  const handlePasswordChange = async (e) => {
    e.preventDefault()
    const request = beginSubmission()
    if (!request) return
    const { update } = request

    if (newPw !== confirmPw) {
      update(setMsg, { type: 'error', text: 'New passwords do not match.' })
      finishSubmission(request)
      return
    }

    const pwError = getPasswordError(newPw)
    if (pwError) {
      update(setMsg, { type: 'error', text: pwError })
      finishSubmission(request)
      return
    }

    try {
      await authFetch('/api/auth/change-password', {
        method: 'POST',
        body: JSON.stringify({
          current_password: currentPw,
          new_password: newPw,
        }),
      })
      update(setCurrentPw, '')
      update(setNewPw, '')
      update(setConfirmPw, '')
      update(setMsg, { type: 'success', text: 'Password updated successfully.' })
    } catch (err) {
      update(setMsg, { type: 'error', text: err.message || 'Failed to update password.' })
    } finally {
      finishSubmission(request)
    }
  }

  const handleModuleToggleRequest = async (moduleKey, enable) => {
    const request = beginSubmission()
    if (!request) return
    const { isCurrent, update } = request
    try {
      await authFetch('/api/user/request-change', {
        method: 'POST',
        body: JSON.stringify({
          request_type: 'module_access',
          payload: { module_key: moduleKey, enable },
        }),
      })
      if (!isCurrent()) return
      update(setMsg, {
        type: 'success',
        text: `Request to ${enable ? 'enable' : 'disable'} module "${moduleKey}" sent for Admin approval.`,
      })
      await loadModulePermissions()
    } catch (err) {
      update(setMsg, { type: 'error', text: err.message || 'Failed to submit module request.' })
    } finally {
      finishSubmission(request)
    }
  }

  if (stateOwner !== accountKey) return <div className={styles.shell}><TopBar pageTitle="User Profile & Settings" /><p role="status">Loading account preferences…</p></div>

  return (
    <div className={styles.shell}>
      <TopBar pageTitle="User Profile & Settings" />
      <div className={styles.upPage}>
      <p className={styles.upIntro}>Manage your account information, security, module visibility, and flight alert preferences</p>

      <div className={styles.upTabs}>
        <button
          className={`${styles.upTabBtn} ${activeTab === 'profile' ? styles.upTabActive : ''}`}
          onClick={() => setActiveTab('profile')}
        >
          PROFILE DETAILS
        </button>
        <button
          className={`${styles.upTabBtn} ${activeTab === 'security' ? styles.upTabActive : ''}`}
          onClick={() => setActiveTab('security')}
        >
          PASSWORD & SECURITY
        </button>
        <button
          className={`${styles.upTabBtn} ${activeTab === 'modules' ? styles.upTabActive : ''}`}
          onClick={() => setActiveTab('modules')}
        >
          MODULE PERMISSIONS
        </button>
        <button
          className={`${styles.upTabBtn} ${activeTab === 'flight' ? styles.upTabActive : ''}`}
          onClick={() => setActiveTab('flight')}
        >
          ADS-B FLIGHT ALERTS
        </button>
        <button
          className={`${styles.upTabBtn} ${activeTab === 'logs' ? styles.upTabActive : ''}`}
          onClick={() => setActiveTab('logs')}
        >
          SECURITY ALERTS & NOTIFICATIONS LOG
        </button>
      </div>

      {msg.text && (
        <div className={msg.type === 'error' ? styles.upAlertError : styles.upAlertSuccess}>
          {msg.text}
        </div>
      )}

      {activeTab === 'profile' && (
        <section className={styles.upPanel}>
          <h3 className={styles.upPanelTitle}>ACCOUNT INFORMATION</h3>
          <form className={styles.upForm} onSubmit={handleProfileSubmit}>
            <div className={styles.upField}>
              <label className={styles.upLabel}>USERNAME</label>
              <input className={styles.upInput} value={user?.username || ''} disabled readOnly />
            </div>

            <div className={styles.upField}>
              <label className={styles.upLabel}>ROLE</label>
              <input className={styles.upInput} value={(user?.role || 'user').toUpperCase()} disabled readOnly />
            </div>

            <div className={styles.upField}>
              <label className={styles.upLabel}>FULL NAME</label>
              <input
                className={styles.upInput}
                value={fullName}
                onChange={(e) => { profileDirty.current.fullName = true; setFullName(e.target.value) }}
                placeholder="Enter full name"
                required
              />
            </div>

            <div className={styles.upField}>
              <label className={styles.upLabel}>EMAIL ADDRESS</label>
              <input
                className={styles.upInput}
                type="email"
                value={email}
                onChange={(e) => { profileDirty.current.email = true; setEmail(e.target.value) }}
                placeholder="Enter email address"
                required
              />
            </div>

            <div style={{ gridColumn: '1 / -1', marginTop: '10px' }}>
              <button className={styles.upBtn} type="submit" disabled={submitting}>
                {submitting ? 'SUBMITTING…' : 'REQUEST PROFILE UPDATE'}
              </button>
            </div>
          </form>
        </section>
      )}

      {activeTab === 'security' && (
        <section className={styles.upPanel}>
          <h3 className={styles.upPanelTitle}>CHANGE PASSWORD</h3>
          <form className={styles.upForm} onSubmit={handlePasswordChange}>
            <div className={styles.upField}>
              <label className={styles.upLabel}>CURRENT PASSWORD</label>
              <input
                className={styles.upInput}
                type="password"
                value={currentPw}
                onChange={(e) => setCurrentPw(e.target.value)}
                required
              />
            </div>

            <div className={styles.upField}>
              <label className={styles.upLabel}>NEW PASSWORD</label>
              <input
                className={styles.upInput}
                type="password"
                value={newPw}
                onChange={(e) => setNewPw(e.target.value)}
                placeholder="8–128 characters"
                maxLength={PASSWORD_MAX_LENGTH * 2}
                required
              />
              <small>Password must be 8–128 characters; no character-class rules.</small>
              {newPw && <small aria-live="polite">{getPasswordError(newPw) || 'Password meets the policy.'}</small>}
            </div>

            <div className={styles.upField}>
              <label className={styles.upLabel}>CONFIRM NEW PASSWORD</label>
              <input
                className={styles.upInput}
                type="password"
                value={confirmPw}
                onChange={(e) => setConfirmPw(e.target.value)}
                maxLength={PASSWORD_MAX_LENGTH * 2}
                required
              />
            </div>

            <div style={{ gridColumn: '1 / -1', marginTop: '10px' }}>
              <button className={styles.upBtn} type="submit" disabled={submitting}>
                {submitting ? 'UPDATING…' : 'UPDATE PASSWORD'}
              </button>
            </div>
          </form>
        </section>
      )}

      {activeTab === 'modules' && (
        <section className={styles.upPanel}>
          <h3 className={styles.upPanelTitle}>MODULE VISIBILITY & PERMISSIONS</h3>
          <p className={styles.upSubtitle} style={{ marginBottom: '16px' }}>
            Select which modules you wish to enable or disable. Requesting module changes requires Admin approval.
          </p>

          {loadingModules ? (
            <div>Loading permissions…</div>
          ) : modulesError ? (
            <div role="alert">{modulesError} <button type="button" onClick={loadModulePermissions}>Retry</button></div>
          ) : (
            <div className={styles.moduleGrid}>
              {MODULES.map((mod) => {
                const LIVE_MODULE_KEYS = ['social-media', 'news-media', 'adsb-data', 's2-grid', 'summarizer', 'social-monitor']
                const isLive = LIVE_MODULE_KEYS.includes(mod.key)
                const statusObj = modulesStatus.find((m) => m.module_key === mod.key)
                const isEnabled = statusObj ? statusObj.is_enabled : isLive
                const status = statusObj ? statusObj.status : 'approved'

                return (
                  <div
                    key={mod.key}
                    className={styles.moduleCard}
                    style={!isLive ? { opacity: 0.55, filter: 'grayscale(40%)' } : {}}
                  >
                    <div className={styles.moduleInfo}>
                      <h4>{mod.icon} {mod.name}</h4>
                      <p>{mod.shortName} • {mod.tagline}</p>
                    </div>
                    <div style={{ display: 'flex', flexDirection: 'column', alignItems: 'flex-end', gap: '6px' }}>
                      {!isLive ? (
                        <>
                          <span className={`${styles.statusBadge} ${styles.badgeDisabled}`} style={{ background: 'var(--border-mid)', color: 'var(--text-muted)' }}>
                            OFFLINE / NOT AVAILABLE
                          </span>
                          <button
                            className={styles.upBtn}
                            disabled
                            style={{ padding: '4px 10px', fontSize: '11px', background: 'var(--border-dim)', color: 'var(--text-muted)', cursor: 'not-allowed' }}
                          >
                            FROZEN
                          </button>
                        </>
                      ) : (
                        <>
                          <span
                            className={`${styles.statusBadge} ${
                              status === 'pending'
                                ? styles.badgePending
                                : isEnabled
                                ? styles.badgeApproved
                                : styles.badgeDisabled
                            }`}
                          >
                            {status === 'pending' ? 'PENDING APPROVAL' : isEnabled ? 'ENABLED' : 'DISABLED'}
                          </span>

                          {isEnabled ? (
                            <button
                              className={styles.upBtn}
                              disabled={submitting}
                              style={{ padding: '4px 10px', fontSize: '11px', background: 'var(--red-alert)', cursor: 'pointer' }}
                              onClick={() => handleModuleToggleRequest(mod.key, false)}
                            >
                              DISABLE
                            </button>
                          ) : (
                            <button
                              className={styles.upBtn}
                              disabled={submitting}
                              style={{ padding: '4px 10px', fontSize: '11px', background: 'var(--green-ok)', cursor: 'pointer' }}
                              onClick={() => handleModuleToggleRequest(mod.key, true)}
                            >
                              ENABLE
                            </button>
                          )}
                        </>
                      )}
                    </div>
                  </div>
                )
              })}
            </div>
          )}
        </section>
      )}

      {activeTab === 'flight' && (
        <section className={styles.upPanel}>
          <AlertConfigPanel theme="platform" />
        </section>
      )}

      {activeTab === 'logs' && logError && <div role="alert">{logError} <button type="button" onClick={() => fetchUnifiedLogs()}>Retry</button></div>}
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
          <section className={styles.upPanel}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '16px', flexWrap: 'wrap', gap: '12px' }}>
              <div>
                <h3 className={styles.upPanelTitle} style={{ margin: 0 }}>
                  📜 CONSOLIDATED SECURITY ALERTS & NOTIFICATIONS LOG
                  <span style={{ fontSize: '11px', background: 'rgba(168, 85, 247, 0.2)', border: '1px solid rgba(168, 85, 247, 0.4)', color: 'var(--purple)', padding: '2px 8px', borderRadius: '12px', marginLeft: '8px' }}>
                    {filteredRows.length} TOTAL LOG RECORDS {!logStartDate && !logEndDate ? '(ALL HISTORY)' : (logStartDate === logEndDate ? '(TODAY)' : `(${formatDate(logStartDate)} to ${formatDate(logEndDate)})`)}
                  </span>
                </h3>
                <p className={styles.upSubtitle} style={{ marginTop: '4px' }}>
                  Global audit trail combining all email/SMS security dispatches and threat notifications with date picker and search filters.
                </p>
              </div>

              <div style={{ display: 'flex', gap: '6px', background: 'var(--bg-base)', padding: '4px', border: '1px solid var(--border-dim)', borderRadius: '8px', fontSize: '11px' }}>
                <button
                  type="button"
                  onClick={() => {
                    const today = todayIST();
                    setLogStartDate(today);
                    setLogEndDate(today);
                    fetchUnifiedLogs(today, today);
                  }}
                  className={styles.upBtn}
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
                    fetchUnifiedLogs(start, end);
                  }}
                  className={styles.upBtn}
                  style={{ padding: '4px 10px', fontSize: '11px', background: logStartDate && logEndDate && logStartDate !== logEndDate ? 'var(--purple)' : 'var(--bg-panel)' }}
                >
                  Last 7 Days
                </button>
                <button
                  type="button"
                  onClick={() => {
                    setLogStartDate('');
                    setLogEndDate('');
                    fetchUnifiedLogs('', '');
                  }}
                  className={styles.upBtn}
                  style={{ padding: '4px 10px', fontSize: '11px', background: !logStartDate && !logEndDate ? 'var(--purple)' : 'var(--bg-panel)' }}
                >
                  All Time
                </button>
              </div>
            </div>

            {/* Filter Bar */}
            <div style={{ background: 'var(--bg-base)', border: '1px solid var(--border-dim)', padding: '16px', borderRadius: '10px', marginBottom: '16px', display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(140px, 1fr))', gap: '12px', alignItems: 'end' }}>
              <div>
                <label className={styles.upLabel}>LOG TYPE</label>
                <select
                  value={logCategory}
                  onChange={e => {
                    const val = e.target.value;
                    setLogCategory(val);
                    if (val === 'dispatches') setLogSeverityFilter('all');
                    if (val === 'notifications') setLogStatusFilter('all');
                  }}
                  className={styles.upInput}
                  style={{ width: '100%', padding: '6px 10px', fontSize: '12px' }}
                >
                  <option value="all">All Security & Threat Logs</option>
                  <option value="dispatches">Email & SMS Dispatches</option>
                  <option value="notifications">Threat Anomaly Alerts</option>
                </select>
              </div>

              <div>
                <label className={styles.upLabel}>START DATE</label>
                <DateInput
                  type="date"
                  value={logStartDate}
                  max={todayIST()}
                  onChange={e => setLogStartDate(e.target.value)}
                  className={styles.upInput}
                  style={{ width: '100%', padding: '6px 10px', fontSize: '12px' }}
                />
              </div>

              <div>
                <label className={styles.upLabel}>END DATE</label>
                <DateInput
                  type="date"
                  value={logEndDate}
                  max={todayIST()}
                  onChange={e => setLogEndDate(e.target.value)}
                  className={styles.upInput}
                  style={{ width: '100%', padding: '6px 10px', fontSize: '12px' }}
                />
              </div>

              <div>
                <label className={styles.upLabel}>DISPATCH STATUS</label>
                <select
                  value={logStatusFilter}
                  onChange={e => setLogStatusFilter(e.target.value)}
                  disabled={logCategory === 'notifications'}
                  className={styles.upInput}
                  style={{ width: '100%', padding: '6px 10px', fontSize: '12px', opacity: logCategory === 'notifications' ? 0.4 : 1 }}
                >
                  <option value="all">All Statuses</option>
                  <option value="sent">SUCCESS (SENT)</option>
                  <option value="failed">FAILED (ERROR)</option>
                  <option value="pending">PENDING / SKIPPED</option>
                </select>
              </div>

              <div>
                <label className={styles.upLabel}>THREAT SEVERITY</label>
                <select
                  value={logSeverityFilter}
                  onChange={e => setLogSeverityFilter(e.target.value)}
                  disabled={logCategory === 'dispatches'}
                  className={styles.upInput}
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
                  onClick={() => fetchUnifiedLogs()}
                  className={styles.upBtn}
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
                    fetchUnifiedLogs('', '', 'all', 'all');
                  }}
                  className={styles.upBtn}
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
                className={styles.upInput}
                style={{ width: '100%', padding: '10px 14px', fontSize: '13px' }}
              />
            </div>

            {/* Table */}
            <div style={{ overflowX: 'auto' }}>
              <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: '12px', textAlign: 'left' }}>
                <thead>
                  <tr style={{ background: 'var(--bg-base)', borderBottom: '1px solid var(--border-dim)', color: 'var(--text-muted)', textTransform: 'uppercase' }}>
                    <th style={{ padding: '10px 14px' }}>TIMESTAMP (LATEST FIRST)</th>
                    <th style={{ padding: '10px 14px' }}>LOG TYPE</th>
                    <th style={{ padding: '10px 14px' }}>TARGET / RECIPIENT</th>
                    <th style={{ padding: '10px 14px' }}>DETAILS / SUMMARY</th>
                    <th style={{ padding: '10px 14px' }}>STATUS / SEVERITY</th>
                  </tr>
                </thead>
                <tbody>
                  {logLoading ? (
                    <tr>
                      <td colSpan="5" style={{ padding: '24px', textAlign: 'center', color: 'var(--text-muted)' }}>
                        Loading unified security logs...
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
                        <tr
                          key={item.id}
                          style={{ borderBottom: '1px solid var(--border-dim)', cursor: !isDispatch ? 'pointer' : 'default' }}
                          onClick={!isDispatch ? () => { const link = adsbAlertLink(item.raw); if (link) navigate(link) } : undefined}
                          title={!isDispatch ? 'Click to open this aircraft on the ADS-B map' : undefined}
                        >
                          <td style={{ padding: '10px 14px', fontFamily: 'monospace', color: 'var(--text-secondary)' }}>
                            {item.timestamp ? formatDateTime(item.timestamp, undefined, { seconds: true }) : 'N/A'}
                          </td>
                          <td style={{ padding: '10px 14px' }}>
                            <span style={{
                              padding: '2px 8px',
                              borderRadius: '4px',
                              fontSize: '10px',
                              fontWeight: '700',
                              background: isDispatch ? 'rgba(59, 130, 246, 0.15)' : 'rgba(236, 72, 153, 0.15)',
                              color: isDispatch ? 'var(--blue-electric)' : '#f472b6',
                              border: isDispatch ? '1px solid rgba(59, 130, 246, 0.3)' : '1px solid rgba(236, 72, 153, 0.3)'
                            }}>
                              {isDispatch ? '📬 DISPATCH' : '🚨 THREAT ANOMALY'}
                            </span>
                          </td>
                          <td style={{ padding: '10px 14px', color: 'var(--text-primary)' }}>
                            <strong>{item.title}</strong>
                            <div style={{ fontSize: '11px', color: 'var(--text-muted)', fontFamily: 'monospace' }}>{item.recipient}</div>
                          </td>
                          <td style={{ padding: '10px 14px', color: 'var(--text-muted)', maxWidth: '360px' }}>
                            {item.details}
                          </td>
                          <td style={{ padding: '10px 14px' }}>
                            {isDispatch ? (
                              <span style={{
                                padding: '2px 8px',
                                borderRadius: '4px',
                                fontSize: '10px',
                                fontWeight: '700',
                                background: isSuccess ? 'rgba(16, 185, 129, 0.15)' : 'rgba(239, 68, 68, 0.15)',
                                color: isSuccess ? '#34d399' : '#f87171',
                                border: isSuccess ? '1px solid rgba(16, 185, 129, 0.3)' : '1px solid rgba(239, 68, 68, 0.3)'
                              }}>
                                {isSuccess ? '✓ SUCCESS (SENT)' : '✕ FAILED (ERROR)'}
                              </span>
                            ) : (
                              <span style={{
                                padding: '2px 8px',
                                borderRadius: '4px',
                                fontSize: '10px',
                                fontWeight: '700',
                                background: isHigh ? 'rgba(239, 68, 68, 0.2)' : 'rgba(56, 189, 248, 0.15)',
                                color: isHigh ? '#f87171' : '#38bdf8',
                                border: isHigh ? '1px solid rgba(239, 68, 68, 0.4)' : '1px solid rgba(56, 189, 248, 0.3)'
                              }}>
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
          </section>
        );
      })()}
      </div>
    </div>
  )
}
