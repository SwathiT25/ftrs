import { useEffect, useState } from 'react'
import {
  archiveQuestion,
  archiveQuestionGroup,
  createQuestion,
  createQuestionGroup,
  listQuestionGroups,
  toProperCase,
  updateQuestion,
  updateQuestionGroup,
} from './api'
import styles from './customer.module.css'

const EMPTY_GROUP = { name: '', description: '', sort_order: 0, status: 'active' }
const EMPTY_RATING_OPTIONS = [
  { value: 5, label: '' },
  { value: 4, label: '' },
]
const EMPTY_QUESTION = {
  group_id: '',
  title: '',
  prompt: '',
  question_type: 'choice',
  options: ['', ''],
  sort_order: 0,
  status: 'active',
}

function stopToggle(event) {
  event.preventDefault()
  event.stopPropagation()
}

function optionList(values) {
  return (values || []).map((value) => String(value || '').trim()).filter(Boolean)
}

function ratingOptionList(values) {
  return (values || [])
    .map((entry) => ({
      value: Number(entry?.value),
      label: String(entry?.label || '').trim(),
    }))
    .filter((entry) => entry.label && Number.isFinite(entry.value) && entry.value >= 1)
}

function typeLabel(questionType) {
  if (questionType === 'text') return 'Written'
  if (questionType === 'rating') return 'Rating'
  return 'Choice'
}

function optionsLabel(question) {
  if (question.question_type === 'text') return '—'
  if (question.question_type === 'rating') {
    return (question.options || [])
      .map((opt) => `${opt.value} – ${opt.label}`)
      .join(' · ')
  }
  return (question.options || []).join(' · ')
}

function normalizeEditorOptions(questionType, options) {
  if (questionType === 'text') return ['', '']
  if (questionType === 'rating') {
    const rating = ratingOptionList(options)
    return rating.length >= 2 ? rating : EMPTY_RATING_OPTIONS.map((opt) => ({ ...opt }))
  }
  const choice = optionList(options)
  return choice.length >= 2 ? [...choice] : ['', '']
}

