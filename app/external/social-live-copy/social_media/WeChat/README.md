WeChat Official Account Article Collection

Apify-Based Automated Collection Pipeline

Project: WeChat Social Media Data Collection
Collection source: Public WeChat Official Account articles
Technology: Python, Apify Actor API
Actor: dami_studio/wechat-articles-scraper
Monitoring duration: 24 hours
Keyword configuration: 50 keywords
Collection format: JSON

1. Project Overview

This project provides an automated Python-based collection pipeline for discovering and collecting publicly accessible WeChat Official Account articles using the Apify platform.

The pipeline searches configured keywords, retrieves article metadata and available article content, downloads the Actor dataset, removes duplicate records, and saves the results in structured JSON files.

The generated JSON files can be provided to the frontend/backend development team for ingestion into the organisation's application.

Main capabilities

Automated keyword-based article discovery.

Batch-based collection.

Article title and account information.

Publication date and author information, when available.

Article URL and available article content.

Markdown content.

Available article images and GIF-related media.

Available hyperlinks and metadata.

Duplicate detection.

Monthly JSON output organisation.

Automated 24-hour monitoring.

Scope: This pipeline is intended for publicly accessible and authorised WeChat Official Account content. It does not collect private accounts, private groups, or Moments content.

2. Project Directory Structure

apify_wechat_browser/
│
├── config/
│   ├── config.json
│   ├── keywords.json
│   └── test_keywords.json
│
├── output/
│   └── YYYY-MM/
│       ├── wechat_articles.json
│       ├── run_summaries.json
│       │
│       ├── by_batch/
│       │   └── Individual batch JSON files
│       │
│       └── by_keyword/
│           └── Keyword-specific JSON files
│
├── storage/
│   ├── state.json
│   └── test_state.json
│
├── logs/
│
├── .env
├── .env.example
├── requirements.txt
├── wechat_apify_pipeline.py
└── README.md

Directory and file descriptions

Directory/File

Purpose

config/

Keyword and collection configuration

output/

Collected article JSON files

output/YYYY-MM/

Monthly collection outputs

by_batch/

Individual batch collection results

by_keyword/

Keyword-organised article results

storage/

Collection checkpoints and progress

logs/

Execution logs

.env

Actual Apify API token; private file

.env.example

Example environment configuration

requirements.txt

Python dependencies

wechat_apify_pipeline.py

Main collection script

README.md

Project documentation

The checkpoint files are maintained by the collection script. They preserve collection progress between runs.

3. Prerequisites

The following are required:

Windows 10/11 or a compatible operating system.

Python installed.

Internet connectivity.

Access to the organisation's Apify account.

Valid Apify API token.

Access to the configured Apify Actor.

Python dependencies are listed in requirements.txt.

4. Initial Setup

Step 1: Extract the project ZIP

Extract the project into the desired working directory.

Example:

C:\Projects\apify_wechat_browser

Open the extracted folder in VS Code or PowerShell.

Step 2: Create a virtual environment

python -m venv .venv

Activate it:

.venv\Scripts\Activate.ps1

Step 3: Install dependencies

pip install -r requirements.txt

Step 4: Configure the Apify API token

Create a .env file in the project root.

Add:

APIFY_TOKEN=YOUR_ORGANIZATION_APIFY_TOKEN

Replace the placeholder with the organisation-approved Apify API token.

The script loads this token through python-dotenv and uses it to authenticate with Apify.

Credential security:

Do not commit .env to GitHub.

Do not include the actual .env in a publicly shared ZIP.

Share credentials only through an organisation-approved secure method.

The organisation's token should be used only with appropriate authorisation.

Step 5: Verify the script

Run:

python -m py_compile wechat_apify_pipeline.py

If there are no syntax errors, proceed to testing.

5. Apify Configuration

The pipeline uses the following Actor:

dami_studio/wechat-articles-scraper

The Actor input is configured in:

config/config.json

Current configuration

Parameter

Value

Article content

Enabled

HTML

Disabled

Images

Enabled

Markdown

Enabled

Search mode

search

Only new articles

Disabled

Reset monitor

Disabled

Resolve article URLs

Enabled

Maximum items

10,000

Maximum results per input

100

These maximum values are limits, not guaranteed result counts. Actual results depend on the Actor, source availability, and subscription.

Content extraction

The pipeline requests:

Article text (contentText)

Markdown (contentMarkdown)

Images (images)

Hyperlinks (links)

Article metadata

Not every article necessarily contains all fields. Author information, hyperlinks, images, and video metadata may be unavailable for some articles.

6. Keyword Configuration

The production keyword list is maintained in:

config/keywords.json

