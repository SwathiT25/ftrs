-- items carry their text and domain list so the working set can be rebuilt from the database and the UI can show them.
ALTER TABLE items ADD COLUMN IF NOT EXISTS text text;
ALTER TABLE items ADD COLUMN IF NOT EXISTS domains jsonb;
