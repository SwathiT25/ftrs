"""English -> Chinese keyword translation (UTF-8, cached on disk).

Order: already-Chinese -> manual override -> cache -> Google -> MyMemory fallback.
Returns None if every engine fails (caller skips the keyword instead of
searching Baidu with English text).
"""
import json
import re
import threading
import time
from pathlib import Path

CJK = re.compile(r"[\u4e00-\u9fff]")


class Translator:
    def __init__(self, config_dir, logger, run_logger):
        self.logger = logger
        self.run_logger = run_logger
        self.cache_path = Path(config_dir) / "translation_cache.json"
        self.overrides = self._load(Path(config_dir) / "translation_overrides.json")
        self.cache = self._load(self.cache_path)
        self._dirty = False
        self._net_lock = threading.Lock()      # one translation request at a time (Google rate limit)
        self._engines = []
        try:
            from deep_translator import GoogleTranslator
            self._engines.append(("google", GoogleTranslator(source="auto", target="zh-CN")))
        except Exception as e:
            self.logger.warning("Google translator unavailable: %s", e)
        try:
            from deep_translator import MyMemoryTranslator
            self._engines.append(("mymemory", MyMemoryTranslator(source="en-GB", target="zh-CN")))
        except Exception as e:
            self.logger.warning("MyMemory translator unavailable: %s", e)
        if not self._engines:
            self.run_logger.warning("No translator available")

    @staticmethod
    def _load(path):
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return {}

    def to_chinese(self, keyword):
        key = keyword.strip().lower()
        if CJK.search(keyword):
            return keyword
        if key in self.overrides:
            return self.overrides[key]
        if key in self.cache:
            return self.cache[key]
        with self._net_lock:
            if key in self.cache:              # another worker translated it while we waited
                return self.cache[key]
            for name, engine in self._engines:
                for attempt in range(1, 3):
                    try:
                        zh = (engine.translate(keyword) or "").strip()
                        if zh:
                            self.cache[key] = zh
                            self._dirty = True
                            time.sleep(1.0)
                            return zh
                        break
                    except Exception as e:
                        self.logger.warning("%s translate attempt %d failed for %r: %s",
                                            name, attempt, keyword, str(e)[:100])
                        time.sleep(3 * attempt)
        self.run_logger.increment_translation_failures()
        self.run_logger.warning("Translation failed - keyword skipped")
        return None

    def save(self):
        if self._dirty:
            self.cache_path.write_text(
                json.dumps(self.cache, ensure_ascii=False, indent=2), encoding="utf-8")
            self._dirty = False