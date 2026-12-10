content = open("collector.py", encoding="utf-8").read()

anchor1 = "from utils.TruthSocialPipelineLogger import TruthSocialPipelineLogger\n"
assert content.count(anchor1) == 1, "import anchor not found or not unique -- aborting, file untouched"
content = content.replace(
    anchor1,
    anchor1 + "from utils.truthsocial_db_insert import insert_all\n"
)

anchor2 = """        if status != "ok":
            logger.warning(f"Run flagged as \x27{status}\x27 -- see run_summary for details.")
            audit("run_flagged_low_yield", status=status, posts_total=len(all_results))
"""
assert content.count(anchor2) == 1, "summary anchor not found or not unique -- aborting, file untouched"

db_block = """        # Push this run\x27s posts straight into the DB -- no more separate
        # `python -m utils.truthsocial_db_insert` step. A DB failure here is
        # logged but never fails the run: the JSON output already succeeded
        # and stays the source of truth either way.
        try:
            db_counts = insert_all()
            run_summary["db_insert"] = db_counts
            logger.info(
                f"DB sync: {db_counts[\x27inserted_or_updated\x27]} upserted, "
                f"{db_counts[\x27skipped_missing_id\x27]} skipped (missing post_id)"
            )
        except Exception as db_exc:
            logger.error(f"DB sync failed (JSON output is still intact): {db_exc}")
            run_summary["db_insert"] = {"error": str(db_exc)}

"""
content = content.replace(anchor2, db_block + anchor2)

with open("collector.py", "w", encoding="utf-8") as f:
    f.write(content)

print("Patched collector.py successfully.")
