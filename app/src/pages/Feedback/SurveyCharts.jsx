import { useEffect, useState } from 'react'
import { createPortal } from 'react-dom'
import { Bar, BarChart, CartesianGrid, Cell, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import { listQuestionGroups, listSurveys, surveyAnswerText, toProperCase } from './api'
import styles from './customer.module.css'

const COLORS = ['#2563eb', '#ef4444', '#f59e0b', '#10b981', '#8b5cf6', '#06b6d4']
const PAGE_SIZE = 100

const CHOICE_SCALES = [
  ['Very Easy', 'Easy', 'Neutral', 'Difficult', 'Very Difficult'],
  ['Very Satisfied', 'Satisfied', 'Neutral', 'Dissatisfied', 'Very Dissatisfied'],
  ['Yes', 'Somewhat', 'No'],
]

function shortLabel(question) {
  const title = (question.title || '').trim()
  if (title) return title
  const prompt = (question.prompt || 'Question').trim()
  return prompt.length > 42 ? `${prompt.slice(0, 39)}…` : prompt
}

function formatRating(percent, avgScore, scoreMax) {
  if (percent == null) return ''
  const pct = Number.isInteger(percent) ? `${percent}%` : `${percent.toFixed(1)}%`
  if (avgScore == null || !scoreMax) return pct
  const score = Number.isInteger(avgScore) ? String(avgScore) : avgScore.toFixed(1)
  return `${pct} (${score} / ${scoreMax})`
}

function scaleFromOptions(question) {
  const options = question?.options || []
  const byLabel = new Map()
  if (question?.question_type === 'rating') {
    const values = options.map((option) => Number(option.value)).filter((value) => Number.isFinite(value))
    const max = values.length ? Math.max(...values) : 0
    options.forEach((option) => {
      const score = Number(option.value)
      if (option.label != null && Number.isFinite(score) && max) {
        byLabel.set(String(option.label), { score, max })
      }
    })
    return byLabel
  }
  if (question?.question_type === 'choice' && options.length) {
    const max = options.length
    options.forEach((label, index) => {
      byLabel.set(String(label), { score: max - index, max })
    })
  }
  return byLabel
}

function fallbackChoiceScore(label) {
  for (const scale of CHOICE_SCALES) {
    const index = scale.indexOf(label)
    if (index >= 0) return { score: scale.length - index, max: scale.length }
  }
  return null
}

function answerScore(answer, scale) {
  const score = Number(answer?.score)
  const max = Number(answer?.score_max)
  if (Number.isFinite(score) && Number.isFinite(max) && max > 0) return { score, max }
  const label = String(answer?.answer || '').trim()
  return scale?.get(label) || fallbackChoiceScore(label)
}

function summarize(scores) {
  if (!scores.length) return { percent: null, avgScore: null, scoreMax: null, count: 0 }
  const ratio = scores.reduce((sum, item) => sum + item.score / item.max, 0) / scores.length
  const percent = Math.round(ratio * 1000) / 10
  const maxes = new Set(scores.map((item) => item.max))
  const scoreMax = maxes.size === 1 ? [...maxes][0] : null
  const avgScore = scoreMax
    ? Math.round((scores.reduce((sum, item) => sum + item.score, 0) / scores.length) * 10) / 10
    : null
  return { percent, avgScore, scoreMax, count: scores.length }
}

function buildCategories(surveys, catalogue) {
  const scales = new Map()
  ;(catalogue || []).forEach((group) => {
    ;(group.questions || []).forEach((question) => {
      scales.set(question.id, scaleFromOptions(question))
    })
  })

  const groups = new Map()
  const overallScores = []
  surveys.forEach((row) => {
    ;(row.answers || []).forEach((answer) => {
      if (!surveyAnswerText(answer)) return
      const scored = answerScore(answer, scales.get(answer.question_id))
      if (!scored) return
      overallScores.push(scored)
      const name = toProperCase(answer.group || 'Survey')
      if (!groups.has(name)) groups.set(name, new Map())
      const questions = groups.get(name)
      const id = answer.question_id
      if (!questions.has(id)) {
        questions.set(id, {
          id,
          title: (answer.title || '').trim(),
          prompt: (answer.prompt || 'Question').trim(),
          scores: [],
        })
      }
      questions.get(id).scores.push(scored)
    })
  })

  const categories = [...groups.entries()].map(([name, questions]) => {
    const items = [...questions.values()].map((question) => {
      const summary = summarize(question.scores)
      return {
        ...question,
        ...summary,
        ratingLabel: formatRating(summary.percent, summary.avgScore, summary.scoreMax),
      }
    })
    return {
      name,
      questions: items,
      data: items.map((question) => ({
        label: shortLabel(question),
        prompt: question.prompt,
        title: question.title,
        rating: question.percent ?? 0,
        ratingLabel: question.ratingLabel,
      })),
    }
  })
  const overall = summarize(overallScores)
  return {
    categories,
    overall: {
      ...overall,
      ratingLabel: formatRating(overall.percent, overall.avgScore, overall.scoreMax),
    },
  }
}

async function loadMatchingSurveys(filters) {
  const items = []
  let page = 1
  let pages = 1
  do {
    const data = await listSurveys({ ...filters, page, page_size: PAGE_SIZE })
    items.push(...(data?.items || []))
    pages = Number(data?.pages) || 1
    page += 1
  } while (page <= pages && page <= 30)
  return items
}

function QuestionTip({ active, payload }) {
  if (!active || !payload?.length) return null
  const row = payload[0].payload
  return (
    <div className={styles.chartTip}>
      <strong>{row.prompt}</strong>
      <span>Rating {row.ratingLabel}</span>
    </div>
  )
}

function CategoryChart({ category }) {
  const [open, setOpen] = useState(false)
  return (
    <div className={styles.chart}>
      <h3
        className={styles.categoryName}
        onMouseEnter={() => setOpen(true)}
        onMouseLeave={() => setOpen(false)}
        onFocus={() => setOpen(true)}
        onBlur={() => setOpen(false)}
      >
        <button type="button" className={styles.categoryNameBtn} aria-expanded={open}>
          {category.name}
        </button>
        {open && (
          <div className={styles.categoryPop} role="tooltip">
            {category.questions.map((question) => (
              <p key={question.id}>
                {question.title && question.title !== question.prompt ? <strong>{question.title}</strong> : null}
                <span>{question.prompt}</span>
                {question.ratingLabel ? <span className={styles.categoryRating}>Rating {question.ratingLabel}</span> : null}
              </p>
            ))}
          </div>
        )}
      </h3>
      <ResponsiveContainer width="100%" height={240}>
        <BarChart data={category.data} margin={{ top: 8, right: 8, left: 0, bottom: 0 }}>
          <CartesianGrid strokeDasharray="3 3" vertical={false} />
          <XAxis dataKey="label" tick={{ fontSize: 11 }} interval={0} angle={-20} height={56} />
          <YAxis domain={[0, 100]} tick={{ fontSize: 11 }} tickFormatter={(value) => `${value}%`} width={44} />
          <Tooltip content={<QuestionTip />} />
          <Bar dataKey="rating" radius={[4, 4, 0, 0]} maxBarSize={48}>
            {category.data.map((entry, index) => (
              <Cell key={entry.prompt || index} fill={COLORS[index % COLORS.length]} />
            ))}
          </Bar>
        </BarChart>
      </ResponsiveContainer>
    </div>
  )
}

export default function SurveyCharts({ filters, onClose }) {
  const [categories, setCategories] = useState([])
  const [overall, setOverall] = useState(null)
  const [surveyCount, setSurveyCount] = useState(0)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')

  useEffect(() => {
    let cancelled = false
    if (filters?.match === 'none') {
      setSurveyCount(0)
      setCategories([])
      setOverall(null)
      setLoading(false)
      setError('')
      return undefined
    }
    setLoading(true)
    setError('')
    Promise.all([
      loadMatchingSurveys(filters),
      listQuestionGroups().catch(() => []),
    ])
      .then(([items, catalogue]) => {
        if (cancelled) return
        const built = buildCategories(items, catalogue)
        setSurveyCount(items.length)
        setCategories(built.categories)
        setOverall(built.overall)
      })
      .catch((err) => {
        if (!cancelled) setError(err.message || 'Could not load survey charts')
      })
      .finally(() => {
        if (!cancelled) setLoading(false)
      })
    return () => { cancelled = true }
  }, [filters])

  useEffect(() => {
    const onKey = (event) => {
      if (event.key === 'Escape') onClose()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onClose])

  return createPortal(
    <div className={`${styles.backdrop} ${styles.surveyBackdrop}`} role="presentation" onClick={onClose}>
      <div
        className={`${styles.modal} ${styles.modalCharts}`}
        role="dialog"
        aria-modal="true"
        aria-labelledby="survey-charts-title"
        onClick={(event) => event.stopPropagation()}
      >
        <div className={styles.modalHead}>
          <div>
            <h2 id="survey-charts-title">Survey charts</h2>
            <p>
              {loading
                ? 'Loading survey answers…'
                : `${surveyCount} ${surveyCount === 1 ? 'survey' : 'surveys'}. Hover a bar to see that question's rating.`}
            </p>
          </div>
          <button type="button" className={styles.btn} onClick={onClose}>Close</button>
        </div>
        {!loading && !error && (
          <div className={styles.stats}>
            <div className={styles.stat}>
              <span>Overall rating</span>
              <strong>{overall?.ratingLabel || '—'}</strong>
            </div>
          </div>
        )}
        {error && <div className={styles.err}>{error}</div>}
        {loading ? (
          <p className={styles.empty}>Loading…</p>
        ) : categories.length === 0 ? (
          <p className={styles.empty}>No survey answers match the current list.</p>
        ) : (
          <div className={styles.charts}>
            {categories.map((category) => (
              <CategoryChart key={category.name} category={category} />
            ))}
          </div>
        )}
      </div>
    </div>,
    document.body,
  )
}
