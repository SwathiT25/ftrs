import { useEffect, useMemo, useRef, useState } from 'react'
import {
  deleteEmailRoute,
  getEmailManagement,
  listModules,
  saveEmailRoute,
  saveEmailSettings,
} from './api'
import styles from './customer.module.css'

const EMPTY_ROUTE = {
  lead_name: '',
  to_emails: '',
  cc_emails: '',
  notify_on_new: true,
  notify_on_status: true,
  enabled: true,
}

function emailText(values) {
  return (values || []).join(', ')
}

function parseEmails(value) {
  return [...new Set(value.split(/[\s,;]+/).map((item) => item.trim().toLowerCase()).filter(Boolean))]
}

function routeForm(item) {
  return item ? {
    lead_name: item.lead_name || '',
    to_emails: emailText(item.to_emails),
    cc_emails: emailText(item.cc_emails),
    notify_on_new: item.notify_on_new,
    notify_on_status: item.notify_on_status,
    enabled: item.enabled,
  } : EMPTY_ROUTE
}

function enabledFor(item) {
  if (!item.enabled) return 'Route disabled'
  const triggers = []
  if (item.notify_on_new) triggers.push('New feedback / app survey')
  if (item.notify_on_status) triggers.push('Status changes')
  return triggers.join(', ') || 'None'
}

