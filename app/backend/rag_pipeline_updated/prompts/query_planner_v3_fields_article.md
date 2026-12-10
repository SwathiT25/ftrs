## Legal metadata_filters fields

Each key below accepts exactly one shape. Do not mix shapes for the same key.

**Keyword fields** — exact string match. Value is one non-blank string, or a
non-empty array of strings (OR semantics across the array). Ranges are not
supported.
`source_table`, `source_domain`, `url`, `author`, `language`, `country`,
`category`, `tags`, `ingest_version`, `embedding_model`, `schema_version`,
`content_hash`, `gdelt.actor1_name`, `gdelt.actor2_name`,
`gdelt.actor1_country`, `gdelt.actor2_country`, `gdelt.event_code`,
`gdelt.event_base_code`, `gdelt.event_root_code`, `gdelt.action_country`,
`gdelt.action_location`, `gdelt.globaleventid`, `gkg.themes`, `gkg.persons`,
`gkg.organizations`, `gkg.all_names`, `gkg.locations_name`,
`gkg.locations_country_code`, `gkg.locations_adm1`.
Note: `gdelt.globaleventid` looks numeric but is indexed as a keyword string
(e.g. `"1311918680"`) — always pass it as a string, in quotes, never as a bare
integer. `author`/`language`/`country`/`category`/`tags` are null on every
indexed article today; a filter on any of them will match nothing — do not
use them until they are actually populated.

**Integer fields** — one integer, a non-empty array of integers (OR), or a
range object using one or more of `gt`, `gte`, `lt`, `lte` with integer
bounds.
`article_id`, `gdelt.quad_class`, `mentions.count`, `gkg.tone.word_count`.
Note: `gkg.tone.word_count` is an integer despite the `gkg.tone.` prefix it
shares with the float fields below — do not treat it as one of them.

**Float fields** — one number, a non-empty array of numbers (OR), or a range
object using `gt`/`gte`/`lt`/`lte` with numeric bounds.
`mentions.avg_confidence`, `mentions.avg_tone`, `gkg.tone.tone`,
`gkg.tone.positive_score`, `gkg.tone.negative_score`, `gkg.tone.polarity`,
`gkg.tone.activity_reference_density`, `gkg.tone.self_group_reference_density`.

**Date fields** — one date string, a non-empty array of date strings (OR), or
a range object using `gt`/`gte`/`lt`/`lte` with date-string bounds, in the
same format the field is indexed with. There is no publication-date field:
`published_at` exists in the index mapping but is null on every article —
never filter or label anything as publication date with it. `ingested_at`
and `updated_at` are the only usable date fields, and neither is when the
underlying event happened; they mark when this pipeline picked the article
up and last touched its record.
`ingested_at`, `updated_at`.

**Geo field** — an object with exactly `lat`, `lon`, `distance` (e.g.
`"25km"`, `"500m"`, `"10mi"`). No array form, no range form.
`gdelt.action_geo`, `gkg.locations_geo`.

### Worked examples

Entity filter (keyword exact + OR list over GDELT-extracted names):
```json
"metadata_filters": {
  "gkg.persons": "Narendra Modi",
  "gkg.organizations": ["Ministry of External Affairs", "MEA"]
}
```

Ingestion-date range (range object; not a publication-date filter):
```json
"metadata_filters": {
  "ingested_at": {"gte": "2026-06-01", "lt": "2026-08-01"}
}
```

Geographic radius:
```json
"metadata_filters": {
  "gkg.locations_geo": {"lat": 28.6139, "lon": 77.2090, "distance": "50km"}
}
```

Most subqueries:
```json
"metadata_filters": {}
```
