import json
import logging
from datetime import datetime
from pathlib import Path

from acled_client import get_access_token, fetch_acled_page


BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
LOG_DIR = BASE_DIR / "logs"
CHECKPOINT_FILE = DATA_DIR / "historical_checkpoint.json"

DATA_DIR.mkdir(exist_ok=True)
LOG_DIR.mkdir(exist_ok=True)


logging.basicConfig(
    filename=LOG_DIR / "acled_pipeline.log",
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
)

logger = logging.getLogger(__name__)


BATCH_SIZE = 5000


def load_checkpoint():
    if not CHECKPOINT_FILE.exists():
        return {
            "next_cursor": 0,
            "total_records": 0,
            "batches_completed": 0,
            "status": "not_started",
        }

    with open(CHECKPOINT_FILE, "r", encoding="utf-8") as f:
        return json.load(f)


def save_checkpoint(checkpoint):
    temp_file = CHECKPOINT_FILE.with_suffix(".tmp")

    with open(temp_file, "w", encoding="utf-8") as f:
        json.dump(checkpoint, f, ensure_ascii=False, indent=2)

    temp_file.replace(CHECKPOINT_FILE)


def save_batch(records, batch_number, cursor):
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")

    output_file = DATA_DIR / (
        f"acled_historical_batch_{batch_number:05d}_{timestamp}.json"
    )

    output = {
        "batch_number": batch_number,
        "cursor": cursor,
        "record_count": len(records),
        "retrieved_at": datetime.now().isoformat(),
        "data": records,
    }

    with open(output_file, "w", encoding="utf-8") as f:
        json.dump(output, f, ensure_ascii=False, indent=2)

    return output_file


def run_historical_backfill():
    start_time = datetime.now()

    logger.info("ACLED historical backfill started")

    checkpoint = load_checkpoint()

    cursor = checkpoint.get("next_cursor", 0)
    total_records = checkpoint.get("total_records", 0)
    batches_completed = checkpoint.get("batches_completed", 0)

    print("ACLED historical backfill")
    print("--------------------------------")
    print(f"Starting cursor: {cursor}")
    print(f"Previously saved records: {total_records}")
    print(f"Previously completed batches: {batches_completed}")
    print()

    try:
        access_token = get_access_token()

        while True:
            print(f"Requesting cursor: {cursor}")

            response = fetch_acled_page(
                access_token,
                cursor=cursor,
                limit=BATCH_SIZE,
            )

            if not isinstance(response, dict):
                raise ValueError("Unexpected ACLED API response format")

            if not response.get("success"):
                raise RuntimeError(
                    f"ACLED API returned unsuccessful response: {response}"
                )

            records = response.get("data", [])

            if not isinstance(records, list):
                raise ValueError("ACLED response 'data' is not a list")

            if not records:
                print("No records returned. Backfill completed.")
                logger.info("No records returned. Backfill completed.")
                break

            batches_completed += 1
            total_records += len(records)

            output_file = save_batch(
                records,
                batches_completed,
                cursor,
            )

            next_cursor = response.get("next_cursor")

            print(
                f"Batch {batches_completed}: "
                f"{len(records)} records | "
                f"Total: {total_records}"
            )

            print(f"Saved: {output_file}")

            logger.info(
                "Batch %s completed | cursor=%s | records=%s | total=%s",
                batches_completed,
                cursor,
                len(records),
                total_records,
            )

            # Save checkpoint only AFTER the batch has been successfully
            # written to disk.
            checkpoint = {
                "next_cursor": next_cursor,
                "total_records": total_records,
                "batches_completed": batches_completed,
                "status": "running",
                "updated_at": datetime.now().isoformat(),
            }

            save_checkpoint(checkpoint)

            if next_cursor is None:
                print()
                print("No next cursor returned.")
                print("Historical backfill completed.")
                break

            cursor = next_cursor

        checkpoint = {
            "next_cursor": None,
            "total_records": total_records,
            "batches_completed": batches_completed,
            "status": "completed",
            "completed_at": datetime.now().isoformat(),
        }

        save_checkpoint(checkpoint)

        duration = datetime.now() - start_time

        logger.info(
            "ACLED historical backfill completed | records=%s | batches=%s | duration=%s",
            total_records,
            batches_completed,
            duration,
        )

        print()
        print("================================")
        print("HISTORICAL BACKFILL COMPLETED")
        print("================================")
        print(f"Total records: {total_records}")
        print(f"Total batches: {batches_completed}")
        print(f"Duration: {duration}")
        print(f"Checkpoint: {CHECKPOINT_FILE}")

    except Exception as e:
        logger.exception("ACLED historical backfill failed")

        checkpoint["next_cursor"] = cursor
        checkpoint["total_records"] = total_records
        checkpoint["batches_completed"] = batches_completed
        checkpoint["status"] = "failed"
        checkpoint["error"] = str(e)
        checkpoint["updated_at"] = datetime.now().isoformat()

        save_checkpoint(checkpoint)

        print()
        print("ACLED historical backfill FAILED.")
        print(f"Error: {e}")
        print(f"Checkpoint saved: {CHECKPOINT_FILE}")

        raise


if __name__ == "__main__":
    run_historical_backfill()