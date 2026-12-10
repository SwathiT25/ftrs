from apscheduler.schedulers.blocking import BlockingScheduler

from collectors.snap_spotlight_extractor import (
    run_spotlight_extractor
)


scheduler = BlockingScheduler(timezone="UTC")


scheduler.add_job(
    run_spotlight_extractor,
    trigger="interval",
    minutes=30,
    max_instances=1,
    coalesce=True
)


print("Metadata scheduler started.")
print("Metadata extraction runs every 30 minutes.")


run_spotlight_extractor()

scheduler.start()