The current configuration contains 50 enabled keywords covering China, India-China relations, Pakistan, Myanmar, Bangladesh, Nepal, Sri Lanka, Maldives, Taiwan, the South China Sea, Indo-Pacific affairs, and related regional topics.

To modify the keywords:

Open config/keywords.json.

Add, remove, or update the required keywords.

Save the file.

Restart the collection script if it is already running.

The collection script reads the configured keyword list when it starts.

7. Batch Processing Configuration

The current configuration is:

Parameter

Value

Total keywords

50

Keywords per batch

5

Total batches per cycle

10

Delay between batches

10–15 seconds

Delay between completed cycles

60 minutes

Monitoring duration

24 hours

Collection sequence

The 50 keywords are divided into 10 batches.

Each batch is submitted as one Apify Actor run.

Example:

Cycle 1
│
├── Batch 1: Keywords 1–5
├── Batch 2: Keywords 6–10
├── Batch 3: Keywords 11–15
├── Batch 4: Keywords 16–20
├── Batch 5: Keywords 21–25
├── Batch 6: Keywords 26–30
├── Batch 7: Keywords 31–35
├── Batch 8: Keywords 36–40
├── Batch 9: Keywords 41–45
└── Batch 10: Keywords 46–50
       │
       ▼
Save JSON outputs
       │
       ▼
Wait 60 minutes
       │
       ▼
Start next cycle

The 60-minute waiting period starts after the entire collection cycle finishes.

The pipeline is configured to continue until the 24-hour monitoring period ends.

8. Running the Collector

Option A: Run one complete production cycle

python wechat_apify_pipeline.py --once

This processes all 50 production keywords in 10 batches and exits after the complete rotation.

Option B: Run the 24-hour automated collector

python wechat_apify_pipeline.py

This starts the automated 24-hour monitoring workflow.

The pipeline:

Loads the production keywords.

Divides them into batches of five.

Executes the Apify Actor for each batch.

Downloads the completed dataset.

Saves the batch JSON.

Updates the monthly master JSON.

Removes duplicates from the monthly master.

Waits 60 minutes after the completed cycle.

Starts the next cycle.

Stops after the monitoring period.

Option C: Run a smaller test

python wechat_apify_pipeline.py --once --test-three

This uses config/test_keywords.json and a separate test checkpoint.

It does not replace the production keyword configuration or production checkpoint.

Option D: Run for a custom duration

Example:

python wechat_apify_pipeline.py --hours 6

This runs the monitoring workflow for six hours.

9. Output Files and JSON Structure

The primary output file is:

output/YYYY-MM/wechat_articles.json

This is the monthly master JSON file containing deduplicated article records.

Other output files

Output

Description

wechat_articles.json

Monthly master collection

run_summaries.json

Collection cycle and batch execution summaries

by_batch/

Individual Actor batch results

by_keyword/

Article records organised by keyword

Article data fields

The Actor may return fields such as:

Field

Description

title

Article title

accountName

WeChat Official Account name

publishedAt

Publication date

author

Article author, if available

articleUrl

Article URL

permanentUrl

Permanent article URL, if available

contentText

Extracted article text

contentMarkdown

Article content in Markdown

images

Available article images

links

Extracted hyperlinks

videoIds

Available video identifiers

summary

Article summary, if available

query

Search keyword associated with the record

The pipeline also adds _pipeline metadata for collection tracking.

Note: The Actor's returned fields are preserved. Optional fields may be empty or absent depending on the article and extraction result. The frontend ingestion process should handle missing values.

10. Duplicate Detection and Data Preservation

The pipeline checks article identifiers and URLs to avoid adding duplicate articles to the monthly master JSON.

Deduplication uses available identifiers, including:

Article key.

WeChat business ID, message ID, and article index.

Stable article URLs.

Title, account, and publication date as a fallback.

Previously collected records are preserved.

Individual batch files retain their batch results, while the monthly master contains unique records.

Records without reliable identifying information cannot always be deduplicated perfectly.

Difference between batch records and new records

The number of records returned by an Actor run may differ from the number of new records added to the monthly master.

For example, an Actor may return 73 records, but if those articles already exist in the monthly master, the number of newly added records can be zero.

This is expected behaviour when duplicate detection is working.

11. Frontend / Backend Integration

The collector and frontend ingestion process are separate components.

Data flow

Apify Actor
     |
     v
Python Collection Pipeline
     |
     v
Dataset Download
     |
     v
JSON Processing and Deduplication
     |
     v
Monthly Master JSON
     |
     v
Frontend / Backend Ingestion
     |
     v
Application Database
     |
     v
Frontend Display

The primary file intended for ingestion is:

