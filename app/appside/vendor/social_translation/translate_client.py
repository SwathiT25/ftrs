import logging
import time

import requests

from config import TRANSLATE_SERVICE_URL, TRANSLATE_TIMEOUT

logger = logging.getLogger("translation_pipeline.translate_client")

# Most failures seen in practice are the service's circuit breaker being open
# (tripped when Gemma - on a GPU shared with other, unrelated workloads on
# this box - occasionally exceeds its own timeout under contention). The
# breaker auto-clears after ~30s, so pausing and retrying succeeds far more
# often than failing the row outright. Delays are spaced to span that window.
RETRY_BACKOFF_SECONDS = [5, 20]


def translate_text(text, source_lang, target_lang, timeout=TRANSLATE_TIMEOUT):
    """Calls the translation service's /translate endpoint. Returns the full
    response dict (translated_text, detected_language, ...), or None if every
    attempt fails (logged, never raised) so one bad row doesn't abort the run.

    source_lang should be "auto" whenever the real source language isn't
    certain - passing a declared code makes the service trust it blindly
    (see app/pipeline/language_router.py: manual_source_lang_override skips
    its own detection entirely), which is exactly wrong when a stored
    language label might be mislabeled.

    timeout defaults to TRANSLATE_TIMEOUT (configured via .env, default 60s).
    Lower values cause faster failover to the retry path when the model is
    slow; the retry logic (RETRY_BACKOFF_SECONDS) handles transient slowness.
    """
    if not text or not text.strip():
        return None

    attempts = len(RETRY_BACKOFF_SECONDS) + 1
    for attempt in range(attempts):
        resp = None
        try:
            start_t = time.time()
            resp = requests.post(
                f"{TRANSLATE_SERVICE_URL}/translate",
                json={
                    "text": text,
                    "source_lang": source_lang or "auto",
                    "target_lang": target_lang,
                },
                timeout=timeout,
            )
            elapsed_ms = int((time.time() - start_t) * 1000)
            resp.raise_for_status()
            res = resp.json()
            if isinstance(res, dict):
                # Capture API latency field (e.g., 1063.86) or fallback to HTTP roundtrip elapsed_ms
                api_latency = res.get("latency") or res.get("latency_ms") or res.get("time_taken")
                if api_latency is not None:
                    try:
                        parsed = int(float(api_latency))
                        res["latency_ms"] = parsed if parsed > 0 else max(elapsed_ms, 1)
                    except Exception:
                        res["latency_ms"] = max(elapsed_ms, 1)
                else:
                    res["latency_ms"] = max(elapsed_ms, 1)
            return res
        except Exception as e:
            # Broadened from `requests.RequestException` to plain `Exception` -
            # a malformed/truncated response body (e.g. over a flaky VPN) can
            # raise a JSON-decode error that isn't always a RequestException
            # subclass depending on the requests/simplejson version, which
            # would otherwise crash the whole run instead of just this row.
            # type(e).__name__ + the raw response snippet (when we got one at
            # all) is what actually distinguishes "never got a response"
            # (connection/timeout) from "got one but couldn't parse it"
            # (truncated/corrupted body) - the two look identical as a bare
            # str(e) but need very different fixes.
            status = getattr(resp, "status_code", None)
            body_snippet = (resp.text[:200] if resp is not None else None)
            detail = f"{type(e).__name__}: {e} | status={status} | body={body_snippet!r}"
            if attempt == attempts - 1:
                logger.warning(f"Translation call failed after {attempts} attempts: {detail}")
                return None
            delay = RETRY_BACKOFF_SECONDS[attempt]
            logger.warning(
                f"Translation call failed (attempt {attempt + 1}/{attempts}): {detail} - retrying in {delay}s"
            )
            time.sleep(delay)
