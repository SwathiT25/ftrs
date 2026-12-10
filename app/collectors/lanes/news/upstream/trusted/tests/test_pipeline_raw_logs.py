import logging
import unittest
from unittest.mock import patch

import backend.pipeline_logger as pipeline_logger


class PipelineRawLogTests(unittest.TestCase):
    @patch("backend.postgres_integration.write_pipeline_log")
    def test_pipeline_events_are_mirrored_to_postgres(self, write_pipeline_log):
        run = pipeline_logger.PipelineRunLogger("crawl")
        run._logger = None

        with patch.object(pipeline_logger, "RAW_DB_LOG_ENABLED", True):
            run._write(logging.ERROR, "crawl failed")

        write_pipeline_log.assert_called_once_with(
            run_id=run.run_id,
            pipeline_name="crawl",
            level="ERROR",
            message=f"[{run.run_id[:8]}] crawl | crawl failed",
        )
