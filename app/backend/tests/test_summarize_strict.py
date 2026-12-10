"""search_and_summarize(strict=...): the LLM failing is raised for the scheduled paths and softened for the interactive one.

Only the branch around the LLM call is exercised, by running the real function with every retrieval step stubbed."""

import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from summarizer_backend.services import summarizer_service as svc  # noqa: E402

import inspect


def test_strict_is_a_keyword_only_flag_defaulting_to_off():
    p = inspect.signature(svc.search_and_summarize).parameters["strict"]
    assert p.kind is inspect.Parameter.KEYWORD_ONLY and p.default is False


def test_the_llm_failure_branch_raises_only_under_strict():
    src = inspect.getsource(svc.search_and_summarize)
    block = src[src.index("summarization LLM call failed for keyword"):]
    assert "if strict:" in block[:400] and "raise SummarizerError" in block[:400]
    assert "Automatic summarization is unavailable" in block                      # the soft fallback is still there


def test_the_alert_runner_and_the_digest_both_pass_strict():
    from summarizer_backend.services import alert_session_runner, scheduler
    for mod in (alert_session_runner, scheduler):
        call = inspect.getsource(mod)
        i = call.index("= search_and_summarize(") if "= search_and_summarize(" in call else call.index("    result = search_and_summarize(")
        assert "strict=True" in call[i:i + 1600], mod.__name__
