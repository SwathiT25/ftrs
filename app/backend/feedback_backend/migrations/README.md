# Feedback migration rollout

`002_feedback_page_options.sql` is a manual deployment migration. Do not apply it
from application startup: it widens `app_feedback.page`'s CHECK constraint so
the API can accept the newly added feedback page names.

For each environment, back up the database and apply this SQL once to the same
database used by the feedback backend **before** deploying the matching API and
frontend. The SQL is transactional and idempotent. Until it has been applied,
the old API/UI must remain deployed; otherwise new page selections can be
rejected by the database. This repository change does not apply the migration
to any database.
