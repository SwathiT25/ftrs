"""JSON extraction + Pydantic validation with a bounded retry loop.

Yukta doesn't enforce structured/JSON output natively, so the contract is
enforced here: parse the model's text, validate against a Pydantic model,
and on failure send one corrective follow-up per attempt rather than
silently accepting malformed output.
"""
import json
import re

from pydantic import BaseModel, ValidationError

_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.DOTALL)


class ContractValidationError(RuntimeError):
    """Raised when the agent could not produce a valid contract after retries."""


class LLMBackendError(RuntimeError):
    """Raised when the model backend itself failed - refused connection, timeout, crash -
    as opposed to responding with malformed content.

    Distinct from ContractValidationError on purpose. `Agent.invoke()` collapses both
    cases into the same return type: on success it returns the response text, but on
    failure it returns `result.get("error", ...)` - a plain string, not raised, not
    empty, indistinguishable from real model output by shape alone. That string doesn't
    parse as JSON, so it looked exactly like a schema violation: three retries against a
    server refusing every connection (~36s of pointless waiting), then a message telling
    the user to rephrase their perfectly good question.

    The fix is to not rely on `invoke()`'s collapsed return value at all - see
    `_generate()` below, which calls `agent.run()` directly and checks its explicit
    `success` flag.
    """


def _generate(agent, prompt: str, reset_conversation: bool) -> str:
    """Gets one raw completion from `agent`, distinguishing a backend failure from
    actual model output.

    Deliberately calls `agent.run()` directly rather than `agent.invoke()`.
    `invoke(use_llm=True)` collapses two different situations into the same plain string:
    on success it returns the response text; on failure (refused connection, timeout,
    crash) it returns `result.get("error", ...)` - also a plain string, not raised, and
    not reliably distinguishable from real output by shape alone. That collapsed string
    doesn't parse as JSON, so a dead backend was previously indistinguishable from the
    model producing malformed JSON, and got the same three retries and the same
    "rephrase your question" message.

    `run()` returns the explicit dict this is built from - `{"success": bool, "error":
    str, ...}` - so failure is checked directly instead of inferred from text shape.
    """
    result = agent.run(user_message=prompt, reset_conversation=reset_conversation)
    if not result.get("success", True) and "response" not in result:
        raise LLMBackendError(
            f"the model backend call failed: {result.get('error', 'unknown error')}"
        )
    text = result.get("response", "")
    if not text or not str(text).strip():
        raise LLMBackendError(
            "the model backend returned no output - it is most likely unreachable, "
            "overloaded, or has crashed; check LLM_BASE_URL"
        )
    return text


def extract_json(text: str) -> dict:
    match = _FENCE_RE.search(text)
    candidate = match.group(1) if match else text
    candidate = candidate.strip()
    # Fallback: grab the outermost {...} span if there's leading/trailing prose.
    if not candidate.startswith("{"):
        start = candidate.find("{")
        end = candidate.rfind("}")
        if start != -1 and end != -1:
            candidate = candidate[start:end + 1]
    return json.loads(candidate)


def run_structured(agent, prompt: str, schema: type[BaseModel], max_attempts: int = 3) -> BaseModel:
    """Gets a completion via `_generate()`, parses + validates the JSON response against
    `schema`, retrying with a corrective message on a malformed (but present) response.

    A backend failure (`LLMBackendError`) is NOT retried here - it propagates on the
    first attempt. Retrying a refused connection three times just burns ~30s confirming
    what attempt 1 already showed; the caller decides how to report an outage.

    EVERY attempt resets the conversation (`reset_conversation=True`), including retries.
    This used to reset only on attempt 1, relying on `Agent.run()`'s conversation history
    to carry the original prompt + the model's own malformed response forward so the
    corrective message ("your previous response was...") made sense in context. But
    `auto_save_chat_history=False` (required on every agent - see researcher.py) routes
    the agent onto its plain `self.messages` list fallback, which has no token-based
    trimming (only a 1000-*message* cap) - so with `reset_conversation=False` on retries,
    each attempt's actual API call carried the full original prompt PLUS every prior
    malformed response, compounding on every retry. A Synthesis/Verifier call with a
    large evidence pack that was borderline on attempt 1 could blow straight past the
    model's context window by attempt 2 or 3, with no error until it did. Resetting every
    attempt keeps each one self-contained and roughly prompt-sized instead of growing -
    the corrective text is folded into a fresh prompt (original + correction) rather than
    depended on conversation memory to supply the original context.
    """
    last_error = None

    for attempt in range(1, max_attempts + 1):
        if attempt == 1:
            current_prompt = prompt
        else:
            current_prompt = (
                f"{prompt}\n\n"
                "Your previous response was not valid JSON matching the required schema. "
                f"Error: {last_error}\n\nRespond again with ONLY the corrected JSON object, "
                "no prose, no markdown fences. Do not mention this error, the correction, or "
                "the schema inside any field's value (e.g. a text/reply field) - every field "
                "value must contain only real content meant for the end user, never meta-commentary "
                "about the fix itself."
            )
        raw = _generate(agent, current_prompt, reset_conversation=True)

        try:
            data = extract_json(raw)
            return schema.model_validate(data)
        except (json.JSONDecodeError, ValidationError) as e:
            last_error = e

    raise ContractValidationError(
        f"failed to produce a valid '{schema.__name__}' contract after {max_attempts} attempts: {last_error}"
    )
