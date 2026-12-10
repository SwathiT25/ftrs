"""Builds the Postgres text-search query string for the keyword half of hybrid
retrieval.

WHY THIS MODULE EXISTS
----------------------
The original code used `plainto_tsquery('english', q)`, which joins every term
with `&`. The planner emits `keyword_query` as a short space-separated term list,
so a 4-6 term query required *all* of those terms to appear in one document.
Against short-form social content (a YouTube comment, a Pinterest title) that
match is rare, so the keyword half returned nothing for most subqueries and
hybrid retrieval silently collapsed to vector-only - leaving RRF with a single
list to "fuse".

The non-obvious part: **switching to `websearch_to_tsquery` does not fix this.**
It also treats unquoted whitespace as AND:

    plainto_tsquery('english', 'india china border')      -> 'india' & 'china' & 'border'
    websearch_to_tsquery('english', 'india china border') -> 'india' & 'china' & 'border'
    websearch_to_tsquery('english', 'india OR china')     -> 'india' | 'china'

`websearch_to_tsquery` only adds *syntax support* for OR / -negation / "quoted
phrases". Getting OR semantics requires building the query with explicit ORs,
which is what `build_tsquery()` does.

Precision is not lost by ORing: `ts_rank` scores a document higher the more query
terms it matches (and the rarer they are), so documents containing all the terms
still rank above documents containing one. We trade "zero rows" for "ranked
rows", which is the whole point.

`websearch_to_tsquery` is also total - it never raises on malformed input, unlike
`to_tsquery` - so it is safe to hand user/LLM-authored text to. We still normalize
here so the ORing is predictable.
"""
import itertools
import re

# Guards a pathological keyword_query from producing a huge disjunction. Well above
# anything the planner is prompted to emit (a "short term list").
MAX_TERMS = 32

# Bounds the combinatorial growth of build_min_cooccurrence_tsquery (C(n, min_required)
# AND-groups). A keyword_query this long is already unusual - well above the "short
# term list" the planner is prompted for.
MAX_COOCCURRENCE_TERMS = 6

# Bare boolean/operator tokens that would otherwise be treated as searchable words
# once we insert our own ORs. Matched case-insensitively.
_OPERATOR_TOKENS = frozenset({"or", "and", "not"})

# Splits on whitespace but keeps "quoted phrases" together, so a phrase the planner
# deliberately quoted survives as a single websearch_to_tsquery phrase operand.
_TOKEN_RE = re.compile(r'"[^"]*"|\S+')

# Characters that carry meaning to websearch_to_tsquery at the start of a bare term
# (`-` negates). We strip them from either end of a term so an accidental hyphen doesn't
# silently turn into a NOT clause.
_LEADING_NOISE = '-+~<>!&|()'


def _tokenize(raw: str) -> list[str]:
    return _TOKEN_RE.findall(raw or "")


def _clean_term(token: str) -> str | None:
    """Returns a usable operand, or None if the token carries no search signal."""
    token = token.strip()
    if not token:
        return None

    # Preserve an intentional quoted phrase verbatim (minus empty quotes).
    if token.startswith('"') and token.endswith('"') and len(token) > 2:
        inner = token[1:-1].strip()
        return f'"{inner}"' if inner else None

    token = token.strip(_LEADING_NOISE).strip()
    if not token:
        return None
    if token.lower() in _OPERATOR_TOKENS:
        return None
    # A term of pure punctuation contributes nothing and can produce an empty
    # tsquery operand.
    if not any(ch.isalnum() for ch in token):
        return None
    return token


def _extract_terms(keyword_query: str | list[str] | None) -> list[str]:
    """Shared term extraction for both tsquery builders below: tokenize, drop bare
    operators/punctuation-only tokens, dedupe case-insensitively (first-seen order),
    cap at MAX_TERMS.
    """
    if isinstance(keyword_query, list):
        tokens: list[str] = []
        for item in keyword_query:
            tokens.extend(_tokenize(str(item)))
    else:
        tokens = _tokenize(keyword_query or "")

    seen: set[str] = set()
    terms: list[str] = []
    for token in tokens:
        term = _clean_term(token)
        if term is None:
            continue
        key = term.lower()
        if key in seen:
            continue
        seen.add(key)
        terms.append(term)
        if len(terms) >= MAX_TERMS:
            break
    return terms


def build_tsquery(keyword_query: str | list[str] | None) -> str:
    """Normalizes a keyword query into an OR-joined `websearch_to_tsquery` string.

    Returns "" when there is nothing searchable - callers must treat that as
    "skip the keyword half" rather than passing it to Postgres, since
    `websearch_to_tsquery('')` matches no rows and would contribute an empty
    ranked list to RRF.

    >>> build_tsquery("india china border tension")
    'india OR china OR border OR tension'
    >>> build_tsquery('neet "paper leak" neet')
    'neet OR "paper leak"'
    >>> build_tsquery("")
    ''
    """
    return " OR ".join(_extract_terms(keyword_query))


def build_min_cooccurrence_tsquery(keyword_query: str | list[str] | None,
                                    min_required: int | None = None) -> str:
    """OR-of-ANDs tsquery requiring at least `min_required` terms (default
    `min(2, word_count)`) to co-occur in the SAME row.

    `build_tsquery()`'s pure OR-join is correct for RANKED retrieval - `ts_rank`
    scores a document matching more terms higher, so a single-term match still
    surfaces but sorts low. It is WRONG for a raw boolean `COUNT(*)` match (see
    `analytics_tools.get_volume_trend`), which has no ranking to fall back on: a row
    matching only one generic word ("scandal") counts toward the total exactly the
    same as a row matching every term. A trend keyed on a multi-word phrase like
    "NEET paper leak scandal" would silently include over a decade of unrelated rows
    that happened to contain just one of those (very common) words - the same class
    of bug as an unrestricted-OR keyword search, just with counting instead of
    ranking to hide it.

    Exploits `websearch_to_tsquery`'s actual precedence (confirmed against Postgres's
    own docs): unquoted adjacent words bind with AND, and literal "or" combines those
    AND-groups at the top level with no parentheses needed (websearch_to_tsquery does
    not support grouping at all) - e.g. `'"sad cat" or "fat rat"'` becomes
    `('sad' & 'cat') | ('fat' & 'rat')`. So space-joining each `min_required`-sized
    combination of terms, then joining those combinations with literal " or ",
    produces exactly "at least k of n terms".

    Neither strict AND (misses real variation in phrasing - not every relevant row
    contains every word) nor unrestricted OR (a single common word inflates the count
    indefinitely) - the same min(2, word_count) reasoning applied to the main
    keyword-search path, adapted for a boolean count instead of a ranked list.

    >>> build_min_cooccurrence_tsquery("NEET paper leak scandal")
    'NEET paper or NEET leak or NEET scandal or paper leak or paper scandal or leak scandal'
    >>> build_min_cooccurrence_tsquery("india china")
    'india china'
    >>> build_min_cooccurrence_tsquery("scandal")
    'scandal'
    """
    terms = _extract_terms(keyword_query)
    if len(terms) <= 1:
        return " OR ".join(terms)  # nothing to combine either way

    required = min_required if min_required is not None else min(2, len(terms))
    required = max(1, min(required, len(terms)))

    if required == 1:
        return " OR ".join(terms)
    if len(terms) > MAX_COOCCURRENCE_TERMS:
        # C(n, required) grows fast; a keyword_query this long is already unusual -
        # degrade to plain OR rather than build a huge disjunction.
        return " OR ".join(terms)

    groups = [" ".join(combo) for combo in itertools.combinations(terms, required)]
    return " or ".join(groups)
