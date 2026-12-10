"""Translator backend.

Owns ``/api/translator``. Not a translation engine of its own -- a thin proxy
to the standalone Social_Monitoring project's already-working multi-model
translation service (Gemma / IndicTrans2 / Qwen / Googletrans fallback
chain). See ``translator_backend/config.py`` for the upstream base URL.
"""
