"""Pydantic schemas (strict) used for constrained JSON output and validation."""
from typing import Literal, Optional
from pydantic import BaseModel, ConfigDict, Field


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ItemRange(_Strict):
    item_id: int = Field(ge=1)
    start_unit: int = Field(ge=1)
    end_unit: int = Field(ge=1)
    kind: Literal["news", "non_news"]
    headline: str
    event_summary: str


class Segmentation(_Strict):
    reasoning: str
    items: list[ItemRange] = Field(min_length=1)
    n_news_items: int = Field(ge=0)


class SameEvent(_Strict):
    shared_elements: list[str]
    boundary_marker: bool
    reasoning: str
    same_event: bool


class DomainTag(_Strict):
    domain: str = Field(pattern=r"^D0[1-9]$")
    topic_id: str = Field(pattern=r"^D0[1-9]\.T0[0-9]$")


class DomainResult(_Strict):
    reasoning: str
    primary_domain: str = Field(pattern=r"^D0[0-9]$")
    topic_id: str = Field(pattern=r"^D0[0-9]\.T0[0-9]$")
    other_domains: list[DomainTag]          # every OTHER domain the item clearly also belongs to (often empty)
    confidence: float = Field(ge=0, le=1)
    evidence_quote: str


class EventOut(_Strict):
    trigger: str
    event_type: str
    start_unit: int = Field(ge=1)
    end_unit: int = Field(ge=1)
    summary: str


class EntityOut(_Strict):
    type: str
    text: str
    canonical: str
    role: str
    evidence: str


class Extraction(_Strict):
    events: list[EventOut]
    entities: list[EntityOut]


def json_schema_for(model) -> dict:
    return model.model_json_schema()


def extraction_schema(allowed_types) -> dict:
    """Extraction JSON schema whose entity `type` is an enum of the allowed types (grammar then forbids others)."""
    import copy
    sc = copy.deepcopy(Extraction.model_json_schema())
    ent = sc["$defs"]["EntityOut"]["properties"]["type"]
    ent.pop("type", None)
    ent["type"] = "string"
    ent["enum"] = sorted(allowed_types)
    return sc


# ---------------- actor frame (plan v3): date, initiators, targets + where each actor is from/based ----------------
class ActorRef(_Strict):
    name: str
    location: Optional[str]
    evidence: str


class DateRef(_Strict):
    text: str
    evidence: str


class ActorFrame(_Strict):
    reasoning: str
    date: Optional[DateRef]
    initiators: list[ActorRef]
    targets: list[ActorRef]
