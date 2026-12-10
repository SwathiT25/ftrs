"""DB-backed WeChat logs service (reads public.platform_log_entries)."""

from socialmon_backend.services.db_log_reader import install_db_logs

PIPELINE_LABELS = {
    "wechat_apify_scraper": "WeChat Apify Scraper",
    "wechat": "WeChat Scraper",
}


def get_log_metadata():
    return {
        "years": [],
        "pipelines": [
            {"value": "wechat_apify_scraper", "label": "WeChat Apify Scraper"},
        ],
    }


def get_logs(
    pipeline: str = "all",
    year: str | None = None,
    month: str | None = None,
    day: str | None = None,
    hour: int | None = None,
    level: str | None = None,
    search: str | None = None,
    page: int = 1,
):
    return {
        "pipeline": pipeline,
        "page": page,
        "page_size": 100,
        "total_pages": 1,
        "total_events": 0,
        "returned_events": 0,
        "is_truncated": False,
        "events": [],
    }


install_db_logs(
    globals(),
    "wechat",
    labels=PIPELINE_LABELS,
    always_list=("wechat_apify_scraper",),
)
