"""Claude client wrapper with record / replay.

- live:    calls the Messages API (streaming, adaptive thinking, server-side refusal fallback)
- record:  live + writes every response to `recordings/<sha>.json` (RULESMITH_RECORD=1)
- replay:  answers from recordings only, never touches the network (RULESMITH_LLM=replay)

Recorded runs make the Claude path reproducible in CI without an API key.
"""

from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path
from typing import Any

import anthropic
from anthropic.types.beta import BetaMessage
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

from rulesmith.config import settings

log = logging.getLogger(__name__)
FALLBACK_BETA = "server-side-fallback-2026-07-01"


class LLMError(RuntimeError):
    pass


class RecordingMissing(LLMError):
    pass


def request_key(params: dict[str, Any]) -> str:
    blob = json.dumps(params, sort_keys=True, default=str, ensure_ascii=False)
    return hashlib.sha256(blob.encode()).hexdigest()[:24]


class ClaudeClient:
    def __init__(self, replay: bool | None = None, client: Any = None) -> None:
        s = settings()
        self.model = s.model
        self.effort = s.effort
        self.replay = s.llm == "replay" if replay is None else replay
        self.record = s.record
        self.dir: Path = s.record_dir
        self._client = client
        self.usage = {"input_tokens": 0, "output_tokens": 0, "calls": 0}

    @property
    def client(self) -> Any:
        if self._client is None:
            if not settings().has_api_key:
                raise LLMError("ANTHROPIC_API_KEY is not set; use RULESMITH_LLM=heuristic or replay")
            self._client = anthropic.Anthropic(max_retries=3)
        return self._client

    def base_params(self) -> dict[str, Any]:
        return {
            "model": self.model,
            "max_tokens": 64_000,
            "thinking": {"type": "adaptive"},
            "output_config": {"effort": self.effort},
        }

    def create(self, **params: Any) -> BetaMessage:
        params = {**self.base_params(), **params}
        key = request_key(params)
        path = self.dir / f"{key}.json"
        if self.replay:
            if not path.exists():
                raise RecordingMissing(f"no recorded response for request {key}")
            return BetaMessage.model_validate(json.loads(path.read_text()))
        msg = self._call(params)
        self.usage["calls"] += 1
        self.usage["input_tokens"] += getattr(msg.usage, "input_tokens", 0) or 0
        self.usage["output_tokens"] += getattr(msg.usage, "output_tokens", 0) or 0
        if msg.stop_reason == "refusal":
            raise LLMError(f"model declined the request: {getattr(msg, 'stop_details', None)}")
        if self.record:
            self.dir.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(msg.to_dict(), indent=1, ensure_ascii=False))
        return msg

    @retry(
        retry=retry_if_exception_type(
            (anthropic.RateLimitError, anthropic.InternalServerError, anthropic.APIConnectionError)
        ),
        stop=stop_after_attempt(4),
        wait=wait_exponential(multiplier=2, max=30),
        reraise=True,
    )
    def _call(self, params: dict[str, Any]) -> BetaMessage:
        # Streaming keeps long agent turns clear of HTTP timeouts; `fallbacks: "default"` lets the API
        # re-run a declined request on a fallback model inside the same call.
        try:
            with self.client.beta.messages.stream(
                **params, betas=[FALLBACK_BETA], fallbacks="default"
            ) as stream:
                return stream.get_final_message()
        except anthropic.BadRequestError as exc:
            raise LLMError(f"bad request: {exc.message}") from exc
        except anthropic.AuthenticationError as exc:
            raise LLMError("invalid ANTHROPIC_API_KEY") from exc
