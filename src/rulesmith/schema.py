"""Business schema: what the client wants out of a page, independent of markup.

Schemas are YAML/JSON. A field can reuse a shared definition from `components/` with
`component: money` (type, synonyms, description are merged; local keys win).
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field

from rulesmith.rules.models import FieldType

PACKAGE_COMPONENTS = Path(__file__).parent / "components"


class SchemaField(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    type: FieldType = "string"
    description: str | None = None
    synonyms: list[str] = Field(default_factory=list)
    required: bool = True
    component: str | None = None


class DetailLink(BaseModel):
    link_field: str
    entity: str


class SchemaEntity(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    kind: Literal["single", "list"] = "list"
    description: str | None = None
    key: str | None = None
    synonyms: list[str] = Field(default_factory=list)
    fields: list[SchemaField]
    detail: DetailLink | None = None


class BusinessSchema(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    description: str | None = None
    entities: list[SchemaEntity]
    inferred: bool = False
    approved: bool = True

    def entity(self, name: str) -> SchemaEntity:
        for e in self.entities:
            if e.name == name:
                return e
        raise KeyError(name)

    def to_yaml(self) -> str:
        return yaml.safe_dump(self.model_dump(exclude_none=True, exclude_defaults=False), sort_keys=False)


def load_components(extra_dirs: list[Path] | None = None) -> dict[str, dict[str, Any]]:
    comps: dict[str, dict[str, Any]] = {}
    for d in [PACKAGE_COMPONENTS, *(extra_dirs or [])]:
        if not d.is_dir():
            continue
        for f in sorted(d.glob("*.y*ml")):
            data = yaml.safe_load(f.read_text()) or {}
            comps.update(data)
    return comps


def resolve_components(raw: dict[str, Any], comps: dict[str, dict[str, Any]]) -> dict[str, Any]:
    for ent in raw.get("entities", []):
        new_fields = []
        for fld in ent.get("fields", []):
            if isinstance(fld, str):
                fld = {"name": fld}
            comp = fld.get("component")
            if comp:
                if comp not in comps:
                    raise ValueError(f"unknown schema component '{comp}'")
                base = dict(comps[comp])
                syn = list(dict.fromkeys([*base.get("synonyms", []), *fld.get("synonyms", [])]))
                fld = {**base, **fld, "synonyms": syn}
            new_fields.append(fld)
        ent["fields"] = new_fields
    return raw


def load_schema(path: str | Path) -> BusinessSchema:
    p = Path(path)
    raw = yaml.safe_load(p.read_text())
    comps = load_components([p.parent / "components"])
    return BusinessSchema.model_validate(resolve_components(raw, comps))


def snake(text: str) -> str:
    s = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", text)
    s = re.sub(r"[^0-9a-zA-Z]+", "_", s).strip("_").lower()
    return s or "field"
