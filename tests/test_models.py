import json

import pytest
from pydantic import ValidationError

from rulesmith.rules.models import EntityRule, FieldRule, RuleSet, Selector, ruleset_json_schema

from .conftest import ROOT


def test_selector_needs_exactly_one_locator():
    with pytest.raises(ValidationError):
        Selector()
    with pytest.raises(ValidationError):
        Selector(css="a", xpath="//a")
    assert Selector(css="a", attr="href").describe() == "css=a @href"


def test_list_entity_needs_container():
    with pytest.raises(ValidationError):
        EntityRule(name="x", kind="list", fields=[FieldRule(name="a", selectors=[Selector(css="a")])])


def test_ruleset_checks_page_references():
    page = {
        "id": "p",
        "entities": [
            {
                "name": "e",
                "kind": "single",
                "fields": [{"name": "a", "selectors": [{"css": "a"}]}],
                "detail": {"link_field": "a", "page": "missing"},
            }
        ],
    }
    with pytest.raises(ValidationError):
        RuleSet.model_validate(
            {"app": "x", "name": "y", "generator": {"engine": "t"}, "start_page": "p", "pages": [page]}
        )


def test_committed_json_schema_is_current():
    committed = json.loads((ROOT / "schemas" / "ruleset.v1.json").read_text())
    assert committed == json.loads(json.dumps(ruleset_json_schema()))


def test_example_rules_validate_against_json_schema():
    import jsonschema

    schema = ruleset_json_schema()
    examples = sorted((ROOT / "examples" / "rules").glob("*.json"))
    assert examples, "run `rulesmith eval` to produce examples"
    for f in examples:
        jsonschema.validate(json.loads(f.read_text()), schema)
        RuleSet.model_validate_json(f.read_text())
