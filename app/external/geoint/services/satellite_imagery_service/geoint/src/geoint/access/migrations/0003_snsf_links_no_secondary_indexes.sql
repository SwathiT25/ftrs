-- DuckDB cannot update two indexed columns of the same row inside one transaction ("Failed to delete all rows from index"), and
-- that error invalidates the whole database until the process restarts. snsf_links is tiny and is only ever read through its
-- primary key / the unique SNSF account id, so the two secondary indexes are removed and their columns stay freely updatable.
DROP INDEX idx_snsf_links_username;
DROP INDEX idx_snsf_links_approval;
