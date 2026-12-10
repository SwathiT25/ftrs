"""Write results to output/ as JSON (full) and JSONL (one tweet per line)."""
import json
import logging
from datetime import datetime
from pathlib import Path

log = logging.getLogger(__name__)


class JsonExporter:
    def __init__(self, output_dir: str = "output"):
        self.output_dir = Path(output_dir)
        self.output_dir.mkdir(parents=True, exist_ok=True)

    def export(self, tweets: list, profiles: list = None) -> Path:
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")

        json_path = self.output_dir / f"tweets_{stamp}.json"
        payload = {
            "exported_at": datetime.now().isoformat(),
            "tweet_count": len(tweets),
            "profiles": profiles or [],
            "tweets": tweets,
        }
        json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

        jsonl_path = self.output_dir / f"tweets_{stamp}.jsonl"
        with jsonl_path.open("w", encoding="utf-8") as f:
            for t in tweets:
                f.write(json.dumps(t, ensure_ascii=False) + "\n")

        log.info("Exported %d tweets -> %s", len(tweets), json_path)
        return json_path
