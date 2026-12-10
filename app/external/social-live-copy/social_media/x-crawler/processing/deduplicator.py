"""Remove duplicate tweets (by id) and merge the sources that found them."""
import logging

log = logging.getLogger(__name__)


class Deduplicator:
    def __init__(self, existing_ids: set = None):
        # IDs already stored in the DB from previous runs
        self.existing_ids = set(existing_ids or [])

    def run(self, tweets: list, skip_existing: bool = True) -> list:
        unique: dict = {}
        for t in tweets:
            tid = t["id"]
            if tid in unique:
                # same tweet found via another keyword/profile -> merge sources
                for s in t.get("sources", []):
                    if s not in unique[tid]["sources"]:
                        unique[tid]["sources"].append(s)
            else:
                unique[tid] = t

        result = list(unique.values())
        if skip_existing:
            before = len(result)
            result = [t for t in result if t["id"] not in self.existing_ids]
            log.info("Skipped %d tweets already in DB", before - len(result))

        log.info("Dedup: %d in -> %d unique", len(tweets), len(result))
        return result
