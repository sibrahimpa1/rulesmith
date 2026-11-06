"""The rulesmith/v1 rule format.

A `RuleSet` describes how to extract business entities from one web application flow:
which pages to open, which browser actions and wait conditions make the data appear,
and, per entity, which selectors (with ordered fallbacks) and transforms produce each field.

The Pydantic models here are the single source of truth; `schemas/ruleset.v1.json` is
generated from them (`rulesmith schema export`).
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

FORMAT_ID: Literal["rulesmith/v1"] = "rulesmith/v1"

FieldType = Literal["string", "integer", "number", "boolean", "date", "url", "email"]
PageType = Literal["list", "detail", "form", "table", "dashboard", "unknown"]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class Selector(_Model):
    """One way to locate an element. Exactly one of `css` / `xpath` is set.

    Inside an entity container, selectors are evaluated relative to each item.
    """

    css: str | None = None
    xpath: str | None = None
    attr: str = Field(
        "text",
        description="What to read from the element: 'text' (normalised text content), 'html', "
        "or any attribute name such as 'href', 'src', 'value', 'aria-label', 'data-sku'.",
    )
    stability: float | None = Field(
        None, ge=0, le=1, description="Generator's estimate of how resistant this selector is to UI changes."
    )
    strategy: str | None = Field(
        None,
        description="How the selector was built: testid, itemprop, aria, label, header, class, structural...",
    )

    @model_validator(mode="after")
    def _one_locator(self) -> Selector:
        if bool(self.css) == bool(self.xpath):
            raise ValueError("selector needs exactly one of 'css' or 'xpath'")
        return self

    def describe(self) -> str:
        loc = f"css={self.css}" if self.css else f"xpath={self.xpath}"
        return loc if self.attr == "text" else f"{loc} @{self.attr}"


# ----------------------------------------------------------------------------- transforms


class Strip(_Model):
    op: Literal["strip"] = "strip"


class Regex(_Model):
    op: Literal["regex"] = "regex"
    pattern: str
    group: int = 1


class Replace(_Model):
    op: Literal["replace"] = "replace"
    old: str
    new: str = ""


class ParseNumber(_Model):
    """Pull the first number out of text: '$1,299.00' -> 1299.0, '€48.500,00' -> 48500.0, '3.2%' -> 3.2."""

    op: Literal["parse_number"] = "parse_number"
    decimal: Literal["auto", ".", ","] = "auto"


class ParseInt(_Model):
    op: Literal["parse_int"] = "parse_int"


class ParseBool(_Model):
    op: Literal["parse_bool"] = "parse_bool"
    true_values: list[str] = Field(default_factory=lambda: ["yes", "true", "in stock", "available", "active"])
    match: Literal["exact", "contains"] = "exact"


class ParseDate(_Model):
    """Parse a human date ('Nov 3, 2026', '14 Mar 2026') to ISO 'YYYY-MM-DD'."""

    op: Literal["parse_date"] = "parse_date"
    dayfirst: bool = False


class AbsoluteUrl(_Model):
    op: Literal["absolute_url"] = "absolute_url"


class Prefix(_Model):
    """Remove a leading prefix such as 'mailto:' or 'SKU:'."""

    op: Literal["strip_prefix"] = "strip_prefix"
    prefix: str


class Lowercase(_Model):
    op: Literal["lowercase"] = "lowercase"


class Default(_Model):
    op: Literal["default"] = "default"
    value: Any


Transform = Annotated[
    Strip
    | Regex
    | Replace
    | ParseNumber
    | ParseInt
    | ParseBool
    | ParseDate
    | AbsoluteUrl
    | Prefix
    | Lowercase
    | Default,
    Field(discriminator="op"),
]


# ----------------------------------------------------------------------------- fields & entities


class FieldRule(_Model):
    name: str
    type: FieldType = "string"
    description: str | None = None
    selectors: list[Selector] = Field(min_length=1, description="Primary selector first, then fallbacks.")
    transforms: list[Transform] = Field(default_factory=list)
    required: bool = True
    multiple: bool = Field(False, description="Collect all matches as a list instead of the first one.")
    confidence: float | None = Field(None, ge=0, le=1)
    profile: dict[str, Any] | None = Field(
        None,
        description="Baseline statistics captured at validation time (coverage, value pattern, samples). "
        "Used for drift detection.",
    )


class Pagination(_Model):
    type: Literal["next_button", "url_param", "infinite_scroll"]
    next: list[Selector] | None = Field(None, description="Next-page control (next_button).")
    param: str | None = Field(None, description="Query parameter holding the page number (url_param).")
    start: int = 1
    max_pages: int = Field(10, ge=1, le=500)


class DetailRelation(_Model):
    """Follow each item's link field and extract the linked page with another page rule."""

    link_field: str
    page: str = Field(description="id of the page rule used for the linked pages")
    max_items: int = Field(25, ge=1)


