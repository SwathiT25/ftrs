import { useEffect, useMemo, useState } from 'react'
import { authFetch } from '../../auth/api'
import { listQuestionGroups, toProperCase } from './api'
import styles from './Feedback.module.css'

const ENDPOINT = '/api/feedback'
const MAX_TEXT_CHARS = 4000
const MAX_IMAGE_BYTES = 5 * 1024 * 1024 // 5MB source file; backend's data-URL cap is sized for this

/** Mirrors the module names in src/data/modules.js. */
const PAGE_OPTIONS = ['News Media', 'Social Media', 'ADS-B Data', 'Satellite Imagery']

function optionKey(option) {
  if (option && typeof option === 'object') return `${option.value}:${option.label}`
  return String(option)
}

/**
 * Analyst feedback App Survey. Catalogue subgroups drive the survey questions;
 * page, issue report, and screenshot stay on this form.
 */
export default function AnalystSurvey() {
  const [groups, setGroups] = useState([])
  const [answers, setAnswers] = useState({})
  const [page, setPage] = useState('')
  const [hasIssue, setHasIssue] = useState(false)
  const [issue, setIssue] = useState('')
  const [screenshot, setScreenshot] = useState('')
  const [errors, setErrors] = useState({})
  const [submitting, setSubmitting] = useState(false)
  const [submitted, setSubmitted] = useState(null)
  const [submitError, setSubmitError] = useState(null)

  useEffect(() => {
    listQuestionGroups().then(setGroups).catch(() => setGroups([]))
  }, [])

  const questionsById = useMemo(() => {
    const map = new Map()
    for (const group of groups) {
      for (const question of group.questions || []) {
        map.set(question.id, question)
      }
    }
    return map
  }, [groups])

  const setAnswer = (questionId, value) => {
    setAnswers((prev) => ({ ...prev, [questionId]: value }))
    setErrors((prev) => {
      const next = { ...prev }
      delete next[questionId]
      delete next.length
      return next
    })
  }

  const clearForm = () => {
    setAnswers({})
    setPage('')
    setHasIssue(false)
    setIssue('')
    setScreenshot('')
    setErrors({})
    setSubmitError(null)
  }

  const validate = () => {
    const found = {}
    if (hasIssue && !issue.trim()) {
      found.issue = 'Describe the problem so someone can act on it.'
    }
    const textAnswers = Object.entries(answers)
      .filter(([id]) => questionsById.get(Number(id))?.question_type === 'text')
      .map(([, value]) => String(value || ''))
    const tooLong = [issue, ...textAnswers].some((text) => text.length > MAX_TEXT_CHARS)
    if (tooLong) {
      found.length = `Please keep answers under ${MAX_TEXT_CHARS.toLocaleString()} characters.`
    }
    return found
  }

  const handleScreenshotChange = (event) => {
    const file = event.target.files?.[0]
    event.target.value = ''
    if (!file) return
    if (!file.type.startsWith('image/')) {
      setErrors((prev) => ({ ...prev, screenshot: 'Please choose an image file.' }))
      return
    }
    if (file.size > MAX_IMAGE_BYTES) {
      setErrors((prev) => ({ ...prev, screenshot: 'Image must be under 5 MB.' }))
      return
    }
    const reader = new FileReader()
    reader.onload = () => {
      setScreenshot(reader.result)
      setErrors((prev) => {
        const next = { ...prev }
        delete next.screenshot
        return next
      })
    }
    reader.readAsDataURL(file)
  }

  const handleSubmit = async (event) => {
    event.preventDefault()
    const found = validate()
    setErrors(found)
    if (Object.keys(found).length) return

    setSubmitting(true)
    setSubmitError(null)
    try {
      const answerPayload = Object.entries(answers)
        .map(([questionId, answer]) => ({
          question_id: Number(questionId),
          answer: String(answer ?? '').trim(),
        }))
        .filter((entry) => entry.question_id && entry.answer)

      const result = await authFetch(ENDPOINT, {
        method: 'POST',
        body: JSON.stringify({
          page,
          has_issue: hasIssue,
          issue: hasIssue ? issue.trim() : '',
          screenshot,
          answers: answerPayload,
        }),
      })

      setSubmitted({ id: result?.id ?? true })
      clearForm()
    } catch (err) {
      setSubmitError(err.message || String(err))
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <div className={styles.page}>
      {submitted && (
        <div className={`${styles.notice} ${styles.noticeOk}`} role="status">
          Thanks — your app survey was saved.
          <button type="button" className={styles.linkBtn} onClick={() => setSubmitted(null)}>
            Send another
          </button>
        </div>
      )}

      {!submitted && (
        <form className={styles.form} onSubmit={handleSubmit} noValidate>
          <p className={styles.sectionHeading}>Application experience</p>

          <fieldset className={styles.field}>
            <legend className={styles.label}>Which page is this feedback about?</legend>
            <div className={styles.choiceRow}>
              {PAGE_OPTIONS.map((option) => (
                <label key={option} className={styles.choice}>
                  <input
                    type="radio"
                    name="fb-page"
                    checked={page === option}
                    onChange={() => setPage(option)}
                  />
                  {option}
                </label>
              ))}
            </div>
          </fieldset>

          {groups.map((group) => {
            const questions = group.questions || []
            if (!questions.length) return null
            const isFirst = groups[0]?.id === group.id
            return (
              <div key={group.id}>
                {!isFirst && (
                  <p className={styles.sectionHeading}>{toProperCase(group.name)}</p>
                )}
                {isFirst && group.name !== 'Application experience' && (
                  <p className={styles.sectionHeading}>{toProperCase(group.name)}</p>
                )}
                {questions.map((question) => {
                  if (question.question_type === 'choice') {
                    return (
                      <fieldset key={question.id} className={styles.field}>
                        <legend className={styles.label}>{question.prompt}</legend>
                        <div className={styles.choiceRow}>
                          {(question.options || []).map((option) => (
                            <label key={optionKey(option)} className={styles.choice}>
                              <input
                                type="radio"
                                name={`q-${question.id}`}
                                checked={answers[question.id] === option}
                                onChange={() => setAnswer(question.id, option)}
                              />
                              {option}
                            </label>
                          ))}
                        </div>
                      </fieldset>
                    )
                  }
                  if (question.question_type === 'rating') {
                    const ratingIndex = questions
                      .filter((entry) => entry.question_type === 'rating')
                      .findIndex((entry) => entry.id === question.id)
                    return (
                      <fieldset key={question.id} className={styles.field}>
                        <legend className={styles.label}>
                          {ratingIndex + 1}. {question.title || question.prompt}
                        </legend>
                        {question.title ? <p className={styles.prompt}>{question.prompt}</p> : null}
                        <div className={styles.choiceRow}>
                          {(question.options || []).map((option) => (
                            <label key={optionKey(option)} className={styles.choice}>
                              <input
                                type="radio"
                                name={`q-${question.id}`}
                                checked={answers[question.id] === option.label}
                                onChange={() => setAnswer(question.id, option.label)}
                              />
                              {option.value} – {option.label}
                            </label>
                          ))}
                        </div>
                      </fieldset>
                    )
                  }
                  const isLastText = question.code === 'shortcomings'
                    || (question.question_type === 'text' && questions.filter((q) => q.question_type === 'text').at(-1)?.id === question.id)
                  return (
                    <div key={question.id} className={styles.field}>
                      <label htmlFor={`fb-${question.id}`} className={styles.label}>
                        {question.prompt}
                      </label>
                      <textarea
                        id={`fb-${question.id}`}
                        rows={4}
                        className={styles.textarea}
                        value={answers[question.id] || ''}
                        onChange={(e) => setAnswer(question.id, e.target.value)}
                        placeholder="Optional"
                      />
                      {isLastText && (
                        <div className={styles.upload}>
                          {screenshot ? (
                            <div className={styles.uploadPreview}>
                              <img src={screenshot} alt="Attached screenshot" />
                              <button type="button" className={styles.linkBtn} onClick={() => setScreenshot('')}>
                                Remove image
                              </button>
                            </div>
                          ) : (
                            <div className={styles.uploadPick}>
                              <span className={styles.uploadBtn}>Attach a screenshot (optional)</span>
                              <input
                                className={styles.fileOverlay}
                                type="file"
                                accept="image/*"
                                onChange={handleScreenshotChange}
                              />
                            </div>
                          )}
                          {errors.screenshot && <p className={styles.fieldError}>{errors.screenshot}</p>}
                        </div>
                      )}
                    </div>
                  )
                })}

                {isFirst && (
                  <fieldset className={styles.field}>
                    <legend className={styles.label}>
                      Did you experience any problems or errors while using the application?
                    </legend>
                    <div className={styles.choiceRow}>
                      <label className={styles.choice}>
                        <input
                          type="radio"
                          name="fb-has-issue"
                          checked={!hasIssue}
                          onChange={() => { setHasIssue(false); setIssue('') }}
                        />
                        No
                      </label>
                      <label className={styles.choice}>
                        <input
                          type="radio"
                          name="fb-has-issue"
                          checked={hasIssue}
                          onChange={() => setHasIssue(true)}
                        />
                        Yes — please describe
                      </label>
                    </div>
                    {hasIssue && (
                      <>
                        <textarea
                          id="fb-issue"
                          rows={4}
                          className={`${styles.textarea} ${errors.issue ? styles.inputError : ''}`}
                          value={issue}
                          onChange={(e) => {
                            setIssue(e.target.value)
                            setErrors((prev) => {
                              const next = { ...prev }
                              delete next.issue
                              return next
                            })
                          }}
                          placeholder="Which page, what you expected, and what happened instead."
                          aria-label="Describe the problem"
                          aria-invalid={Boolean(errors.issue)}
                        />
                        {errors.issue && <p className={styles.fieldError}>{errors.issue}</p>}
                      </>
                    )}
                  </fieldset>
                )}
              </div>
            )
          })}

          {errors.length && <p className={styles.fieldError}>{errors.length}</p>}

          {submitError && (
            <div className={`${styles.notice} ${styles.noticeError}`} role="alert">
              {submitError}
            </div>
          )}

          <div className={styles.actions}>
            <button type="submit" className={styles.submitBtn} disabled={submitting}>
              {submitting ? 'Sending…' : 'Submit feedback'}
            </button>
            <button
              type="button"
              className={styles.resetBtn}
              onClick={clearForm}
              disabled={submitting}
            >
              Clear
            </button>
          </div>
        </form>
      )}
    </div>
  )
}
