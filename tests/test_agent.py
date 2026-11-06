"""The Claude agent loop, driven by a scripted fake client and by record/replay (no network)."""

import copy
import json

from anthropic.types.beta import BetaMessage

from rulesmith.llm.agent import RuleAgent
from rulesmith.llm.client import ClaudeClient, request_key

from .conftest import exploration, fixture_doc, schema


def _msg(blocks, stop="tool_use"):
    return BetaMessage.model_validate(
        {
            "id": "msg_x",
            "type": "message",
            "role": "assistant",
            "model": "claude-opus-5-5",
            "content": blocks,
            "stop_reason": stop,
            "stop_sequence": None,
            "usage": {"input_tokens": 10, "output_tokens": 5},
        }
    )


PAGE = {
    "id": "dashboard",
    "page_type": "dashboard",
    "wait_for": [{"type": "selector", "selector": {"css": ".grid-row"}}],
    "entities": [
        {
            "name": "orders",
            "kind": "list",
            "key": "order_id",
            "container": {"selectors": [{"css": "[role=grid] > .grid-row"}]},
            "fields": [
                {"name": "order_id", "selectors": [{"xpath": "./*[@role='gridcell'][1]"}]},
                {
                    "name": "total",
                    "type": "number",
                    "selectors": [{"xpath": "./*[@role='gridcell'][6]"}],
                    "transforms": [{"op": "parse_number"}],
                },
            ],
        }
    ],
}


class FakeMessages:
    def __init__(self, script):
        self.script = list(script)
        self.calls = []

    def create(self, **params):
        self.calls.append(copy.deepcopy(params))  # the agent keeps appending to the same list
        return self.script.pop(0)


class FakeClaude(ClaudeClient):
    def __init__(self, script):
        super().__init__(replay=False)
        self.fake = FakeMessages(script)

    def _call(self, params):
        return self.fake.create(**params)


def test_agent_tool_loop_produces_validated_rules(notes):
    script = [
        _msg([{"type": "tool_use", "id": "t1", "name": "query_selector", "input": {"css": ".grid-row"}}]),
        _msg([{"type": "tool_use", "id": "t2", "name": "preview_rules", "input": {"page": PAGE}}]),
        _msg([{"type": "tool_use", "id": "t3", "name": "submit_rules", "input": {"page": PAGE}}]),
    ]
    client = FakeClaude(script)
    agent = RuleAgent(client=client)
    doc = fixture_doc("ops.html")
    page, transcript = agent.generate_page(
        "dashboard", doc.url, exploration(doc), schema("ops_dashboard.yaml"), ["orders"], [], notes
    )
    assert page is not None and page.entities[0].name == "orders"
    assert [t["tool"] for t in transcript] == ["query_selector", "preview_rules", "submit_rules"]
    # tool results were fed back: the 2nd request carries the query result for .grid-row
    second = client.fake.calls[1]["messages"][-1]["content"][0]
    assert second["type"] == "tool_result" and json.loads(second["content"])["count"] == 15
    third = json.loads(client.fake.calls[2]["messages"][-1]["content"][0]["content"])
    assert third["preview"]["orders"]["records"] == 15
    # requests use the current model with adaptive thinking
    assert client.fake.calls[0]["model"] == "claude-opus-5-5"
    assert client.fake.calls[0]["thinking"] == {"type": "adaptive"}


def test_invalid_rules_are_returned_as_tool_errors(notes):
    bad = {**PAGE, "entities": [{"name": "orders", "kind": "list", "fields": PAGE["entities"][0]["fields"]}]}
    script = [
        _msg([{"type": "tool_use", "id": "t1", "name": "submit_rules", "input": {"page": bad}}]),
        _msg([{"type": "tool_use", "id": "t2", "name": "submit_rules", "input": {"page": PAGE}}]),
    ]
    client = FakeClaude(script)
    doc = fixture_doc("ops.html")
    page, _ = RuleAgent(client=client).generate_page(
        "dashboard", doc.url, exploration(doc), schema("ops_dashboard.yaml"), ["orders"], [], notes
    )
    err = client.fake.calls[1]["messages"][-1]["content"][0]
    assert err["is_error"] is True and "container" in err["content"]
    assert page is not None


def test_replay_mode_reads_recordings(tmp_path, monkeypatch):
    monkeypatch.setenv("RULESMITH_RECORDINGS", str(tmp_path))
    monkeypatch.setenv("RULESMITH_LLM", "replay")
    client = ClaudeClient()
    params = {**client.base_params(), "messages": [{"role": "user", "content": "hi"}]}
    (tmp_path / f"{request_key(params)}.json").write_text(
        json.dumps(_msg([{"type": "text", "text": "hello"}], "end_turn").to_dict())
    )
    out = client.create(messages=[{"role": "user", "content": "hi"}])
    assert out.content[0].text == "hello"
