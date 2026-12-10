-- Event date priority: the day the content says the event happened, when it names one; otherwise the day it was published (refdate.item_event_date).
ALTER TABLE items  ADD COLUMN IF NOT EXISTS event_date date;
ALTER TABLE items  ADD COLUMN IF NOT EXISTS event_date_basis text;      -- 'text' | 'published'
ALTER TABLE events ADD COLUMN IF NOT EXISTS event_date date;
ALTER TABLE events ADD COLUMN IF NOT EXISTS event_date_basis text;
CREATE INDEX IF NOT EXISTS events_event_date_idx ON events (event_date);
