"""Model wrapper: calls remote NER HTTP service when NER_SERVICE_URL is set,
otherwise loads ModernBERT NER locally once and runs length-sorted batches."""
import json
import logging
import os
import urllib.request

log = logging.getLogger("ner.model")


class NerModel:
    def __init__(self, model_id, batch_size=8, max_chars=0, device="auto",
                 service_url=None, api_key=None):
        self.model_id, self.batch_size, self.max_chars = model_id, batch_size, max_chars
        self.device = device
        self.service_url = (service_url if service_url is not None else os.getenv("NER_SERVICE_URL", "")).strip().rstrip("/")
        self.api_key = (api_key if api_key is not None else os.getenv("NER_API_KEY", "")).strip()
        self._pipe = None

    def _load(self):
        if self._pipe is None:
            import torch  # imported late so tests / --help work without torch
            from transformers import pipeline
            if self.device == "auto":
                dev = 0 if torch.cuda.is_available() else -1
            else:
                dev = -1 if self.device == "cpu" else int(self.device)
            log.info("loading %s on %s", self.model_id, "cpu" if dev < 0 else f"cuda:{dev}")
            self._pipe = pipeline("ner", model=self.model_id, aggregation_strategy="simple", device=dev)
        return self._pipe

    def _extract_remote(self, texts):
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        timeout = float(os.getenv("NER_SERVICE_TIMEOUT_S", "60"))
        url = f"{self.service_url}/v1/ner"
        all_results = []
        for i in range(0, len(texts), self.batch_size):
            chunk = texts[i : i + self.batch_size]
            payload = json.dumps({"texts": chunk}).encode("utf-8")
            req = urllib.request.Request(url, data=payload, headers=headers, method="POST")
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                body = json.loads(resp.read().decode("utf-8"))
            all_results.extend(body.get("results") or [[] for _ in chunk])
        return all_results

    def extract(self, sources):
        """sources: list[str] -> list[list[raw model spans]] (same order; '' -> [])."""
        out = [[] for _ in sources]
        idx = [i for i, s in enumerate(sources) if s and s.strip()]
        if not idx:
            return out
        idx.sort(key=lambda i: len(sources[i]))  # similar lengths together = less padding
        texts = [sources[i][: self.max_chars] if self.max_chars else sources[i] for i in idx]
        if self.service_url:
            res = self._extract_remote(texts)
        else:
            res = self._load()(texts, batch_size=self.batch_size)
        for i, r in zip(idx, res):
            out[i] = r
        return out
