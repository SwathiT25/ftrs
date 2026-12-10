import { useEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { useAuth } from '../../auth/AuthContext'
import { downloadTemplate, formatGivenAt, formatIndiaDateTimeLocal, indiaToday, listModules, listQuestionGroups, previewExcel, submitBatch, toProperCase, updateEntry } from './api'
import ImageViewer from './ImageViewer'
import HelpGuide from './HelpGuide'
import styles from './customer.module.css'
import DateInput from '../../components/DateInput'

const MAX_IMAGES = 20
const PRIORITIES = ['Critical', 'High', 'Medium', 'Low']

/** India time (GMT+5:30) for `<DateInput type="datetime-local">` (`YYYY-MM-DDTHH:mm`). */
function nowLocalDateTime() {
  return formatIndiaDateTimeLocal(new Date())
}

/** A date-only value still needs a time, or the picker renders blank. */
function toDateTimeLocal(value) {
  const text = String(value || '').trim()
  if (/^\d{4}-\d{2}-\d{2}$/.test(text)) return `${text}T00:00`
  if (/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}/.test(text) && !/(?:[zZ]|[+-]\d{2}:?\d{2})$/.test(text)) {
    return text.slice(0, 16)
  }
  const formatted = formatIndiaDateTimeLocal(text)
  return formatted || nowLocalDateTime()
}

function displayName(user) {
  return (user?.full_name || user?.username || '').trim()
}

function emptyDraft(moduleId = '', givenBy = '') {
  return {
    module_id: moduleId ? String(moduleId) : '',
    feedback_date: nowLocalDateTime(),
    priority: 'Medium',
    given_by: givenBy,
    description: '',
    images: [],
    answers: {},
  }
}

function answersFromList(rows) {
  const answers = {}
  ;(rows || []).forEach((entry) => {
    const id = entry?.question_id
    const text = String(entry?.answer ?? '').trim()
    if (id && text) answers[id] = text
  })
  return answers
}

function draftFromItem(item, loginName) {
  return {
    module_id: item?.module_id ? String(item.module_id) : '',
    feedback_date: toDateTimeLocal(item?.feedback_date || item?.submitted_at || item?.entry_date),
    priority: item?.priority || 'Medium',
    given_by: (item?.given_by || loginName || '').trim(),
    description: item?.description || '',
    images: [],
    existingImages: item?.images || [],
    answers: answersFromList(item?.custom_answers),
  }
}

function answersPayload(row) {
  const raw = row.answers ?? row.custom_answers
  if (Array.isArray(raw)) {
    return raw
      .map((entry) => ({
        question_id: Number(entry?.question_id),
        answer: String(entry?.answer ?? '').trim(),
        value: entry?.value ?? undefined,
      }))
      .filter((entry) => entry.question_id && (entry.answer || entry.value != null))
  }
  return Object.entries(raw || {})
    .map(([questionId, answer]) => ({
      question_id: Number(questionId),
      answer: String(answer ?? '').trim(),
    }))
    .filter((entry) => entry.question_id && entry.answer)
}

function fileKey(file) {
  return `${file.name}:${file.size}:${file.lastModified}`
}

let pastedShot = 0

function pastedScreenshot(file) {
  pastedShot += 1
  const subtype = (file.type || 'image/png').split('/')[1] || 'png'
  const ext = subtype === 'jpeg' ? 'jpg' : subtype.split('+')[0]
  return new File([file], `screenshot-${Date.now()}-${pastedShot}.${ext}`, {
    type: file.type || 'image/png',
  })
}

function imagesFromClipboard(clipboard) {
  if (!clipboard) return []
  const files = []
  const items = clipboard.items ? Array.from(clipboard.items) : []
  for (const item of items) {
    if (item.kind === 'file' && item.type.startsWith('image/')) {
      const file = item.getAsFile()
      if (file) files.push(pastedScreenshot(file))
    }
  }
  if (!files.length) {
    for (const file of Array.from(clipboard.files || [])) {
      if (file.type.startsWith('image/')) files.push(pastedScreenshot(file))
    }
  }
  return files
}

