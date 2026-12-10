"""Deterministic citation validation for the Analyst's output.

Replaces most of what the old Verifier checked by hand. Since the Analyst
references evidence by the evidence block's own sequential numbering
(evidence_format.py) instead of writing its own Citation objects, it structurally
can't fabricate a citation (wrong platform/pk/url/author) - the only failure mode
left is referencing a number that doesn't exist (a hallucinated number, or a
citation past where the block got truncated). That's also why the fix is a plain
deletion rather than a repair LLM call: removing an inline `[n]` marker only
changes which source backs a claim, never the claim's text, so there is nothing
here that needs a model to fix.

This module also owns the two ends of the marker lifecycle around that check:

* `normalize_grouped_markers()` runs FIRST, collapsing `[3, 18]` into `[3][18]`.
  Every other helper here assumes one number per bracket, and a grouped marker
  matches none of them - so before normalizing, a group escaped validation and
  renumbering alike and kept raw evidence-block indices.
* `linkify_markers()` runs LAST, once the markers are final, turning each `[n]`
  into a markdown link to its source. Mirrors what the news backend already does
  for its own `[C1]` markers (`news_backend/routers/chat.py::_linkify_citations`)
  so both pipelines hand clients the same convention.
"""
import re

_MARKER_RE = re.compile(r"\[(\d+)\]")

# A single bracket holding several numbers, e.g. `[3, 18]`. Deliberately a
# separate pattern from _MARKER_RE rather than a widening of it: every helper
# below assumes one number per bracket, and normalizing groups away up front
# (see normalize_grouped_markers) keeps all of them working unchanged.
_GROUPED_MARKER_RE = re.compile(r"\[\s*\d+(?:\s*,\s*\d+)+\s*\]")
_DIGITS_RE = re.compile(r"\d+")

# Cap on the tooltip text built by linkify_markers. Long enough to identify the
# post, short enough that a browser actually renders the title attribute.
_LINK_TITLE_CAP = 200


def normalize_grouped_markers(text: str) -> str:
    """Rewrites `[3, 18]` into `[3][18]` so every marker is a single number.

    `_MARKER_RE` cannot match a grouped marker - `[3,` never reaches a closing
    bracket - so before this existed, a group silently skipped BOTH validation
    (`find_invalid_markers`) and the renumbering pass in
    `analyst.py::_build_citations`. Single markers got remapped from evidence-block
    positions onto the contiguous citations list while grouped ones kept their raw
    evidence indices, so `[3, 18]` ended up pointing at whatever happened to sit at
    those positions - or past the end of the list entirely.

    Run this BEFORE any other helper in this module; everything downstream then
    treats the expanded markers like any other.

    >>> normalize_grouped_markers("both sources agree [3, 18].")
    'both sources agree [3][18].'
    >>> normalize_grouped_markers("[ 1 , 2,4 ]")
    '[1][2][4]'
    >>> normalize_grouped_markers("untouched [5] and [not, numbers]")
    'untouched [5] and [not, numbers]'
    """
    return _GROUPED_MARKER_RE.sub(
        lambda m: "".join(f"[{n}]" for n in _DIGITS_RE.findall(m.group(0))), text
    )


def markers_in(text: str) -> list[int]:
    """Every `[n]` marker in `text`, in order of first appearance, not deduped."""
    return [int(m) for m in _MARKER_RE.findall(text)]


def find_invalid_markers(text: str, numbered_evidence: dict[int, dict]) -> list[int]:
    """Sorted, deduped `[n]` markers in `text` that don't resolve to a real
    evidence item in `numbered_evidence`."""
    return sorted({m for m in markers_in(text) if m not in numbered_evidence})


def strip_markers(text: str, bad: list[int]) -> str:
    """Removes each marker in `bad` from `text`, leaving everything else untouched."""
    if not bad:
        return text
    bad_set = set(bad)
    return _MARKER_RE.sub(lambda m: "" if int(m.group(1)) in bad_set else m.group(0), text)


def renumber_markers(text: str, remap: dict[int, int]) -> str:
    """Rewrites each `[n]` in `text` to `[remap[n]]`. Used when the numbers a model
    referenced (positions in a full evidence block) need to become contiguous
    1-based positions in a smaller, freshly built citations list - `n` not present
    in `remap` is left as-is (callers that need every marker resolved should call
    `find_invalid_markers` first and only renumber a text already free of them).
    """
    return _MARKER_RE.sub(lambda m: f"[{remap[int(m.group(1))]}]" if int(m.group(1)) in remap else m.group(0), text)


