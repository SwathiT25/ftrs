## Legal metadata_filters fields

Each key below accepts exactly one shape. Do not mix shapes for the same key.

**Keyword fields** — exact string match. Value is one non-blank string, or a
non-empty array of strings (OR semantics across the array). Ranges are not
supported.
`chunk_id`, `sourceurl`, `source_domain`, `heading_source`, `content_hash`,
`chunker_version`, `embedding_model`, `gdelt.actor1_name`, `gdelt.actor2_name`,
`gdelt.actor1_country`, `gdelt.actor2_country`, `gdelt.event_code`,
`gdelt.event_base_code`, `gdelt.event_root_code`, `gdelt.action_country`,
`gdelt.action_location`, `risk.event_type`, `risk.threat_level`, `risk.region`,
`risk.state`, `risk.city`.
Note: `risk.*` fields are present on only ~11% of indexed documents. A filter
on `risk.*` excludes the other ~89% of the corpus entirely—use it only when
the subquery is itself risk-specific, and never combine it with another rare
filter in the same subquery.

**Integer fields** — one integer, a non-empty array of integers (OR), or a
range object using one or more of `gt`, `gte`, `lt`, `lte` with integer
bounds.
`article_id`, `globaleventid`, `chunk_number`, `chunk_count`, `gdelt.quad_class`.

**Float fields** — one number, a non-empty array of numbers (OR), or a range
object using `gt`/`gte`/`lt`/`lte` with numeric bounds.
`risk.risk_score`, `risk.future_risk`.

**Date fields** — one date string, a non-empty array of date strings (OR), or
a range object using `gt`/`gte`/`lt`/`lte` with date-string bounds, in the
same format the field is indexed with. There is no publication-date field:
`scraped_at` and `indexed_at` are the only date fields, and neither is when
the underlying event happened.
`scraped_at`, `indexed_at`.

**Geo field** — an object with exactly `lat`, `lon`, `distance` (e.g.
`"25km"`, `"500m"`, `"10mi"`). No array form, no range form.
`gdelt.action_geo`.

### Worked examples

Actor + country filter (keyword exact + OR list):
```json
"metadata_filters": {
  "gdelt.actor1_country": "IND",
  "gdelt.event_code": ["190", "191"]
}
```

Date range + score threshold (range objects):
```json
"metadata_filters": {
  "scraped_at": {"gte": "2026-06-01", "lt": "2026-08-01"},
  "risk.risk_score": {"gte": 60}
}
```

Geographic radius:
```json
"metadata_filters": {
  "gdelt.action_geo": {"lat": 28.6139, "lon": 77.2090, "distance": "50km"}
}
```

Most subqueries:
```json
"metadata_filters": {}
```