export default function SurveyQuestions() {
  const [groups, setGroups] = useState([])
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const [editor, setEditor] = useState(null)
  const [saving, setSaving] = useState(false)

  const load = async () => {
    setLoading(true)
    setError('')
    try {
      setGroups(await listQuestionGroups('all') || [])
    } catch (err) {
      setError(err.message || 'Failed to load survey questions')
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => { load() }, [])

  const openGroup = (row) => {
    setError('')
    setEditor({
      kind: 'group',
      row: row || null,
      form: row
        ? {
          name: row.name || '',
          description: row.description || '',
          sort_order: row.sort_order ?? 0,
          status: row.status || 'active',
        }
        : { ...EMPTY_GROUP },
    })
  }

  const openQuestion = (row, groupId) => {
    setError('')
    const active = groups.filter((group) => group.status === 'active')
    if (!row && !active.length) {
      setError('Create a subgroup before adding a question.')
      return
    }
    const questionType = row?.question_type || 'choice'
    setEditor({
      kind: 'question',
      row: row || null,
      form: row
        ? {
          group_id: String(row.group_id),
          title: row.title || '',
          prompt: row.prompt || '',
          question_type: questionType,
          options: normalizeEditorOptions(questionType, row.options),
          sort_order: row.sort_order ?? 0,
          status: row.status || 'active',
        }
        : {
          ...EMPTY_QUESTION,
          group_id: groupId ? String(groupId) : String(active[0].id),
          options: ['', ''],
        },
    })
  }

  const closeEditor = () => {
    if (!saving) setEditor(null)
  }

  const setForm = (patch) => {
    setEditor((prev) => (prev ? { ...prev, form: { ...prev.form, ...patch } } : prev))
  }

  const handleSubmit = async (event) => {
    event.preventDefault()
    if (!editor) return
    setSaving(true)
    setError('')
    try {
      if (editor.kind === 'group') {
        const body = {
          name: editor.form.name.trim(),
          description: editor.form.description.trim(),
          sort_order: Number(editor.form.sort_order) || 0,
          status: editor.form.status || 'active',
        }
        if (editor.row) await updateQuestionGroup(editor.row.id, body)
        else await createQuestionGroup(body)
      } else {
        const questionType = editor.form.question_type
        let options = []
        if (questionType === 'choice') {
          options = optionList(editor.form.options)
          if (options.length < 2) {
            setError('A choice question needs at least two options.')
            setSaving(false)
            return
          }
        } else if (questionType === 'rating') {
          options = ratingOptionList(editor.form.options)
          if (options.length < 2) {
            setError('A rating question needs at least two scored options.')
            setSaving(false)
            return
          }
          if (!editor.form.title.trim()) {
            setError('A rating question needs a short title.')
            setSaving(false)
            return
          }
        }
        const body = {
          group_id: Number(editor.form.group_id),
          title: editor.form.title.trim(),
          prompt: editor.form.prompt.trim(),
          question_type: questionType,
          options,
          sort_order: Number(editor.form.sort_order) || 0,
          status: editor.form.status || 'active',
        }
        if (!body.group_id) {
          setError('Select a subgroup.')
          setSaving(false)
          return
        }
        if (editor.row) await updateQuestion(editor.row.id, body)
        else await createQuestion(body)
      }
      setEditor(null)
      await load()
    } catch (err) {
      setError(err.message || 'Failed to save')
    } finally {
      setSaving(false)
    }
  }

  const handleArchiveGroup = async (group) => {
    if (!window.confirm(`Delete subgroup "${group.name}"? It will disappear from the feedback form. Questions already answered stay on past submissions.`)) return
    setError('')
    try {
      await archiveQuestionGroup(group.id)
      await load()
    } catch (err) {
      setError(err.message || 'Failed to delete subgroup')
    }
  }

  const handleArchiveQuestion = async (question) => {
    if (!window.confirm('Delete this question? It will disappear from the feedback form. Answers already saved stay on past submissions.')) return
    setError('')
    try {
      await archiveQuestion(question.id)
      await load()
    } catch (err) {
      setError(err.message || 'Failed to delete question')
    }
  }

  const setChoiceOption = (index, value) => {
    setEditor((prev) => {
      if (!prev) return prev
      const options = [...prev.form.options]
      options[index] = value
      return { ...prev, form: { ...prev.form, options } }
    })
  }

  const setRatingOption = (index, patch) => {
    setEditor((prev) => {
      if (!prev) return prev
      const options = prev.form.options.map((opt, i) => (
        i === index ? { ...opt, ...patch } : opt
      ))
      return { ...prev, form: { ...prev.form, options } }
    })
  }

  const addOption = () => {
    setEditor((prev) => {
      if (!prev || prev.form.options.length >= 12) return prev
      if (prev.form.question_type === 'rating') {
        const lowest = Math.min(...prev.form.options.map((opt) => Number(opt.value) || 1), 1)
        return {
          ...prev,
          form: {
            ...prev.form,
            options: [...prev.form.options, { value: Math.max(1, lowest - 1), label: '' }],
          },
        }
      }
      return { ...prev, form: { ...prev.form, options: [...prev.form.options, ''] } }
    })
  }

  const removeOption = (index) => {
    setEditor((prev) => {
      if (!prev || prev.form.options.length <= 2) return prev
      return { ...prev, form: { ...prev.form, options: prev.form.options.filter((_, i) => i !== index) } }
    })
  }

  return (
    <div className={styles.page}>
      <div className={styles.head}>
        <h1>Survey Questions</h1>
        <p>Create a subgroup, then add questions to it. Each active subgroup is its own accordion on the feedback form. Deleted questions stay listed here.</p>
      </div>
      {error && !editor && <div className={styles.err}>{error}</div>}
      <div className={styles.actions}>
        <button type="button" className={styles.btnPrimary} onClick={() => openGroup(null)}>Create subgroup</button>
        <button type="button" className={styles.btn} onClick={() => openQuestion(null)}>Create question</button>
      </div>

      {loading ? (
        <section className={styles.panel}><div className={styles.empty}>Loading…</div></section>
      ) : groups.length === 0 ? (
        <section className={styles.panel}><div className={styles.empty}>No subgroups yet. Create one, then add questions and their options.</div></section>
      ) : groups.map((group) => (
        <details key={group.id} className={styles.uxSubAccordion} open>
          <summary>
            <span>{toProperCase(group.name)}</span>
            <span className={styles.badge}>{group.status}</span>
            <span className={styles.uxAccordionMeta}>
              {(group.questions || []).length} question{(group.questions || []).length === 1 ? '' : 's'}
              <span className={styles.summaryActions}>
                <button type="button" className={styles.btn} onMouseDown={stopToggle} onClick={(event) => { stopToggle(event); openQuestion(null, group.id) }}>Add question</button>
                <button type="button" className={styles.btn} onMouseDown={stopToggle} onClick={(event) => { stopToggle(event); openGroup(group) }}>Edit</button>
                {group.status === 'active' && (
                  <button type="button" className={styles.btnDanger} onMouseDown={stopToggle} onClick={(event) => { stopToggle(event); handleArchiveGroup(group) }}>Delete</button>
                )}
              </span>
            </span>
          </summary>
          <div className={styles.uxSubBody}>
            {group.description ? <p className={styles.hint}>{group.description}</p> : null}
            <div className={styles.tableWrap}>
              <table className={styles.table}>
                <thead>
                  <tr>
                    <th>Question</th>
                    <th>Type</th>
                    <th>Options</th>
                    <th>Order</th>
                    <th>Status</th>
                    <th></th>
                  </tr>
                </thead>
                <tbody>
                  {(group.questions || []).length === 0 ? (
                    <tr><td className={styles.empty} colSpan={6}>No questions in this subgroup yet.</td></tr>
                  ) : group.questions.map((question) => (
                    <tr key={question.id}>
                      <td>
                        {question.title ? <strong>{question.title}</strong> : null}
                        {question.title ? <div className={styles.hint}>{question.prompt}</div> : question.prompt}
                        {question.code ? <div className={styles.hint}>code: {question.code}</div> : null}
                      </td>
                      <td>{typeLabel(question.question_type)}</td>
                      <td>{optionsLabel(question)}</td>
                      <td>{question.sort_order}</td>
                      <td><span className={styles.badge}>{question.status}</span></td>
                      <td className={styles.actions}>
                        <button type="button" className={styles.btn} onClick={() => openQuestion(question)}>Edit</button>
                        {question.status === 'active' && (
                          <button type="button" className={styles.btnDanger} onClick={() => handleArchiveQuestion(question)}>Delete</button>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        </details>
      ))}

      {editor && (
        <div className={styles.backdrop} onClick={closeEditor}>
          <form className={`${styles.modal} ${styles.modalNarrow}`} onClick={(event) => event.stopPropagation()} onSubmit={handleSubmit}>
            <div className={styles.head}>
              <h1>
                {editor.kind === 'group'
                  ? (editor.row ? 'Edit subgroup' : 'Create subgroup')
                  : (editor.row ? 'Edit question' : 'Create question')}
              </h1>
            </div>
            {error && <div className={styles.err}>{error}</div>}
            {editor.kind === 'group' ? (
              <>
                <label className={styles.field}>
                  <span className={styles.label}>Name</span>
                  <input className={styles.control} required value={editor.form.name} onChange={(event) => setForm({ name: event.target.value })} />
                </label>
                <label className={styles.field} style={{ marginTop: 10 }}>
                  <span className={styles.label}>Additional Information</span>
                  <textarea className={styles.area} value={editor.form.description} onChange={(event) => setForm({ description: event.target.value })} />
                </label>
              </>
            ) : (
              <>
                <label className={styles.field}>
                  <span className={styles.label}>Subgroup</span>
                  <select className={styles.control} required value={editor.form.group_id} onChange={(event) => setForm({ group_id: event.target.value })}>
                    <option value="">Select subgroup</option>
                    {groups.map((group) => (
                      <option key={group.id} value={group.id}>
                        {toProperCase(group.name)}{group.status === 'archived' ? ' (archived)' : ''}
                      </option>
                    ))}
                  </select>
                </label>
                <label className={styles.field} style={{ marginTop: 10 }}>
                  <span className={styles.label}>Type</span>
                  <select
                    className={styles.control}
                    value={editor.form.question_type}
                    onChange={(event) => {
                      const question_type = event.target.value
                      setForm({
                        question_type,
                        options: normalizeEditorOptions(question_type, editor.form.options),
                        title: question_type === 'rating' ? editor.form.title : editor.form.title,
                      })
                    }}
                  >
                    <option value="choice">Choice</option>
                    <option value="rating">Rating</option>
                    <option value="text">Written answer</option>
                  </select>
                </label>
                {editor.form.question_type === 'rating' && (
                  <label className={styles.field} style={{ marginTop: 10 }}>
                    <span className={styles.label}>Short title</span>
                    <input
                      className={styles.control}
                      required
                      value={editor.form.title}
                      placeholder="e.g. Source Diversity"
                      onChange={(event) => setForm({ title: event.target.value })}
                    />
                  </label>
                )}
                <label className={styles.field} style={{ marginTop: 10 }}>
                  <span className={styles.label}>Question</span>
                  <textarea className={styles.area} required value={editor.form.prompt} onChange={(event) => setForm({ prompt: event.target.value })} />
                </label>
                {editor.form.question_type === 'choice' && (
                  <div className={styles.field} style={{ marginTop: 10 }}>
                    <span className={styles.label}>Options</span>
                    <div className={styles.optionList}>
                      {editor.form.options.map((option, index) => (
                        <div key={index} className={styles.optionRow}>
                          <input
                            className={styles.control}
                            value={option}
                            placeholder={`Option ${index + 1}`}
                            onChange={(event) => setChoiceOption(index, event.target.value)}
                          />
                          <button type="button" className={styles.btn} disabled={editor.form.options.length <= 2} onClick={() => removeOption(index)}>Remove</button>
                        </div>
                      ))}
                    </div>
                    <button type="button" className={styles.btn} style={{ marginTop: 6 }} disabled={editor.form.options.length >= 12} onClick={addOption}>Add option</button>
                  </div>
                )}
                {editor.form.question_type === 'rating' && (
                  <div className={styles.field} style={{ marginTop: 10 }}>
                    <span className={styles.label}>Options (score + label)</span>
                    <div className={styles.optionList}>
                      {editor.form.options.map((option, index) => (
                        <div key={index} className={styles.optionRow}>
                          <input
                            className={styles.control}
                            type="number"
                            min="1"
                            max="99"
                            style={{ maxWidth: 72 }}
                            value={option.value}
                            onChange={(event) => setRatingOption(index, { value: event.target.value })}
                          />
                          <input
                            className={styles.control}
                            value={option.label}
                            placeholder="Label"
                            onChange={(event) => setRatingOption(index, { label: event.target.value })}
                          />
                          <button type="button" className={styles.btn} disabled={editor.form.options.length <= 2} onClick={() => removeOption(index)}>Remove</button>
                        </div>
                      ))}
                    </div>
                    <button type="button" className={styles.btn} style={{ marginTop: 6 }} disabled={editor.form.options.length >= 12} onClick={addOption}>Add option</button>
                  </div>
                )}
              </>
            )}
            <label className={styles.field} style={{ marginTop: 10 }}>
              <span className={styles.label}>Order</span>
              <input
                className={styles.control}
                type="number"
                min="0"
                max="9999"
                value={editor.form.sort_order}
                onChange={(event) => setForm({ sort_order: event.target.value })}
              />
            </label>
            {editor.row && (
              <label className={styles.field} style={{ marginTop: 10 }}>
                <span className={styles.label}>Status</span>
                <select className={styles.control} value={editor.form.status} onChange={(event) => setForm({ status: event.target.value })}>
                  <option value="active">active</option>
                  <option value="archived">archived</option>
                </select>
              </label>
            )}
            <div className={styles.actions} style={{ marginTop: 14, justifyContent: 'flex-end' }}>
              <button type="button" className={styles.btn} onClick={closeEditor}>Cancel</button>
              <button type="submit" className={styles.btnPrimary} disabled={saving}>{saving ? 'Saving…' : 'Save'}</button>
            </div>
          </form>
        </div>
      )}
    </div>
  )
}