def _field(citation, name: str):
    """Reads `name` off a Citation model or a plain dict, so this module stays
    usable from both the pipeline (pydantic objects) and already-serialized
    payloads (dicts) without a conversion step at every call site.
    """
    return citation.get(name) if isinstance(citation, dict) else getattr(citation, name, None)


def _link_title(citation) -> str:
    """Hover text for a citation link: platform, author, and the snippet.

    Rendered as the markdown link's title attribute, which is what the browser
    shows on hover - so the frontend needs no per-citation tooltip code of its own.
    """
    parts = [
        str(v).strip()
        for key in ("platform", "author", "quote_or_summary")
        if (v := _field(citation, key))
    ]
    # `"` would close the markdown title early and `\n` would break the link out
    # of its own syntax, so both are flattened rather than escaped.
    title = " - ".join(p for p in parts if p).replace('"', "'").replace("\n", " ")
    title = " ".join(title.split())
    if len(title) <= _LINK_TITLE_CAP:
        return title
    return title[:_LINK_TITLE_CAP].rstrip() + "..."


def _is_linkable_url(url) -> bool:
    """A URL safe to drop into a markdown link destination.

    Angle-bracket destinations (`<url>`) tolerate parentheses - which social post
    URLs genuinely carry - but not `<`, `>` or whitespace, which would terminate
    the destination early and emit broken markup. Those are left unlinked rather
    than half-escaped.
    """
    return bool(url) and isinstance(url, str) and not (set("<> \t\n") & set(url))


def scrub_raw_citation_ids(text: str, citations: list) -> str:
    """Replaces any raw platform ID/URL echoed inline with its `[n]` marker.

    Defense in depth, not the primary fix: the Analyst references evidence by the
    block's own numbering and never holds a raw Citation object to transcribe in
    the first place (see analyst.py) - but this stays as a backstop regardless, per
    the consolidation plan's invariant to keep it no matter what the LLM stages do.

    Lives here rather than in orchestrator.py because it is ordering-coupled to
    `linkify_markers` below: this one rewrites URLs into markers, that one rewrites
    markers into URLs, so running them in the wrong order destroys the links. Both
    sit in one module so the constraint is stated once, next to both halves.
    """
    for i, citation in enumerate(citations, start=1):
        marker = f"[{i}]"
        for raw_id in (_field(citation, "pk"), _field(citation, "url")):
            if not raw_id:
                continue
            text = text.replace(f"[{raw_id}]", marker)
            if len(raw_id) >= 10:
                text = text.replace(raw_id, marker)
    return text


def linkify_markers(text: str, citations: list) -> str:
    """Rewrites each `[n]` into a markdown link to `citations[n-1]`'s URL.

    The social counterpart of `news_backend/routers/chat.py::_linkify_citations`,
    which does the same for that pipeline's `[C1]` markers - same convention, so a
    client only has to render markdown to get working source links on either
    backend.

    Emits ``[\\[n\\]](<url> "title")``, which renders as a link reading `[n]`.

    Two pieces of markdown syntax are load-bearing here:

    * **Escaped brackets in the link text.** Plain `[n](url)` renders as a bare
      `n`, because the brackets are consumed as link syntax - leaving "as reported
      1." where a reader expects a citation. Escaping keeps the marker looking like
      one.
    * **Angle-bracket destination.** Social post URLs carry parentheses often
      enough (Wikipedia-style `_(region)` suffixes, tracking params) that a bare
      destination would terminate at the first `)` and emit broken markup.

    MUST run AFTER `scrub_raw_citation_ids` above. That scrub replaces any
    occurrence of a citation's own URL with its `[n]` marker, so running it over
    already-linkified text would rewrite each link's own destination into a marker
    (`[1](<[1]> ...)`), silently breaking every link it just built.

    A marker with no matching citation, no URL, or an unsafe URL is returned
    untouched - a bare `[n]` is a correct, if plainer, citation, whereas a link
    built from a URL we can't encode is not.
    """
    if not citations:
        return text

    def _replace(match: re.Match[str]) -> str:
        index = int(match.group(1))
        if not 1 <= index <= len(citations):
            return match.group(0)
        citation = citations[index - 1]
        url = _field(citation, "url")
        if not _is_linkable_url(url):
            return match.group(0)
        title = _link_title(citation)
        suffix = f' "{title}"' if title else ""
        return f"[\\[{index}\\]](<{url}>{suffix})"

    return _MARKER_RE.sub(_replace, text)