function mergeImages(current, incoming) {
  const next = [...(current || [])]
  const seen = new Set(next.map(fileKey))
  for (const file of incoming || []) {
    if (!file || seen.has(fileKey(file))) continue
    if (next.length >= MAX_IMAGES) break
    seen.add(fileKey(file))
    next.push(file)
  }
  return next
}

function ImageThumb({ file, onRemove }) {
  const [url, setUrl] = useState('')
  useEffect(() => {
    const next = URL.createObjectURL(file)
    setUrl(next)
    return () => URL.revokeObjectURL(next)
  }, [file])
  if (!url) return null
  return (
    <span className={styles.preview} title={file.name}>
      <img src={url} alt={file.name} />
      <span>{file.name}</span>
      {onRemove && <button type="button" onClick={onRemove} aria-label={`Remove ${file.name}`}>×</button>}
    </span>
  )
}

function excelImageToFile(img, index) {
  const raw = img?.data_base64 || ''
  if (!raw) return null
  const binary = atob(raw)
  const bytes = new Uint8Array(binary.length)
  for (let i = 0; i < binary.length; i += 1) bytes[i] = binary.charCodeAt(i)
  const type = img.content_type || 'image/png'
  const name = img.filename || `image_${index + 1}.png`
  return new File([bytes], name, { type })
}

function ImportIcon() {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" />
      <polyline points="7 10 12 15 17 10" />
      <line x1="12" y1="15" x2="12" y2="3" />
    </svg>
  )
}

function optionKey(option) {
  if (option && typeof option === 'object') return `${option.value}:${option.label}`
  return String(option)
}

function optionLabel(option) {
  if (option && typeof option === 'object') return option.label || String(option.value ?? '')
  return String(option ?? '')
}

function SurveyGroups({ groups, answers, onChange }) {
  const visible = groups.filter((group) => (group.questions || []).length)
  if (!visible.length) return null
  return visible.map((group) => {
    const questions = group.questions || []
    const answered = questions.filter((question) => String(answers?.[question.id] || '').trim()).length
    const choices = questions.filter((question) => question.question_type === 'choice')
    const ratings = questions.filter((question) => question.question_type === 'rating')
    const written = questions.filter((question) => question.question_type === 'text')
    return (
      <details key={group.id} className={styles.uxSubAccordion}>
        <summary>
          {toProperCase(group.name)}
          {answered ? <span className={styles.uxAccordionMeta}>{answered} answered</span> : null}
        </summary>
        <div className={styles.uxSubBody}>
          {group.description ? <p className={styles.hint}>{group.description}</p> : null}
          {choices.length > 0 && (
            <div className={styles.uxGrid}>
              {choices.map((question) => (
                <fieldset key={question.id} className={styles.uxCard}>
                  <legend className={styles.uxCardTitle}>{question.prompt}</legend>
                  <div className={styles.uxChoices}>
                    {(question.options || []).map((option) => {
                      const label = optionLabel(option)
                      const selected = answers?.[question.id] === option || answers?.[question.id] === label
                      return (
                        <label key={optionKey(option)} className={`${styles.uxChoice} ${selected ? styles.uxChoiceOn : ''}`}>
                          <input
                            type="radio"
                            name={`fb-survey-${question.id}`}
                            checked={selected}
                            onChange={() => onChange(question.id, typeof option === 'object' ? label : option)}
                          />
                          {label}
                        </label>
                      )
                    })}
                  </div>
                </fieldset>
              ))}
            </div>
          )}
          {ratings.length > 0 && (
            <div className={styles.uxGrid}>
              {ratings.map((question) => (
                <fieldset key={question.id} className={styles.uxCard}>
                  <legend className={styles.uxCardTitle}>{question.title || question.prompt}</legend>
                  {question.title && question.prompt && question.prompt !== question.title ? (
                    <p className={styles.uxCardPrompt}>{question.prompt}</p>
                  ) : null}
                  <div className={styles.uxChoices}>
                    {(question.options || []).map((option) => {
                      const selected = answers?.[question.id] === option.label
                      return (
                        <label
                          key={optionKey(option)}
                          className={`${styles.uxChoice} ${selected ? styles.uxChoiceOn : ''}`}
                        >
                          <input
                            type="radio"
                            name={`fb-survey-${question.id}`}
                            checked={selected}
                            onChange={() => onChange(question.id, option.label)}
                          />
                          <span>{option.label}</span>
                        </label>
                      )
                    })}
                  </div>
                </fieldset>
              ))}
            </div>
          )}
          {written.length > 0 && (
            <div className={styles.uxTextGrid}>
              {written.map((question) => (
                <label key={question.id} className={styles.uxCard}>
                  <span className={styles.uxCardTitle}>{question.prompt}</span>
                  <textarea
                    className={`${styles.area} ${styles.uxTextArea}`}
                    rows={2}
                    value={answers?.[question.id] || ''}
                    onChange={(event) => onChange(question.id, event.target.value)}
                    placeholder="Optional"
                  />
                </label>
              ))}
            </div>
          )}
          {questions.filter((question) => !['choice', 'rating', 'text'].includes(question.question_type)).map((question) => (
            <p key={question.id} className={styles.uxCardTitle}>{question.prompt}</p>
          ))}
        </div>
      </details>
    )
  })
}