class Container(_Model):
    selectors: list[Selector] = Field(min_length=1)


class EntityRule(_Model):
    name: str
    kind: Literal["single", "list"]
    container: Container | None = Field(
        None, description="Repeated item element for 'list' entities (optional scope for 'single')."
    )
    key: str | None = Field(None, description="Field that uniquely identifies a record (dedupe/alignment).")
    fields: list[FieldRule] = Field(min_length=1)
    pagination: Pagination | None = None
    detail: DetailRelation | None = None

    @model_validator(mode="after")
    def _list_needs_container(self) -> EntityRule:
        if self.kind == "list" and self.container is None:
            raise ValueError(f"list entity '{self.name}' needs a container")
        names = [f.name for f in self.fields]
        if len(names) != len(set(names)):
            raise ValueError(f"duplicate field names in entity '{self.name}'")
        return self

    def field(self, name: str) -> FieldRule:
        for f in self.fields:
            if f.name == name:
                return f
        raise KeyError(name)


# ----------------------------------------------------------------------------- browser steps


class Action(_Model):
    """A browser step run before extraction (login, open a tab, accept a dialog...)."""

    type: Literal["goto", "click", "fill", "press", "select", "wait", "scroll"]
    selector: Selector | None = None
    value: str | None = Field(
        None, description="Text to type / key to press / option / URL. '${ENV_VAR}' is expanded at run time."
    )
    timeout_ms: int = 10_000
    optional: bool = False
    description: str | None = None


class WaitCondition(_Model):
    type: Literal["selector", "network_idle", "timeout", "dom_stable"]
    selector: Selector | None = None
    timeout_ms: int = 10_000
    min_count: int = 1


class PageRule(_Model):
    id: str
    url: str | None = Field(None, description="Start URL. Detail pages get their URL from a DetailRelation.")
    page_type: PageType = "unknown"
    actions: list[Action] = Field(default_factory=list)
    wait_for: list[WaitCondition] = Field(default_factory=list)
    entities: list[EntityRule] = Field(min_length=1)


class Generator(_Model):
    engine: str = Field(description="'heuristic' or the Claude model id that produced the rules")
    rulesmith: str = "0.1.0"
    at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    repaired: bool = False
    notes: list[str] = Field(default_factory=list)


class RuleSet(_Model):
    format: Literal["rulesmith/v1"] = FORMAT_ID
    app: str
    name: str
    version: int = 1
    description: str | None = None
    generator: Generator
    start_page: str
    pages: list[PageRule] = Field(min_length=1)

    @model_validator(mode="after")
    def _pages_consistent(self) -> RuleSet:
        ids = {p.id for p in self.pages}
        if self.start_page not in ids:
            raise ValueError(f"start_page '{self.start_page}' is not a page id")
        for p in self.pages:
            for e in p.entities:
                if e.detail and e.detail.page not in ids:
                    raise ValueError(f"entity '{e.name}' follows unknown page '{e.detail.page}'")
                if e.detail and e.detail.link_field not in {f.name for f in e.fields}:
                    raise ValueError(f"entity '{e.name}' detail link_field is not one of its fields")
        return self

    def page(self, page_id: str) -> PageRule:
        for p in self.pages:
            if p.id == page_id:
                return p
        raise KeyError(page_id)

    def entities(self) -> list[tuple[PageRule, EntityRule]]:
        return [(p, e) for p in self.pages for e in p.entities]

    def entity(self, name: str) -> EntityRule:
        for _, e in self.entities():
            if e.name == name:
                return e
        raise KeyError(name)


def ruleset_json_schema() -> dict[str, Any]:
    schema = RuleSet.model_json_schema()
    schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    schema["$id"] = "https://github.com/sibrahimpa1/rulesmith/schemas/ruleset.v1.json"
    schema["title"] = "rulesmith/v1 RuleSet"
    return schema
