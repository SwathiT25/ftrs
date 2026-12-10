"""Whitelisted mapping of News pipeline key -> source/translated table layout.

Mirrors platforms.py's PLATFORMS registry in spirit, but News data is split
across two tables (a read-only scraped-articles source table, and a separate
translated/tracking table keyed by source_id) rather than one table with
inline translated_X columns like Social Media's platforms.

Table/column/schema names here are the ONLY ones ever interpolated into SQL
(via psycopg2.sql.Identifier) -- never from request input -- so this list
doubles as the SQL-injection guard, same as PLATFORMS.

Each entry:
  label               : display name
  source_schema/table  : the read-only scraped-articles table (NEVER written to)
  translated_schema/table : the tracking/translation table (source_id -> source.id)
  id_col              : primary key column on the source table
  join_col            : column on the translated table referencing source.id
  site_col            : column on the SOURCE table holding the outlet/site name
                        (e.g. "BBC", "Reuters") for source-based filtering,
                        or None if this pipeline has no such column
  site_field_label    : UI label for the site filter
  url_col             : link back to the original article, on the source table
  posted_at_col       : timestamp column (on the source table) for date filtering/sorting
  language_col        : detected-language column, on the TRANSLATED table
  text_pairs          : list of {label, raw, translated} column pairs -- `raw` is on
                        the source table, `translated` is on the translated table
"""

from .news_site_groups import TRUSTED_SITE_GROUPS

NEWS_SOURCES = {
    "gdelt": {
        "label": "GDELT",
        "source_schema": "raw",
        "source_table": "scraped_articles",
        "translated_schema": "raw",
        "translated_table": "gdelt_translated",
        "id_col": "id",
        "join_col": "source_id",
        # GDELT's source table has no dedicated outlet/site column (only
        # globaleventid). Site filtering is simply unavailable for this
        # pipeline; the UI hides it cleanly via has_channel=False.
        "site_col": None,
        "site_field_label": None,
        "language_options": [
            {"value": "english", "label": "English"},
            {"value": "all", "label": "All"},
        ],
        "url_col": "sourceurl",
        "posted_at_col": "scraped_at",
        # scraped_at is never NULL and idx_scraped_articles_scraped_at_id is (scraped_at DESC, id DESC): order by exactly that (see news_service).
        "order_col": "scraped_at",
        "language_col": "detected_language",
        "text_pairs": [
            {"label": "Title", "raw": "article_title", "translated": "translated_title"},
            {"label": "Content", "raw": "article_content", "translated": "translated_content"},
        ],
    },
    "trusted": {
        "label": "Trusted Source",
        "source_schema": "raw",
        "source_table": "scraped_articles_trusted",
        "translated_schema": "raw",
        "translated_table": "trustedsource_translated",
        "id_col": "id",
        "join_col": "source_id",
        "site_col": "source",
        "site_field_label": "News Site",
        "language_options": [
            {"value": "english", "label": "English"},
            {"value": "all", "label": "All"},
        ],
        # Group source values under configured website domains.
        "site_groups": TRUSTED_SITE_GROUPS,
        # Include configured websites even when they have zero records.
        "site_groups_show_empty": True,
        "url_col": "sourceurl",
        "posted_at_col": "published_date",
        # Newest first by when it was scraped (idx_scraped_articles_trusted_scraped_at_id is (scraped_at DESC, id DESC)): ordering by published_date
        # (5% of rows have none, so NULLS LAST) cannot use an index and sorts every row. Dates and the shown time still use published_date.
        "order_col": "scraped_at",
        "language_col": "detected_language",
        "text_pairs": [
            {"label": "Title", "raw": "article_title", "translated": "translated_title"},
            {"label": "Content", "raw": "article_content", "translated": "translated_content"},
        ],
    },
}
