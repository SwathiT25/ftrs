-- Duplicate-report control. A "report" is one distinct article from one outlet; the same page fetched again (any run, any lane) and the same passage
-- copied across unrelated pages must not count again. These keys let the worker compare a new arrival with everything already stored.
ALTER TABLE articles ADD COLUMN IF NOT EXISTS url_key   text;    -- normalised URL (host + path + non-tracking query), the identity of the page
ALTER TABLE articles ADD COLUMN IF NOT EXISTS title_key text;    -- headline without the outlet suffix, lower-cased
ALTER TABLE articles ADD COLUMN IF NOT EXISTS dup_of    text;    -- for a dropped duplicate: the article_id that was kept
ALTER TABLE items    ADD COLUMN IF NOT EXISTS text_hash text;    -- md5 of the normalised passage text
CREATE INDEX IF NOT EXISTS articles_url_key_idx ON articles (url_key);
CREATE INDEX IF NOT EXISTS items_text_hash_idx  ON items (text_hash);
