import styles from './Feedback.module.css'

function FormHelpBody({ showTracking = false }) {
  return (
    <>
        <ol className={styles.helpSteps}>
          <li>
            Optionally open <strong>Survey questions</strong> at the top. Each subgroup
            is open so the questions saved under Survey Questions are visible.
            Every survey field is optional.
          </li>
          <li>
            Pick the <strong>Module</strong> at the top of the form. A module is required before you can submit.
            Under <strong>FEEDBACK ENTRY</strong>, set the <strong>Date</strong> and time (Raised by is your signed-in name).
          </li>
          <li>
            Write the <strong>Issue / Discription</strong> first — the problem or observation you want tracked.
            Then set the <strong>Severity</strong>, attach images, and click <strong>Submit</strong> on that same row.
            Or click the form and paste a screenshot with Ctrl+V. Each submission gets its own serial number.
          </li>
          <li>
            For many rows at once, use the <strong>import</strong> icon at the top of the page.
            Export a template, pick <strong>Feedback given by</strong> from the username dropdown in Excel (required),
            import the file, then Submit.
          </li>
          {showTracking && (
            <li>
              Track what you sent under <strong>Feedback List</strong> (your own rows) or <strong>Feedback List-SPOC</strong>. Survey charts are on Feedback List-SPOC.
            </li>
          )}
        </ol>
        <p className={styles.helpTakeaway}>
          In short: optional survey ratings and text above, then the issue, then severity and images — Submit for one row,
          or import for a multi-row Excel batch.
        </p>
    </>
  )
}

function SpocHelpBody() {
  return (
    <>
        <ol className={styles.helpSteps}>
          <li>
            Use the toolbar to filter by <strong>Modules</strong>, <strong>Raised by</strong>,
            <strong>Severities</strong>, <strong>Statuses</strong>, and entry date range.
            Search matches observation text.
          </li>
          <li>
            Click a column header to sort. Survey text cells expand when you click them.
            Deadline and resolution remarks appear for SPOC tracking.
          </li>
          <li>
            <strong>Survey charts</strong> and <strong>Export Excel</strong> use the same filters
            selected above — set the filters first, then open charts or export.
          </li>
        </ol>
        <p className={styles.helpTakeaway}>
          In short: filter the list, review rows and survey answers, then use Survey charts or Export Excel
          on the current filter.
        </p>
    </>
  )
}

/**
 * How-to for Feedback Form or Feedback List-SPOC. Pages open this in a popup;
 * the Help rail still shows the form guide as a page.
 */
export default function HelpGuide({
  showTracking = false,
  popup = false,
  topic = 'form',
} = {}) {
  const isSpoc = topic === 'spoc'
  const body = isSpoc ? <SpocHelpBody /> : <FormHelpBody showTracking={showTracking} />
  if (popup) return body
  return (
    <div className={styles.helpPage}>
      <div className={styles.helpHead}>
        <h1>Help</h1>
        <p>{isSpoc ? 'Short guide for Feedback List-SPOC.' : 'Short guide for the Feedback Form.'}</p>
      </div>

      <section className={styles.helpSection}>
        <h2>{isSpoc ? 'How to use Feedback List-SPOC' : 'How to use the Feedback Form'}</h2>
        {body}
      </section>
    </div>
  )
}
