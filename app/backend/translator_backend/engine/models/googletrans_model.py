"""
Wraps the Node.js googletrans scraper (node_backend/translate_darinrowe.js) behind
BaseTranslator.

We run the subprocess via subprocess.run() inside asyncio.to_thread() rather than
asyncio.create_subprocess_exec() so a slow/hanging call doesn't block the whole
FastAPI event loop (which would stall every other in-flight request), AND so this
works regardless of the active asyncio event loop policy. create_subprocess_exec()
requires ProactorEventLoop on Windows and raises a bare NotImplementedError (empty
message, easy to misdiagnose as "no error") under WindowsSelectorEventLoopPolicy -
which uvicorn forces on Windows whenever --reload or --workers>1 is used, since its
reload supervisor needs Selector. subprocess.run() in a worker thread has no such
restriction and behaves the same under either loop.

Reminder: this is an unofficial scraper. It can be rate-limited or IP-blocked
by Google at any time. Treat failures here as expected and let the fallback
chain handle them - don't increase timeouts to "fix" flakiness, that just
makes bad requests slower.
"""
import asyncio
import json
import logging
import subprocess

from translator_backend.engine.core.config import get_settings, NODE_SCRIPT_PATH
from translator_backend.engine.models.base import BaseTranslator, TranslationResult

logger = logging.getLogger("translator_backend.engine.models.googletrans")


class GoogletransModel(BaseTranslator):
    name = "googletrans"

    def __init__(self):
        self._settings = get_settings()

    async def translate(
        self, text: str, source_lang: str, target_lang: str
    ) -> TranslationResult:
        src_lang = "auto" if source_lang in ("auto", "und", None, "") else source_lang
        payload = json.dumps({
            "text": text,
            "from": src_lang,
            "to": target_lang
        }, ensure_ascii=False).encode("utf-8")

        def _run() -> subprocess.CompletedProcess:
            return subprocess.run(
                ["node", str(NODE_SCRIPT_PATH)],
                input=payload,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=self._settings.googletrans_timeout_s,
            )

        try:
            result = await asyncio.to_thread(_run)
        except subprocess.TimeoutExpired:
            raise TimeoutError("googletrans subprocess timed out")

        if result.returncode != 0:
            raise RuntimeError(f"googletrans subprocess failed: {result.stderr.decode('utf-8', errors='replace').strip()}")

        raw_out = result.stdout.decode("utf-8", errors="replace").strip()
        if not raw_out:
            raise RuntimeError("googletrans returned empty response")

        try:
            output = json.loads(raw_out)
        except Exception as e:
            raise RuntimeError(f"googletrans invalid json output: {raw_out[:200]} ({e})")

        if "error" in output:
            raise RuntimeError(f"googletrans error: {output['error']}")

        return TranslationResult(
            translated_text=output.get("translated_text", ""),
            detected_language=output.get("detected_language"),
            corrected_text=output.get("corrected_text") or None,
            pronunciation=output.get("pronunciation") or None,
        )


    async def health_check(self) -> bool:
        try:
            result = await self.translate("hello", "en", "en")
            return bool(result.translated_text)
        except Exception:
            return False