export default function FeedbackForm({ embedded = false, onSubmitted, showTracking = false, editItem = null, onClose } = {}) {
  const { user } = useAuth()
  const loginName = displayName(user)
  const nextId = useRef(1)
  const formRef = useRef(null)
  const excelInputRef = useRef(null)
  const imageInputRef = useRef(null)
  const moduleSelectRef = useRef(null)
  const [modules, setModules] = useState([])
  const [modulesLoaded, setModulesLoaded] = useState(false)
  const [modulesError, setModulesError] = useState('')
  const [questionGroups, setQuestionGroups] = useState([])
  const [questionsError, setQuestionsError] = useState('')
  const editing = Boolean(editItem)
  const [draft, setDraft] = useState(() => (editItem ? draftFromItem(editItem, loginName) : emptyDraft('', loginName)))
  const [lines, setLines] = useState([])
  const [importOpen, setImportOpen] = useState(false)
  const [saving, setSaving] = useState(false)
  const [importing, setImporting] = useState(false)
  const [message, setMessage] = useState('')
  const [error, setError] = useState('')
  const [modalError, setModalError] = useState('')
  const [modalMessage, setModalMessage] = useState('')
  const [helpOpen, setHelpOpen] = useState(false)
  const [imagePreview, setImagePreview] = useState(null)

  useEffect(() => {
    listModules()
      .then((rows) => {
        setModules(rows || [])
        setModulesError('')
      })
      .catch((err) => {
        setModules([])
        setModulesError(err?.message || 'Failed to load modules')
      })
      .finally(() => setModulesLoaded(true))
  }, [])

  useEffect(() => {
    let cancel = false
    const loadQuestions = () => {
      listQuestionGroups()
        .then((rows) => {
          if (cancel) return
          setQuestionGroups(rows || [])
          setQuestionsError('')
        })
        .catch((err) => {
          if (cancel) return
          setQuestionGroups([])
          setQuestionsError(err?.message || 'Failed to load survey questions')
        })
    }
    loadQuestions()
    const onVisible = () => {
      if (document.visibilityState === 'visible') loadQuestions()
    }
    document.addEventListener('visibilitychange', onVisible)
    window.addEventListener('focus', loadQuestions)
    return () => {
      cancel = true
      document.removeEventListener('visibilitychange', onVisible)
      window.removeEventListener('focus', loadQuestions)
    }
  }, [])

  useEffect(() => {
    if (editing) return
    setDraft((prev) => ({ ...prev, given_by: loginName }))
  }, [loginName, editing])

  useEffect(() => {
    if (!editItem) return undefined
    setDraft(draftFromItem(editItem, loginName))
    setError('')
    setMessage('')
    return undefined
  }, [editItem, loginName])

  useEffect(() => {
    if (!helpOpen) return undefined
    const onKey = (event) => {
      if (event.key === 'Escape') setHelpOpen(false)
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [helpOpen])

  useEffect(() => {
    const onPaste = (event) => {
      const root = formRef.current
      if (!root) return
      const target = event.target
      if (target instanceof Element && target.closest('[role="dialog"]')) {
        if (!(editing && formRef.current && formRef.current.contains(target))) return
      }
      const inside = target instanceof Node && root.contains(target)
      const pageFocused = target === document.body || target === document.documentElement
      if (!inside && !pageFocused) return
      const incoming = imagesFromClipboard(event.clipboardData)
      if (!incoming.length) return
      const text = event.clipboardData.getData('text/plain')
      const typing = target instanceof HTMLTextAreaElement
        || (target instanceof HTMLInputElement && target.type !== 'file')
      if (!(typing && text)) event.preventDefault()
      setDraft((prev) => {
        const room = MAX_IMAGES - (prev.existingImages || []).length
        return { ...prev, images: mergeImages(prev.images, incoming).slice(0, Math.max(0, room)) }
      })
    }
    document.addEventListener('paste', onPaste)
    return () => document.removeEventListener('paste', onPaste)
  }, [editing])

  const moduleName = (id) => modules.find((module) => String(module.id) === String(id))?.name || '—'
  const setField = (name, value) => setDraft((prev) => ({ ...prev, [name]: value }))
  const setAnswer = (questionId, value) => {
    setDraft((prev) => ({
      ...prev,
      answers: { ...(prev.answers || {}), [questionId]: value },
    }))
  }

  const entryDateMax = `${indiaToday()}T23:59`

  const validateDraft = () => {
    if (!draft.module_id) return 'Select a module before submitting.'
    if (!loginName) return 'Sign in before raising feedback.'
    if (!(draft.description || '').trim() && !answersPayload(draft).length) {
      return 'Enter an issue / description or answer at least one survey question.'
    }
    const entryDay = String(draft.feedback_date || '').slice(0, 10)
    if (entryDay && entryDay > indiaToday()) {
      return 'Feedback date cannot be in the future.'
    }
    return ''
  }

  const snapshotDraft = (id) => ({
    id,
    module_id: String(draft.module_id),
    feedback_date: draft.feedback_date || nowLocalDateTime(),
    priority: draft.priority || 'Medium',
    given_by: loginName,
    description: (draft.description || '').trim(),
    images: [...(draft.images || [])],
    answers: { ...(draft.answers || {}) },
  })

  const resetLineFields = (from = draft) => {
    setDraft({
      ...from,
      description: '',
      images: [],
      answers: {},
    })
    if (imageInputRef.current) imageInputRef.current.value = ''
  }

  const submitRows = async (rows, { onSuccess, onFail, clearLines = false } = {}) => {
    if (!rows.length) {
      onFail?.('Add at least one feedback row before submitting.')
      return
    }
    const today = indiaToday()
    const future = rows.find((row) => String(row.feedback_date || '').slice(0, 10) > today)
    if (future) {
      onFail?.('Feedback date cannot be in the future.')
      return
    }
    setSaving(true)
    try {
      const form = new FormData()
      form.append('items', JSON.stringify(rows.map((row) => ({
        module_id: Number(row.module_id),
        feedback_date: row.feedback_date || nowLocalDateTime(),
        priority: row.priority || 'Medium',
        given_by: (row.given_by || loginName || '').trim(),
        description: (row.description || '').trim(),
        answers: answersPayload(row),
      }))))
      rows.forEach((row, index) => {
        (row.images || []).forEach((file) => form.append(`images_${index}`, file))
      })
      const result = await submitBatch(form)
      const serials = (result.items || []).map((item) => item.serial_no).filter(Boolean)
      const serialLabel = serials.length ? serials.map((n) => `#${n}`).join(', ') : ''
      const feedbackCount = (result.items || []).length
      const surveyCount = (result.surveys || []).length
      const parts = []
      if (feedbackCount) {
        parts.push(`${feedbackCount} feedback observation${feedbackCount === 1 ? '' : 's'}${serialLabel ? ` as ${serialLabel}` : ''}`)
      }
      if (surveyCount) {
        parts.push(`${surveyCount} app survey${surveyCount === 1 ? '' : 's'}`)
      }
      const ok = `Submitted ${parts.join(' and ') || `${rows.length} observation${rows.length === 1 ? '' : 's'}`}.`
      onSuccess?.(ok, result)
      if (clearLines) setLines([])
      onSubmitted?.(result)
    } catch (err) {
      onFail?.(err.message || 'Failed to submit feedback')
    } finally {
      setSaving(false)
    }
  }

  const handleDirectSubmit = async () => {
    const problem = validateDraft()
    if (problem) {
      setError(problem)
      if (!draft.module_id) moduleSelectRef.current?.focus()
      return
    }
    setError('')
    setMessage('')
    const row = snapshotDraft(nextId.current++)
    await submitRows([row], {
      onSuccess: (ok) => {
        setMessage(ok)
        resetLineFields(emptyDraft(row.module_id, row.given_by || loginName))
      },
      onFail: setError,
    })
  }

  const handleUpdate = async () => {
    if (!editItem) return
    const problem = validateDraft()
    if (problem) {
      setError(problem)
      if (!draft.module_id) moduleSelectRef.current?.focus()
      return
    }
    setError('')
    setMessage('')
    setSaving(true)
    try {
      const form = new FormData()
      form.append('module_id', String(draft.module_id))
      form.append('description', (draft.description || '').trim())
      form.append('priority', draft.priority || 'Medium')
      form.append('feedback_date', draft.feedback_date || nowLocalDateTime())
      form.append('answers', JSON.stringify(answersPayload(draft)))
      ;(draft.images || []).forEach((file) => form.append('images', file))
      await updateEntry(editItem.batch_id || editItem.id, editItem.id, form)
      const serial = editItem.serial_no || editItem.id
      setMessage(`Updated feedback #${serial}.`)
      onSubmitted?.({ item: editItem })
    } catch (err) {
      setError(err.message || 'Failed to update feedback')
    } finally {
      setSaving(false)
    }
  }

  const handleImportExcel = async (file) => {
    if (!file) return
    setModalError('')
    setModalMessage('')
    setImporting(true)
    try {
      const data = await previewExcel(file)
      const incoming = (data.rows || []).map((row) => ({
        id: nextId.current++,
        module_id: String(row.module_id),
        feedback_date: row.feedback_date || nowLocalDateTime(),
        priority: row.priority || 'Medium',
        given_by: row.given_by || loginName,
        description: row.description || '',
        images: (row.images || []).map(excelImageToFile).filter(Boolean).slice(0, MAX_IMAGES),
        answers: {},
      }))
      if (incoming.length) setLines(incoming)
      const problems = (data.errors || []).map((entry) => `Row ${entry.row}: ${entry.error}`)
      if (incoming.length) {
        setModalMessage(`Imported ${incoming.length} row(s). Review, then submit. Each row gets a unique serial number on save.`)
      }
      if (problems.length) {
        setModalError(`${problems.length} row(s) skipped. ${problems.slice(0, 4).join(' ')}`)
      } else if (!incoming.length) {
        setModalError('No valid rows found in the Excel file.')
      }
    } catch (err) {
      setModalError(err.message || 'Failed to import Excel')
    } finally {
      setImporting(false)
      if (excelInputRef.current) excelInputRef.current.value = ''
    }
  }

  const handleExportTemplate = () => {
    setModalError('')
    downloadTemplate()
      .then(() => setModalMessage('Template downloaded. Pick Feedback given by from the username dropdown in Excel (required).'))
      .catch((err) => setModalError(err.message || 'Failed to download template'))
  }

  const handleBulkSubmit = async () => {
    setModalError('')
    setModalMessage('')
    await submitRows(lines, {
      clearLines: true,
      onSuccess: (ok) => {
        setModalMessage(ok)
        setMessage(ok)
      },
      onFail: setModalError,
    })
  }

  const closeImport = () => {
    setImportOpen(false)
    setModalError('')
    setModalMessage('')
  }

  const existingImages = draft.existingImages || []
  const imageCount = (draft.images || []).length + existingImages.length
  const surveyAnswered = Object.values(draft.answers || {}).filter((value) => String(value || '').trim() !== '').length

  const importButton = (
    <button
      type="button"
      className={styles.importIconBtn}
      onClick={() => setImportOpen(true)}
      title="Import / export Excel"
      aria-label="Open import and export"
    >
      <ImportIcon />
    </button>
  )

  const formInner = (
    <>
      {!editing && (embedded ? null : (
        <div className={styles.head}>
          <div className={styles.headRow}>
            <div>
              <h1>Feedback Form</h1>
              <p>Select a module, answer the survey question, then describe the issue or paste a screenshot.</p>
            </div>
            <div className={styles.headActions}>
              {importButton}
              <button type="button" className={styles.helpBtn} onClick={() => setHelpOpen(true)} aria-label="Open help">
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                  <circle cx="12" cy="12" r="10" />
                  <path d="M9.09 9a3 3 0 0 1 5.83 1c0 2-3 3-3 3" />
                  <line x1="12" y1="17" x2="12.01" y2="17" />
                </svg>
                Help
              </button>
            </div>
          </div>
        </div>
      ))}
      {message && <div className={styles.ok}>{message}</div>}
      {error && <div className={styles.err}>{error}</div>}
      {modulesError && <div className={styles.err}>{modulesError}</div>}
      {modulesLoaded && !modulesError && !modules.length && (
        <div className={styles.err}>No active modules yet. An admin needs to create one under Modules.</div>
      )}

      <div className={styles.moduleBar}>
        <label className={styles.moduleBarField}>
          <span>Module <abbr className={styles.req} title="Required">*</abbr></span>
          <select
            ref={moduleSelectRef}
            className={styles.control}
            value={draft.module_id}
            required
            aria-required="true"
            onChange={(e) => setField('module_id', e.target.value)}
          >
            <option value="">Select module</option>
            {modules.map((module) => <option key={module.id} value={module.id}>{module.name}</option>)}
          </select>
        </label>
      </div>

      <details className={`${styles.uxAccordion} ${styles.uxAccordionTop}`} open>
        <summary>
          Survey question
          {surveyAnswered ? <span className={styles.uxAccordionMeta}>{surveyAnswered} answered</span> : null}
        </summary>
        <div className={styles.uxAccordionBody}>
          <SurveyGroups
            groups={questionGroups}
            answers={draft.answers}
            onChange={setAnswer}
          />
          {questionsError ? (
            <p className={styles.err}>{questionsError}</p>
          ) : !questionGroups.length ? (
            <p className={styles.hint}>No active survey questions yet.</p>
          ) : null}
        </div>
      </details>

      <section className={`${styles.panel} ${styles.entryPanel}`}>
        <div className={styles.panelHead}>
          <span className={styles.panelTitle}>FEEDBACK ENTRY</span>
          <div className={styles.panelHeadMeta}>
            <label className={styles.panelHeadField}>
              <span>Date</span>
              <DateInput className={`${styles.control} ${styles.panelHeadDate}`} type="datetime-local" value={toDateTimeLocal(draft.feedback_date)} max={entryDateMax} onChange={(e) => setField('feedback_date', e.target.value)} />
            </label>
            <label className={styles.panelHeadField}>
              <span>Raised by</span>
              <input className={`${styles.control} ${styles.locked}`} value={(editing ? draft.given_by : loginName) || '—'} disabled readOnly tabIndex={-1} />
            </label>
          </div>
        </div>
        <div className={styles.panelBody}>
          <label className={`${styles.field} ${styles.issueField}`}>
            <span className={styles.label}>Issue / Description</span>
            <textarea
              className={`${styles.area} ${styles.issueArea}`}
              rows={4}
              value={draft.description}
              onChange={(e) => setField('description', e.target.value)}
              placeholder="Optional when survey questions are answered"
            />
          </label>
          <div className={styles.entryMetaRow}>
            <label className={`${styles.field} ${styles.priorityField}`}>
              <span className={styles.label}>Severity</span>
              <select className={styles.control} value={draft.priority} onChange={(e) => setField('priority', e.target.value)}>
                {PRIORITIES.map((name) => <option key={name} value={name}>{name}</option>)}
              </select>
            </label>
            <div className={`${styles.field} ${styles.imagesField}`}>
              <span className={styles.label}>Images</span>
              <div className={styles.imageRow}>
                <div className={styles.attachBlock}>
                  <div className={styles.filePick}>
                    <span className={`${styles.control} ${styles.fileBtn}`}>
                      {imageCount ? `${imageCount}/${MAX_IMAGES} attached` : 'Attach images'}
                    </span>
                    <input
                      ref={imageInputRef}
                      className={styles.fileOverlay}
                      type="file"
                      accept="image/*"
                      multiple
                      onChange={(e) => {
                        const picked = Array.from(e.target.files || [])
                        if (picked.length) {
                          setDraft((prev) => {
                            const room = MAX_IMAGES - (prev.existingImages || []).length
                            return { ...prev, images: mergeImages(prev.images, picked).slice(0, Math.max(0, room)) }
                          })
                        }
                        e.target.value = ''
                      }}
                    />
                  </div>
                  <span className={styles.pasteHint}>Or paste a screenshot (Ctrl+V)</span>
                </div>
                {(existingImages.length > 0 || (draft.images || []).length > 0) && (
                  <div className={styles.previews}>
                    {existingImages.map((img) => (
                      <button
                        key={img.id || img.slot}
                        type="button"
                        className={styles.linkish}
                        onClick={() => setImagePreview(img)}
                      >
                        {img.original_filename}
                      </button>
                    ))}
                    {(draft.images || []).map((file, index) => (
                      <ImageThumb
                        key={`${fileKey(file)}-${index}`}
                        file={file}
                        onRemove={() => setDraft((prev) => ({ ...prev, images: prev.images.filter((_, i) => i !== index) }))}
                      />
                    ))}
                  </div>
                )}
              </div>
            </div>
            <div className={styles.submitSlot}>
              <button
                type="button"
                className={styles.btnPrimary}
                disabled={saving}
                onClick={editing ? handleUpdate : handleDirectSubmit}
              >
                {saving && !importOpen ? (editing ? 'Updating…' : 'Submitting…') : (editing ? 'Update' : 'Submit')}
              </button>
            </div>
          </div>
        </div>
      </section>

      {helpOpen && createPortal(
        <div className={`${styles.backdrop} ${styles.surveyBackdrop}`} role="presentation" onClick={() => setHelpOpen(false)}>
          <div
            className={`${styles.modal} ${styles.modalHelp}`}
            role="dialog"
            aria-modal="true"
            aria-labelledby="feedback-help-title"
            onClick={(event) => event.stopPropagation()}
          >
            <div className={styles.modalHead}>
              <div>
                <h2 id="feedback-help-title">Help</h2>
                <p>Short guide for the Feedback Form.</p>
              </div>
              <button type="button" className={styles.btn} onClick={() => setHelpOpen(false)}>Close</button>
            </div>
            <HelpGuide showTracking={showTracking} popup />
          </div>
        </div>,
        document.body,
      )}

      {importOpen && (
        <div className={styles.backdrop} role="presentation" onClick={closeImport}>
          <div
            className={`${styles.modal} ${styles.modalImport}`}
            role="dialog"
            aria-modal="true"
            aria-labelledby="feedback-import-title"
            onClick={(e) => e.stopPropagation()}
          >
            <div className={styles.modalHead}>
              <div>
                <h2 id="feedback-import-title">Import / export feedback</h2>
                <p>Export a template, import filled rows, then submit. Each row gets a unique serial number when saved.</p>
              </div>
              <button type="button" className={styles.btn} onClick={closeImport}>Close</button>
            </div>

            {modalMessage && <div className={styles.ok}>{modalMessage}</div>}
            {modalError && <div className={styles.err}>{modalError}</div>}

            <div className={styles.importBlock}>
              <div className={styles.importBlockTitle}>Export template</div>
              <div className={styles.actions}>
                <button type="button" className={styles.btn} onClick={handleExportTemplate}>Export template</button>
                <span className={styles.hint} style={{ margin: 0 }}>Excel includes a required username dropdown for Feedback given by.</span>
              </div>
            </div>

            <div className={styles.importBlock}>
              <div className={styles.importBlockTitle}>Import template</div>
              <div className={styles.actions}>
                <button type="button" className={styles.btn} disabled={importing} onClick={() => excelInputRef.current?.click()}>
                  {importing ? 'Importing…' : 'Import template'}
                </button>
                <input ref={excelInputRef} className={styles.hidden} type="file" accept=".xlsx" onChange={(e) => handleImportExcel(e.target.files?.[0])} />
                <span className={styles.hint} style={{ margin: 0 }}>{lines.length} row(s) ready</span>
              </div>
            </div>

            <div className={styles.tableWrap}>
              <table className={styles.table}>
                <thead>
                  <tr>
                    <th>#</th>
                    <th>Module</th>
                    <th>Date</th>
                    <th>Severity</th>
                    <th>Raised by</th>
                    <th>Description</th>
                    <th>Images</th>
                    <th>Actions</th>
                  </tr>
                </thead>
                <tbody>
                  {lines.length === 0 ? (
                    <tr><td className={styles.empty} colSpan={8}>Import an Excel template to stage multiple feedback rows here.</td></tr>
                  ) : lines.map((row, index) => (
                    <tr key={row.id}>
                      <td>{index + 1}</td>
                      <td>{moduleName(row.module_id)}</td>
                      <td>{formatGivenAt(row.feedback_date)}</td>
                      <td>{row.priority}</td>
                      <td>{row.given_by}</td>
                      <td>{row.description}</td>
                      <td>
                        {row.images?.length ? (
                          <div className={styles.previews}>
                            {row.images.map((file, imageIndex) => (
                              <ImageThumb key={`${fileKey(file)}-${imageIndex}`} file={file} />
                            ))}
                          </div>
                        ) : '—'}
                      </td>
                      <td className={styles.actions}>
                        <button type="button" className={styles.btnDanger} onClick={() => setLines((prev) => prev.filter((item) => item.id !== row.id))}>Delete</button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>

            <div className={styles.panelBody} style={{ display: 'flex', justifyContent: 'flex-end', paddingInline: 0 }}>
              <button type="button" className={styles.btnPrimary} disabled={saving || !lines.length} onClick={handleBulkSubmit}>
                {saving ? 'Submitting…' : `Submit${lines.length ? ` (${lines.length})` : ''}`}
              </button>
            </div>
          </div>
        </div>
      )}
      {imagePreview ? (
        <ImageViewer
          url={imagePreview.url}
          name={imagePreview.original_filename}
          onClose={() => setImagePreview(null)}
        />
      ) : null}
    </>
  )

  if (editing) {
    return createPortal(
      <div className={`${styles.backdrop} ${styles.surveyBackdrop}`} role="presentation" onClick={onClose}>
        <div
          ref={formRef}
          className={`${styles.modal} ${styles.modalForm}`}
          role="dialog"
          aria-modal="true"
          aria-labelledby="feedback-edit-title"
          onClick={(event) => event.stopPropagation()}
        >
          <div className={styles.modalHead}>
            <div>
              <h2 id="feedback-edit-title">Feedback #{editItem.serial_no || editItem.id}</h2>
              <p>Update the original form values, then save.</p>
            </div>
            <button type="button" className={styles.btn} onClick={onClose}>Close</button>
          </div>
          {formInner}
        </div>
      </div>,
      document.body,
    )
  }

  return (
    <div ref={formRef} className={embedded ? styles.form : `${styles.page} ${styles.formPage}`}>
      {formInner}
    </div>
  )
}
