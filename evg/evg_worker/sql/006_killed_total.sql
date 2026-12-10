-- events.killed is one figure. killed_total marks it as a running total reported by the article (an outbreak or year toll), not the deaths of one incident.
ALTER TABLE events ADD COLUMN IF NOT EXISTS killed_total boolean NOT NULL DEFAULT false;
