-- A passage that unrelated pages share (teaser, sidebar, cookie line) is not a report about an event. items.shared_passage counts the other pages that
-- carried the same passage under a different headline; an event made only of such items is marked `stray` and left out of the UI.
ALTER TABLE items  ADD COLUMN IF NOT EXISTS shared_passage integer NOT NULL DEFAULT 0;
ALTER TABLE events ADD COLUMN IF NOT EXISTS stray boolean NOT NULL DEFAULT false;
