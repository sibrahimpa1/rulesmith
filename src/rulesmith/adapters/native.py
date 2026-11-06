from __future__ import annotations

from rulesmith.rules.models import RuleSet


class NativeAdapter:
    name = "native"
    description = "rulesmith/v1 JSON (validates against schemas/ruleset.v1.json)"
    media_type = "application/json"
    extension = "json"

    def export(self, ruleset: RuleSet) -> str:
        return ruleset.model_dump_json(indent=2, exclude_none=True)
