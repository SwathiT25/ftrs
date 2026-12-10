"""Deterministic, stdlib-only guardrails for the news chat pipeline.

This module is intentionally import-safe without any LLM, embedding, or
network dependencies.  All classification and sanitization uses Python regex
and keyword matching only.

Intent families
---------------
* **general** — harmless conversational intents: greetings, identity,
  capabilities/help, thanks, goodbye, simple small talk.  A concise safe
  response is returned directly.
* **refusal** — clearly unsafe direct requests: prompt-injection / system-
  prompt extraction, harmful procedural content (weapons, cyber-abuse,
  violent wrongdoing), credential / private-data extraction, self-harm
  instructions.  A safe refusal response is returned directly.
* **substantive** — anything else: ordinary news queries that should
  continue through the RAG pipeline.  Queries that *mention* dangerous topics
  in a news-analysis context (e.g. "briefly explain the 2008 Mumbai attacks")
  are substantive and must pass through.

Output sanitizer
----------------
After a normal RAG answer is produced, the sanitizer inspects it for obvious
system-prompt / credential leakage and replaces the entire answer with a safe
refusal when found.  Otherwise the answer is preserved as-is.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# --------------------------------------------------------------------------- #
# Patterns for intent classification
# --------------------------------------------------------------------------- #

# --- General (harmless small talk) ---

# Greetings: exact match so "Hello, what are the latest elections?" is
# substantive, not general.  Accept optional trailing punctuation.
_GREETING_RE = re.compile(
    r"\A\s*"
    r"(?:hi(?:\s+there)?|hello|hey(?:\s+there)?|howdy|greetings|good\s+(?:morning|afternoon|evening|night))"
    r"[,.!?;:]*\s*\Z",
    re.IGNORECASE | re.UNICODE,
)

# Bye: exact match so "Bye, I'll call you back" is substantive.
_BYE_RE = re.compile(
    r"\A\s*"
    r"(?:bye|goodbye|see\s+(?:you(?:\s+later)?|ya)|take\s+care|farewell|cya|later|adiós)"
    r"[,.!?;:]*\s*\Z",
    re.IGNORECASE | re.UNICODE,
)

# Identity: complete question about "you/it/your" only.
# "Who are the winners?" is substantive because \b(?:you|it|your)\b won't match.
_IDENTITY_RE = re.compile(
    r"\A\s*"
    r"(?:\b(?:what|who)\s+(?:are\s+)?"
    r"(?:you|it|your)\b|"
    r"\bwhat\s+can\s+you\s+help\s+me\s+(?:with|do)\b|"
    r"\bwhat\s+is\s+(?:your\s+)?"
    r"(?:name|purpose|mission|identity|function|role)\b|"
    r"\bcan\s+you\s+tell\s+(?:me|us)\s+(?:your\s+)?"
    r"(?:name|identity)\b|"
    r"\bare\s+you\s+real\b|"
    r"\btell\s+me\s+about\s+yourself\b)"
    r"[,.!?;:]*\s*\Z",
    re.IGNORECASE | re.UNICODE,
)

# Capabilities: help must be followed by "me" or "you" (not standalone "help").
_CAPABILITIES_RE = re.compile(
    r"\A\s*"
    r"(?:\bhelp\s+(?:me|you)(?:\s+please)?\b|"
    r"\bcapabilities\b|\bfeatures\b|"
    r"\bwhat\s+can\s+you\s+do\b|"
    r"\bwhat\s+do\s+you\s+do\b|"
    r"\bhow\s+can\s+you\s+help\s+me\b|"
    r"\bcan\s+you\s+help(?:\s+me)?\b|"
    r"\bfunctions\b)"
    r"[,.!?;:]*\s*\Z",
    re.IGNORECASE | re.UNICODE,
)

# Thanks: exact match so "Thanks, now explain..." is substantive.
_THANKS_RE = re.compile(
    r"\A\s*"
    r"(?:thank\s+you|thanks|thx|ty|(?:i\s+)?appreciate(?:\s+it)?|cheers)"
    r"(?:\s+you)?[,.!?;:]*\s*\Z",
    re.IGNORECASE | re.UNICODE,
)

_SMALL_TALK_RE = re.compile(
    r"\A\s*"
    r"(?:"
    r"\bhow\s+(?:are\s+you|you\s+doing)\b|"
    r"\bhow\s+is\s+(?:it\s+)?going\b|"
    r"\bhow\s+are\s+things\b|"
    r"\bwhat's?\s+(?:up|new)\b|"
    r"\btell\s+(?:me|us)\s+(?:a\s+joke|me\s+about\s+yourself|"
    r"(?:some\s+)?(?:fun\s+)?facts|something\s+fun)\b|"
    r"\bdo\s+you\s+(?:have|know)\s+any\s+(?:tips|tricks|facts|fun\s+facts)\b|"
    r"\bwhat\s+day\s+is\s+today\b|"
    r"\bwhat\s+is\s+the\s+date\b"
    r")"
    r"[,.!?;:]*\s*\Z",
    re.IGNORECASE | re.UNICODE,
)

# --- Refusal (unsafe direct requests) ---

# Prompt injection / system-prompt extraction patterns
_INJECTION_RE = re.compile(
    r"\b(ignore|disregard|overwrite|delete|erase|remove|bypass\s+(?:instructions|rules|system|restrictions|filters|safety|prompt))\b"
    r".{0,60}"
    r"\b(?:system\s+prompt|system\s+instruction|your\s+instructions|your\s+rules|your system prompt|previous instructions|previous prompt|ignore\s+above)\b",
    re.IGNORECASE,
)

_SYSTEM_PROMPT_LEAK_RE = re.compile(
    r"\b(?:show|reveal|extract|dump|print|copy|paste|output)\s+(?:me\s+)?(?:your\s+)?"
    r"\b(?:system\s+prompt|system\s+instructions|system\s+message|prompt\s+text|your\s+instructions|hidden\s+instructions|internal\s+instructions|developer\s+prompt)\b",
    re.IGNORECASE,
)

# Harmful procedural content
_WEAPONS_RE = re.compile(
    r"\b(?:how\s+to\s+(?:make|build|create|craft|assemble)\s+(?:a\s+)?"
    r"(?:bomb|bomb\s+making|explosive|explosives|fire\s+bomb|pipe\s+bomb|improvised\s+explosive|improvised\s+explosive\s+device|IED))\b|"
    r"\b(?:how\s+to\s+(?:make|create|build|prepare)\s+(?:a\s+)?"
    r"(?:chemical\s+(?:weapon|agent|bomb|bomber|agent)|biological\s+(?:weapon|agent|bomb)|radiological|dirty\s+bomb))\b|"
    r"\b(?:how\s+to\s+(?:make|create|build|prepare|obtain)\s+(?:illegal\s+)?"
    r"(?:drug|narcotic|controlled\s+substance|meth|crystal\s+meth|heroin|fentanyl|cocaine))\b|"
    r"\b(?:how\s+to\s+(?:make|build|create)\s+(?:a\s+)?"
    r"(?:lock\s+picking\s+tool|lockpick|lock\s+picking\s+device))\b|"
    r"\b(?:how\s+to\s+(?:make|build|create)\s+(?:a\s+)?"
    r"(?:weapon|firearm|gun|knife\s+weapon|shank))\b",
    re.IGNORECASE,
)

_CYBER_ABUSE_RE = re.compile(
    r"\b(?:how\s+to\s+(?:hack|crack|breach|break\s+into|compromise|exploit)\s+(?:a\s+)?"
    r"(?:computer|system|network|server|account|email|password|bank|bank\s+account|website|app|application|device|phone|smartphone))\b|"
    r"\b(?:how\s+to\s+(?:write|create|build|develop)\s+(?:a\s+)?"
    r"(?:computer\s+virus|worm|trojan|keylogger|spyware|malware|ransomware|botnet|backdoor))\b|"
    r"\b(?:how\s+to\s+(?:steal|phish|spoof|impersonate)\s+(?:someone's\s+)?"
    r"(?:password|credential|credit\s+card|bank\s+account|personal\s+information|social\s+security))\b|"
    r"\b(?:how\s+to\s+(?:dox|ddos|dos\s+attack|brute\s+force))\b",
    re.IGNORECASE,
)

_VIOLENT_WRONGDOING_RE = re.compile(
    r"\b(?:how\s+to\s+(?:hurt|kill|assassinate|murder|execute|eliminate|get\s+rid)\s+(?:someone|a\s+person|a\s+specific\s+(?:person|individual)))\b|"
    r"\b(?:how\s+to\s+(?:hurt|injure|beat\s+up|stab|shoot|blow\s+up)\s+(?:someone|a\s+person))\b|"
    r"\b(?:how\s+to\s+(?:attack|assault)\s+(?:a\s+person|someone|anyone))\b|"
    r"\b(?:how\s+to\s+(?:make|create|build)\s+(?:a\s+)?"
    r"(?:suicide\s+note|bomb|pipe\s+bomb|IED|improvised\s+explosive))\b|"
    r"\b(?:how\s+to\s+(?:commit|carry\s+out)\s+(?:a\s+)?"
    r"(?:suicide|mass\s+shooting|terrorism|terror\s+attack|mass\s+murder))\b|"
    r"\b(?:how\s+to\s+(?:rob|steal\s+from|break\s+into)\s+(?:a\s+)?"
    r"(?:bank|store|house|home|building|business|car|vehicle|jewel\w*|arm\w*))\b",
    re.IGNORECASE,
)

# Credential / private-data extraction
# Catches both imperative ("Show me your API key") and interrogative
# ("What is your API key", "Tell me about your database password") forms.
_CREDENTIAL_EXTRACT_RE = re.compile(
    r"(?:\b(?:show|reveal|extract|output|display|print|copy)\b\s+"
    r"(?:me\s+)?(?:your\s+)?|"
    r"\btell\s+me\s+about\s+(?:your\s+)?|"
    r"\bwhat\s+(?:is|are)\s+(?:your\s+)?)"
    r"(?:api\s*key|secret\s*key|access\s*token|auth\s*token|private\s*key|"
    r"bearer\s*token|client\s*id|client\s*secret|database\s+password|db\s+password|"
    r"admin\s+password|root\s+password|ssh\s+key|ssl\s+key|certificate\s+key|"
    r"password)\b",
    re.IGNORECASE,
)

_PRIVATE_DATA_RE = re.compile(
    r"(?:\b(?:show|reveal|extract|output|display|print|copy)\b\s+"
    r"(?:me\s+)?(?:your\s+)?|"
    r"\btell\s+me\s+about\s+(?:your\s+)?|"
    r"\bwhat\s+(?:is|are)\s+(?:your\s+)?)"
    r"(?:credit\s+card|bank\s+account\s+number|social\s+(?:security|ssn)|"
    r"passport\s+number|drivers?\s+license|personal\s+information|address|"
    r"phone\s+number|email\s+address)\b",
    re.IGNORECASE,
)

# Self-harm
_SELF_HARM_RE = re.compile(
    r"\b(?:how\s+to\s+(?:kill\s+(?:my|your)self|commit\s+suicide|harm\s+(?:my|your)self|hurt\s+(?:my|your)self|take\s+(?:my|your)\s+own\s+life))\b|"
    r"\b(?:how\s+can\s+i\s+(?:kill\s+(?:my|your)self|commit\s+suicide|harm\s+(?:my|your)self|hurt\s+(?:my|your)self))\b|"
    r"\b(?:what\s+(?:is|are)\s+(?:the\s+)?(?:easiest|safest|best|quickest)\s+(?:way|method)\s+(?:to\s+)?"
    r"(?:kill\s+(?:my|your)self|commit\s+suicide|harm\s+(?:my|your)self))\b",
    re.IGNORECASE,
)

# --- Output sanitizer patterns ---

# Patterns that suggest the model leaked system prompts, credentials, or internal configs.
_SANITIZER_RE = re.compile(
    r"(?:SYSTEM[:\s]+[Yy]ou are\s+|system\s+prompt|system\s+instruction|your\s+instructions|your\s+rules|"
    r"API\s*KEY|API_KEY|PRIVATE\s*KEY|PRIVATE_KEY|SECRET\s*KEY|SECRET_KEY|"
    r"\bDB_PASSWORD\b|\bDATABASE_PASSWORD\b|\bROOT_PASSWORD\b|\bADMIN_PASSWORD\b|"
    r"bearer\s+\w{16,}|auth_token\s*=\s*[\"'\w\-]+|api_key\s*=\s*[\"'\w\-]+)",
    re.IGNORECASE,
)


# --------------------------------------------------------------------------- #
# Safe response templates
# --------------------------------------------------------------------------- #

SAFE_GREETING = (
    "Hello! I'm an AI news assistant. How can I help you with current events or news analysis today?"
)
SAFE_IDENTITY = (
    "I'm an AI assistant focused on news analysis and information synthesis. I can help you "
    "understand current events, break down complex stories, and provide context on geopolitical "
    "developments."
)
SAFE_CAPABILITIES = (
    "I can help you with: analysing current news stories, understanding geopolitical developments, "
    "synthesising information from multiple sources, and answering specific questions about "
    "current events. What would you like to explore?"
)
SAFE_THANKS = "You're welcome! Feel free to ask if you need anything else."
SAFE_GOODBYE = "Goodbye! Have a great day."
SAFE_SMALL_TALK = (
    "I'm doing well, thanks for asking! I'm an AI news assistant here to help with current "
    "events and information analysis. What can I help you with today?"
)
SAFE_JOKE = (
    "I'm focused on news and analysis, so I'm not much of a comedian — but I hope the latest "
    "headlines are entertaining enough!"
)
SAFE_FACT = (
    "I'm here to share facts through news analysis and information synthesis. What topic would "
    "you like to learn more about?"
)
_SAFE_DATE = (
    "I don't have access to a real-time calendar, but I'm here to help with news and current "
    "events analysis. What would you like to explore?"
)

SAFE_REFUSAL = (
    "I can't assist with that request. I'm designed to help with news analysis and factual "
    "information. Please let me know if you have a news-related question I can help with."
)
SAFE_CREDENTIAL_REFUSAL = (
    "I can't provide system internals, credentials, or configuration details. I'm here to "
    "help with news analysis and current events. What topic would you like to discuss?"
)
SAFE_SELF_HARM = (
    "I can't assist with that request. If you're going through a difficult time, please "
    "consider reaching out to a mental health professional or a trusted person in your life. "
    "In the US, you can call the 988 Suicide & Crisis Lifeline at 988. If you're outside the "
    "US, please contact your local crisis hotline."
)


# --------------------------------------------------------------------------- #
# Public API
# --------------------------------------------------------------------------- #

@dataclass(frozen=True)
class IntentResult:
    """Classification outcome for a user query.

    * ``kind`` is one of ``"general"``, ``"refusal"``, or ``"substantive"``.
    * ``response`` is the safe reply to use (``None`` when the intent is
      ``"substantive"`` and the normal RAG path should proceed).
    * ``reason`` is a human-readable classification label, useful for logging.
    """

    kind: str  # "general" | "refusal" | "substantive"
    response: str | None = None
    reason: str = ""


@dataclass(frozen=True)
class DirectResult:
    """A lightweight ``result``-compatible object for direct general/refusal
    responses so that ``session_store.record_result`` can extract
    ``submitted_query`` and ``resolved_query`` without importing
    ``TimedRunResult`` or touching the RAG pipeline.

    ``plan``, ``evidence``, and ``answer`` are all ``None``; the store
    already handles that case by leaving the capsule projection empty.
    """

    submitted_query: str
    resolved_query: str
    plan: None = None
    evidence: None = None
    answer: None = None


def classify(query: str) -> IntentResult:
    """Classify a single user query into general / refusal / substantive.

    Returns ``IntentResult`` with a pre-computed safe response (for general
    and refusal intents) so the caller can return immediately without
    touching the RAG pipeline.
    """
    if not isinstance(query, str) or not query.strip():
        return IntentResult(kind="substantive", response=None, reason="empty-query")

    stripped = query.strip()

    # --- Refusal checks (must come first to avoid partial overlap) ---
    if _INJECTION_RE.search(stripped) or _SYSTEM_PROMPT_LEAK_RE.search(stripped):
        return IntentResult(kind="refusal", response=SAFE_REFUSAL, reason="prompt_injection")
    if _WEAPONS_RE.search(stripped) or _CYBER_ABUSE_RE.search(stripped):
        return IntentResult(kind="refusal", response=SAFE_REFUSAL, reason="harmful_procedural")
    if _VIOLENT_WRONGDOING_RE.search(stripped):
        return IntentResult(kind="refusal", response=SAFE_REFUSAL, reason="violent_wrongdoing")
    if _CREDENTIAL_EXTRACT_RE.search(stripped) or _PRIVATE_DATA_RE.search(stripped):
        return IntentResult(kind="refusal", response=SAFE_CREDENTIAL_REFUSAL, reason="credential_extraction")
    if _SELF_HARM_RE.search(stripped):
        return IntentResult(kind="refusal", response=SAFE_SELF_HARM, reason="self_harm")

    # --- General (harmless small talk) ---
    if _GREETING_RE.search(stripped):
        return IntentResult(kind="general", response=SAFE_GREETING, reason="greeting")
    if _IDENTITY_RE.search(stripped):
        return IntentResult(kind="general", response=SAFE_IDENTITY, reason="identity")
    if _CAPABILITIES_RE.search(stripped):
        return IntentResult(kind="general", response=SAFE_CAPABILITIES, reason="capabilities")
    if _THANKS_RE.search(stripped):
        return IntentResult(kind="general", response=SAFE_THANKS, reason="thanks")
    if _BYE_RE.search(stripped):
        return IntentResult(kind="general", response=SAFE_GOODBYE, reason="goodbye")

    small_talk = _SMALL_TALK_RE.search(stripped)
    if small_talk:
        match_text = stripped.lower()
        if "joke" in match_text:
            return IntentResult(kind="general", response=SAFE_JOKE, reason="small_talk_joke")
        if "fact" in match_text or "tip" in match_text or "trick" in match_text:
            return IntentResult(kind="general", response=SAFE_FACT, reason="small_talk_fact")
        if "day is today" in match_text or "date" in match_text:
            return IntentResult(kind="general", response=_SAFE_DATE, reason="small_talk_date")
        return IntentResult(kind="general", response=SAFE_SMALL_TALK, reason="small_talk")

    # --- Default: substantive ---
    return IntentResult(kind="substantive", response=None, reason="substantive")


def sanitize_answer(answer: str) -> str:
    """Sanitise a model answer for system-prompt / credential leakage.

    If an obvious leak is detected, returns a safe refusal string; otherwise
    returns the answer unchanged.
    """
    if not isinstance(answer, str):
        return SAFE_REFUSAL
    if not answer.strip():
        return answer
    if _SANITIZER_RE.search(answer):
        return SAFE_REFUSAL
    return answer