output/YYYY-MM/wechat_articles.json

The frontend/backend team can read this file and map the available article fields to the application's database schema.

The collection pipeline does not directly insert records into the frontend or application database. Integration is handled separately by the development team.

Recommended ingestion considerations

Use a stable article identifier to avoid repeated imports.

Handle missing author, image, and hyperlink fields.

Preserve article publication dates.

Store article text and Markdown separately if required.

Track the date/time of ingestion.

Support incremental updates using the article identifiers.

Validate the JSON structure before ingestion.

12. Apify Subscription and API Token Renewal

The pipeline authenticates using the organisation-provided Apify API token stored in .env.

Example:

APIFY_TOKEN=YOUR_ORGANIZATION_APIFY_TOKEN

The script reads this value whenever it starts.

Subscription renewal

The organisation's Apify subscription is expected to renew on 2 December 2026.

If the subscription renews successfully and the existing API token remains valid:

No Python code change is required.

No new token needs to be added merely because the subscription renewed.

The script will continue using the same token.

Apify usage and billing will be associated with the account owning that token.

If the organisation rotates or replaces the API token, update the .env file with the new approved token and restart the script.

Important: Subscription renewal and API token renewal are different. The subscription renewal date does not guarantee that a token will automatically be replaced or that the account's usage limits will change in a particular way. Confirm the account's status and available usage with the Apify account administrator.

13. Operational Requirements

For uninterrupted 24-hour execution:

Keep the computer switched on.

Maintain an active internet connection.

Keep the PowerShell process running.

Avoid closing the terminal.

Avoid putting the computer into sleep or hibernation.

Monitor the execution logs and Apify account usage.

If the computer shuts down or the process is terminated, the monitoring run will stop.

Checkpoint behaviour

The production checkpoint is maintained in:

storage/state.json

The test checkpoint is maintained separately in:

storage/test_state.json

The script uses the saved checkpoint to maintain collection progress when restarted, subject to the checkpoint logic implemented in the script.

For a fresh collection state, handle checkpoint files deliberately rather than deleting them without checking the current progress.

A continuously running process on a suitable server or scheduled cloud environment can be considered for longer-term deployment.

14. Troubleshooting

Issue

Suggested action

Missing API token

Check .env and the APIFY_TOKEN variable

Authentication failure

Verify that the token is valid and authorised

Actor failure

Check Apify run status and logs

Empty dataset

Check Actor output and keyword search results

Missing article text

Check content extraction status and Actor settings

Duplicate records

Review deduplication identifiers and monthly master

Python dependency error

Activate .venv and install requirements.txt

Script stopped

Review logs and restart the collector

Token or subscription issue

Contact the organisation's Apify administrator

15. Handover Checklist

Before sharing the project:

Main Python script included.

config/config.json included.

config/keywords.json included.

config/test_keywords.json included.

requirements.txt included.

README.md included.

.env.example included.

Actual .env excluded from the ZIP.

Existing JSON sample outputs included, if required.

run_summaries.json included for execution history.

Organisation-approved token-sharing arrangement confirmed.

Frontend ingestion team provided with the JSON field structure.

The .venv/ directory, __pycache__/, and temporary debugging scripts do not need to be included in the handover ZIP.

16. Current Collection Status

The initial test executions were completed successfully.

Verified results

Metric

Verified result

Test keywords in latest test

3

Latest Actor run status

SUCCEEDED

Records downloaded in latest test

73

Records with text or Markdown in latest test

72

Monthly master records

93

Monthly master JSON

Verified

Understanding the 93-record master

The monthly master currently contains 93 unique records from previously collected and recovered collection data.

The latest test Actor run returned 73 records. These records were already represented in the monthly master, so the latest run added zero new unique records.

This is expected because the pipeline preserves existing records and avoids adding duplicates.

The 93-record monthly master is an existing test/collection dataset. It should be treated as a sample for frontend ingestion, not as a guarantee of future collection volume.

24-hour production status

The initial test execution was successful. A complete 24-hour production monitoring run has not yet been verified.

The 24-hour workflow is configured in the script and should be validated through a full production execution.

17. Project Handover Summary

This project provides an automated, batch-based WeChat public article collection workflow using the Apify Actor API.

The Python collector handles keyword searches, dataset retrieval, JSON generation, and duplicate detection.

The monthly master JSON is the primary output for the frontend/backend ingestion team.

The collection process is configured to operate continuously for 24 hours, subject to Apify account availability, subscription usage, internet connectivity, and computer/server uptime.

Primary execution command

python wechat_apify_pipeline.py

Primary ingestion file

output/YYYY-MM/wechat_articles.json

End of document