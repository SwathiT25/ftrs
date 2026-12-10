"""Thin client for the bge-m3 embedding + rerank server (OpenAI/Cohere-compatible)."""
import time
from functools import lru_cache

import requests

from social_media_service.modules.social.application.config import EMBED


class EmbeddingClientError(RuntimeError):
    pass


def embed_texts(texts: list[str], retries: int = 3, timeout: int = 120) -> list[list[float]]:
    """Embed a batch of texts, preserving input order."""
    if not texts:
        return []
    url = EMBED.require_embed_url()  # raises ConfigError rather than posting to ""
    payload = {"model": EMBED.model, "input": texts}
    last_err = None
    for attempt in range(retries):
        try:
            resp = requests.post(url, json=payload, timeout=timeout)
            resp.raise_for_status()
            data = resp.json()["data"]
            if len(data) != len(texts):
                raise EmbeddingClientError(
                    f"embedding count mismatch: sent {len(texts)}, got {len(data)}"
                )
            data.sort(key=lambda d: d["index"])
            return [d["embedding"] for d in data]
        except Exception as e:  # noqa: BLE001 - retry on any transient failure
            last_err = e
            if attempt < retries - 1:
                time.sleep(2 * (attempt + 1))
    raise EmbeddingClientError(f"embedding request failed after {retries} attempts: {last_err}")


@lru_cache(maxsize=512)
def _embed_query_cached(text: str) -> tuple[float, ...]:
    return tuple(embed_texts([text])[0])


def embed_query(text: str) -> list[float]:
    """Cached by exact query text - within one process, repeated identical
    semantic_query strings (e.g. multiple retrieval tool calls sharing the
    same subquery text) hit the cache instead of re-embedding. functools.lru_cache
    is thread-safe (CPython guarantees this via an internal lock), so no
    extra locking is needed here.
    """
    return list(_embed_query_cached(text))


def rerank(query: str, documents: list[str], retries: int = 3, timeout: int = 60) -> list[dict]:
    """Returns [{"index": original_index, "relevance_score": float}, ...] sorted by score desc.

    Sends `EMBED.rerank_model`, NOT `EMBED.model` - the rerank endpoint is a
    different vLLM instance hosting a differently-named model, and sending the
    embedding model's name here 404s every call. See `EmbeddingConfig`.

    A 4xx is NOT retried. It means the request itself is unacceptable (wrong model
    name, oversized batch), so retrying identical bytes three times with backoff
    only adds ~6s of dead latency to a call that cannot succeed - which is how a
    wrong model name stayed invisible behind `build_evidence_pack`'s "degrade to
    RRF ordering" fallback. Connection errors and 5xx still retry.
    """
    if not documents:
        return []
    url = EMBED.require_rerank_url()
    payload = {"model": EMBED.rerank_model, "query": query, "documents": documents}
    last_err = None
    for attempt in range(retries):
        try:
            resp = requests.post(url, json=payload, timeout=timeout)
            resp.raise_for_status()
            results = resp.json()["results"]
            return [{"index": r["index"], "relevance_score": r["relevance_score"]} for r in results]
        except requests.HTTPError as e:
            status = getattr(e.response, "status_code", None)
            if status is not None and 400 <= status < 500:
                body = ""
                try:
                    body = (e.response.text or "")[:300]
                except Exception:  # noqa: BLE001 - detail is best-effort
                    pass
                raise EmbeddingClientError(
                    f"rerank rejected the request (HTTP {status}) for model "
                    f"{EMBED.rerank_model!r} at {url}: {body}"
                ) from e
            last_err = e
            if attempt < retries - 1:
                time.sleep(2 * (attempt + 1))
        except Exception as e:  # noqa: BLE001
            last_err = e
            if attempt < retries - 1:
                time.sleep(2 * (attempt + 1))
    raise EmbeddingClientError(f"rerank request failed after {retries} attempts: {last_err}")
