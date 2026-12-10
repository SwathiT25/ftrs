-- Apply manually as a deployment migration before deploying the matching API/UI.
-- This file is intentionally not called from startup and has not been applied here.
BEGIN;

ALTER TABLE app_feedback DROP CONSTRAINT IF EXISTS ck_app_feedback_page;
ALTER TABLE app_feedback ADD CONSTRAINT ck_app_feedback_page CHECK (
    page IN (
        '',
        'Instability Analysis',
        'News Media',
        'Social Media',
        'Social Monitoring',
        'ADS-B Data',
        'Satellite Imagery',
        'Report Generator',
        'Chat'
    )
);

COMMIT;