export default function EmailManagement() {
  const routeFormRef = useRef(null)
  const [activeTab, setActiveTab] = useState('recipients')
  const [modules, setModules] = useState([])
  const [routes, setRoutes] = useState([])
  const [settings, setSettings] = useState(null)
  const [moduleId, setModuleId] = useState('')
  const [route, setRoute] = useState(EMPTY_ROUTE)
  const [saving, setSaving] = useState('')
  const [message, setMessage] = useState('')
  const [error, setError] = useState('')

  const selectedRoute = useMemo(
    () => routes.find((item) => String(item.module_id) === String(moduleId)),
    [routes, moduleId],
  )

  const load = async () => {
    setError('')
    try {
      const [management, moduleRows] = await Promise.all([
        getEmailManagement(),
        listModules(),
      ])
      setSettings({ ...management.settings, smtp_password: '' })
      setRoutes(management.routes || [])
      setModules(moduleRows || [])
      setModuleId((current) => current || String(moduleRows?.[0]?.id || ''))
    } catch (err) {
      setError(err.message || 'Failed to load email management')
    }
  }

  useEffect(() => { load() }, [])

  useEffect(() => {
    if (!moduleId) {
      setRoute(EMPTY_ROUTE)
      return
    }
    setRoute(routeForm(selectedRoute))
  }, [moduleId, selectedRoute])

  const saveSettings = async (event) => {
    event.preventDefault()
    setSaving('settings')
    setError('')
    setMessage('')
    try {
      const saved = await saveEmailSettings(settings)
      setSettings({ ...saved, smtp_password: '' })
      setMessage('Source email settings saved.')
    } catch (err) {
      setError(err.message || 'Failed to save source settings')
    } finally {
      setSaving('')
    }
  }

  const saveRoute = async (event) => {
    event.preventDefault()
    if (!moduleId) return
    setSaving('route')
    setError('')
    setMessage('')
    try {
      const saved = await saveEmailRoute(moduleId, {
        ...route,
        lead_name: route.lead_name.trim(),
        to_emails: parseEmails(route.to_emails),
        cc_emails: parseEmails(route.cc_emails),
      })
      setRoutes((current) => [...current.filter((item) => item.module_id !== saved.module_id), saved])
      setMessage('Module email route saved.')
    } catch (err) {
      setError(err.message || 'Failed to save email route')
    } finally {
      setSaving('')
    }
  }

  const editRoute = (item) => {
    setModuleId(String(item.module_id))
    setRoute(routeForm(item))
    routeFormRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' })
  }

  const removeRoute = async (item) => {
    if (!window.confirm(`Delete the email setup for ${item.module_name}?`)) return
    setSaving(`delete-${item.module_id}`)
    setError('')
    setMessage('')
    try {
      await deleteEmailRoute(item.module_id)
      setRoutes((current) => current.filter((routeItem) => routeItem.module_id !== item.module_id))
      if (String(moduleId) === String(item.module_id)) setRoute(EMPTY_ROUTE)
      setMessage('Module email route deleted.')
    } catch (err) {
      setError(err.message || 'Failed to delete email route')
    } finally {
      setSaving('')
    }
  }

  return (
    <div className={styles.page}>
      <div className={`${styles.head} ${styles.stickyPageHead}`}>
        <h1>Email Management</h1>
        <p>Route new feedback, app survey, and status-change notifications to each module&apos;s lead and email lists.</p>
      </div>
      {error && <div className={styles.err}>{error}</div>}
      {message && <div className={styles.ok}>{message}</div>}
      <div className={styles.subtabs}>
        <button type="button" className={`${styles.subtab} ${activeTab === 'recipients' ? styles.subtabOn : ''}`} onClick={() => setActiveTab('recipients')}>
          Module Recipients
        </button>
        <button type="button" className={`${styles.subtab} ${activeTab === 'source' ? styles.subtabOn : ''}`} onClick={() => setActiveTab('source')}>
          Source Email Setup
        </button>
      </div>

      {settings && activeTab === 'source' && (
        <form className={styles.panel} onSubmit={saveSettings}>
          <div className={styles.panelHead}>Source email setup</div>
          <div className={styles.panelBody}>
            <div className={styles.fields}>
              <label className={`${styles.field} ${styles.grow}`}>
                <span className={styles.label}>SMTP host</span>
                <input className={styles.control} required value={settings.smtp_host} onChange={(e) => setSettings({ ...settings, smtp_host: e.target.value })} />
              </label>
              <label className={styles.field}>
                <span className={styles.label}>Port</span>
                <input className={styles.control} type="number" min="1" max="65535" required value={settings.smtp_port} onChange={(e) => setSettings({ ...settings, smtp_port: Number(e.target.value) })} />
              </label>
              <label className={`${styles.field} ${styles.grow}`}>
                <span className={styles.label}>Username</span>
                <input className={styles.control} type="email" required value={settings.smtp_username} onChange={(e) => setSettings({ ...settings, smtp_username: e.target.value })} />
              </label>
              <label className={`${styles.field} ${styles.grow}`}>
                <span className={styles.label}>App password</span>
                <input
                  className={styles.control}
                  type="password"
                  autoComplete="new-password"
                  value={settings.smtp_password}
                  placeholder={settings.password_configured ? 'Saved — leave blank to keep it' : 'Enter app password'}
                  onChange={(e) => setSettings({ ...settings, smtp_password: e.target.value })}
                />
              </label>
              <label className={`${styles.field} ${styles.grow}`}>
                <span className={styles.label}>From email</span>
                <input className={styles.control} type="email" required value={settings.from_email} onChange={(e) => setSettings({ ...settings, from_email: e.target.value })} />
              </label>
            </div>
            <div className={styles.checkRow}>
              <label><input type="checkbox" checked={settings.enabled} onChange={(e) => setSettings({ ...settings, enabled: e.target.checked })} /> Enable feedback email</label>
              <label><input type="checkbox" checked={settings.use_tls} onChange={(e) => setSettings({ ...settings, use_tls: e.target.checked })} /> Use STARTTLS</label>
              <span className={settings.password_configured ? styles.secretOk : styles.secretMissing}>
                App password: {settings.password_configured ? 'saved securely' : 'not configured'}
              </span>
            </div>
            <div className={styles.actions}>
              <button className={styles.btnPrimary} disabled={saving === 'settings'}>{saving === 'settings' ? 'Saving…' : 'Save source'}</button>
            </div>
          </div>
        </form>
      )}

      {activeTab === 'recipients' && <>
        <form ref={routeFormRef} className={styles.panel} onSubmit={saveRoute}>
          <div className={styles.panelHead}>Module recipients</div>
          <div className={styles.panelBody}>
            <div className={styles.fields}>
              <label className={`${styles.field} ${styles.grow}`}>
                <span className={styles.label}>Module</span>
                <select className={styles.control} required value={moduleId} onChange={(e) => setModuleId(e.target.value)}>
                  {modules.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}
                </select>
              </label>
              <label className={`${styles.field} ${styles.grow}`}>
                <span className={styles.label}>Leader</span>
                <input
                  className={styles.control}
                  value={route.lead_name}
                  maxLength={200}
                  placeholder="Leader name"
                  onChange={(e) => setRoute({ ...route, lead_name: e.target.value })}
                />
              </label>
            </div>
            <label className={styles.field} style={{ marginTop: 10 }}>
              <span className={styles.label}>To emails (multiple allowed)</span>
              <textarea className={styles.area} placeholder="one@example.com, two@example.com" value={route.to_emails} onChange={(e) => setRoute({ ...route, to_emails: e.target.value })} />
            </label>
            <label className={styles.field} style={{ marginTop: 10 }}>
              <span className={styles.label}>CC emails (multiple allowed)</span>
              <textarea className={styles.area} placeholder="manager@example.com; team@example.com" value={route.cc_emails} onChange={(e) => setRoute({ ...route, cc_emails: e.target.value })} />
            </label>
            <div className={styles.checkRow}>
              <label><input type="checkbox" checked={route.enabled} onChange={(e) => setRoute({ ...route, enabled: e.target.checked })} /> Route enabled</label>
              <label><input type="checkbox" checked={route.notify_on_new} onChange={(e) => setRoute({ ...route, notify_on_new: e.target.checked })} /> New feedback / app survey</label>
              <label><input type="checkbox" checked={route.notify_on_status} onChange={(e) => setRoute({ ...route, notify_on_status: e.target.checked })} /> Status changes</label>
            </div>
            <p className={styles.hint}>This name is listed under Action owner in Manage Feedback. Choosing it there uses the To and CC addresses saved with it.</p>
            <div className={styles.actions}>
              <button className={styles.btnPrimary} disabled={!moduleId || saving === 'route'}>{saving === 'route' ? 'Saving…' : 'Save route'}</button>
            </div>
          </div>
        </form>

        <section className={styles.panel}>
          <div className={styles.panelHead}>Configured module recipients</div>
          <div className={styles.tableWrap}>
            <table className={styles.table}>
              <thead>
                <tr>
                  <th>Module</th>
                  <th>Leader</th>
                  <th>To email</th>
                  <th>CC</th>
                  <th>Enabled for</th>
                  <th>Actions</th>
                </tr>
              </thead>
              <tbody>
                {routes.length === 0 && (
                  <tr><td colSpan="6" className={styles.empty}>No module email routes have been set up.</td></tr>
                )}
                {routes.map((item) => (
                  <tr key={item.module_id}>
                    <td>{item.module_name}</td>
                    <td>{item.lead_name || '—'}</td>
                    <td>{emailText(item.to_emails) || '—'}</td>
                    <td>{emailText(item.cc_emails) || '—'}</td>
                    <td><span className={styles.badge}>{enabledFor(item)}</span></td>
                    <td>
                      <div className={styles.actions}>
                        <button type="button" className={styles.btn} onClick={() => editRoute(item)}>Edit</button>
                        <button
                          type="button"
                          className={styles.btnDanger}
                          disabled={saving === `delete-${item.module_id}`}
                          onClick={() => removeRoute(item)}
                        >
                          {saving === `delete-${item.module_id}` ? 'Deleting…' : 'Delete'}
                        </button>
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      </>}
    </div>
  )
}
