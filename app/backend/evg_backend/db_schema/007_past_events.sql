-- An event whose text refers to a date more than 60 days before the reports (a trial about a February killing, a 2017 decision) is a past event: it is labelled
-- with the date it refers to and kept out of the current list, counts and map unless asked for (refdate.py).
ALTER TABLE events ADD COLUMN IF NOT EXISTS ref_date date;
ALTER TABLE events ADD COLUMN IF NOT EXISTS past boolean NOT NULL DEFAULT false;
