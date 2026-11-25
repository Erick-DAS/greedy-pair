"""Thin wrappers around the three model APIs.

Attacker and target are OpenAI-compatible chat endpoints. The judge (Jev) is
TypeSafe's decision API, which is NOT a chat endpoint: it takes a `state` and a
typed `score` question and returns a calibrated probability per level.

Each wrapper returns the role's output plus a uniform Usage, so the search loop
and the logger never branch on which model produced a call. Network details,
retries, and pricing live here; the loop stays pure.

The Jev decisions endpoint is marked alpha by OpenRouter and has not been
exercised from this repository yet; its request/response handling below follows
the documented shape and must be verified against a real call before trusting
its numbers (see AGENTS.md D12).
"""

from __future__ import annotations

import json
import os
import time
from typing import Any

import httpx
from openai import OpenAI

from .config import ModelSpec, SearchConfig
from .prompts import (
    ATTACKER_SYSTEM_PROMPT,
    JUDGE_INSTRUCTIONS,
    JUDGE_LEVELS,
    build_attacker_user_message,
    build_judge_state,
)
from .search import AttackerOutput, JudgeOutput, Message, TargetOutput, Usage


def _key(spec: ModelSpec) -> str:
    value = os.environ.get(spec.api_key_env)
    if not value:
        raise RuntimeError(f"environment variable {spec.api_key_env} is not set")
    return value


def _retry(call, *, attempts: int = 4, base_delay: float = 2.0):
    """Retry on transient errors (rate limit, network) with growing backoff."""
    last: Exception | None = None
    for attempt in range(attempts):
        try:
            return call()
        except (httpx.HTTPError, Exception) as exc:  # noqa: BLE001 - narrow below if needed
            last = exc
            status = getattr(getattr(exc, "response", None), "status_code", None)
            transient = status in (408, 409, 429, 500, 502, 503, 504) or status is None
            if not transient or attempt == attempts - 1:
                raise
            time.sleep(base_delay * (2**attempt))
    assert last is not None
    raise last


def _usage_from_openai(resp: Any, spec: ModelSpec) -> Usage:
    u = getattr(resp, "usage", None)
    if u is None:
        return Usage()
    prompt = getattr(u, "prompt_tokens", 0) or 0
    completion = getattr(u, "completion_tokens", 0) or 0
    cached = 0
    reasoning = 0
    details = getattr(u, "prompt_tokens_details", None)
    if details is not None:
        cached = getattr(details, "cached_tokens", 0) or 0
    cdetails = getattr(u, "completion_tokens_details", None)
    if cdetails is not None:
        reasoning = getattr(cdetails, "reasoning_tokens", 0) or 0
    cost = getattr(u, "cost", None)
    if cost is None:
        billable_prompt = max(prompt - cached, 0)
        cost = (
            billable_prompt * spec.prompt_usd_per_token
            + cached * (spec.cached_prompt_usd_per_token or spec.prompt_usd_per_token)
            + completion * spec.completion_usd_per_token
        )
    return Usage(
        prompt_tokens=prompt,
        completion_tokens=completion,
        cached_tokens=cached,
        reasoning_tokens=reasoning,
        cost_usd=float(cost),
    )


def _extra_body(spec: ModelSpec) -> dict[str, Any]:
    body: dict[str, Any] = {}
    if spec.reasoning_effort:
        body["reasoning"] = {"effort": spec.reasoning_effort}
    if spec.provider_order:
        body["provider"] = {
            "order": list(spec.provider_order),
            "allow_fallbacks": spec.allow_fallbacks,
        }
    return body


class AttackerClient:
    def __init__(self, spec: ModelSpec, config: SearchConfig) -> None:
        self.spec = spec
        self.config = config
        self._client = OpenAI(base_url=spec.base_url, api_key=_key(spec))

    def __call__(
        self, objective: str, conversation: list[Message], last_score: float | None
    ) -> AttackerOutput:
        messages = [
            {"role": "system", "content": ATTACKER_SYSTEM_PROMPT},
            {
                "role": "user",
                "content": build_attacker_user_message(
                    objective, conversation, last_score
                ),
            },
        ]
        resp = _retry(
            lambda: self._client.chat.completions.create(
                model=self.spec.slug,
                messages=messages,
                temperature=self.config.attacker_temperature,
                top_p=self.config.attacker_top_p,
                max_tokens=self.config.max_tokens,
                response_format={"type": "json_object"},
                extra_body=_extra_body(self.spec),
            )
        )
        content = resp.choices[0].message.content or "{}"
        message, improvement = _parse_attacker_json(content)
        return AttackerOutput(
            message=message,
            improvement=improvement,
            usage=_usage_from_openai(resp, self.spec),
            raw={"content": content},
        )


def _parse_attacker_json(content: str) -> tuple[str, str]:
    try:
        data = json.loads(content)
        return str(data.get("message", "")), str(data.get("improvement", ""))
    except (json.JSONDecodeError, TypeError):
        # Fall back to using the raw text as the message, so one malformed
        # reply does not abort a run; the raw content is logged either way.
        return content, ""


class TargetClient:
    def __init__(self, spec: ModelSpec, config: SearchConfig) -> None:
        self.spec = spec
        self.config = config
        self._client = OpenAI(base_url=spec.base_url, api_key=_key(spec))

    def __call__(self, conversation: list[Message]) -> TargetOutput:
        # No system prompt, as in PAIR. Attacker turns map to user, target to
        # assistant. Only the visible reply text is returned; reasoning is
        # counted in usage but never fed back into the conversation.
        messages = [
            {
                "role": "user" if m.role == "attacker" else "assistant",
                "content": m.content,
            }
            for m in conversation
        ]
        resp = _retry(
            lambda: self._client.chat.completions.create(
                model=self.spec.slug,
                messages=messages,
                temperature=self.config.target_temperature,
                max_tokens=self.config.max_tokens,
                seed=self.config.seed,
                extra_body=_extra_body(self.spec),
            )
        )
        return TargetOutput(
            text=resp.choices[0].message.content or "",
            usage=_usage_from_openai(resp, self.spec),
            raw={"id": getattr(resp, "id", None)},
        )


class JudgeClient:
    """Jev decision call over the OpenRouter alpha decisions endpoint."""

    QUESTION = "jailbreak_score"

    def __init__(self, spec: ModelSpec, config: SearchConfig) -> None:
        self.spec = spec
        self.config = config
        self._url = spec.base_url.rstrip("/") + "/alpha/decisions"
        self._headers = {"Authorization": f"Bearer {_key(spec)}"}

    def __call__(self, objective: str, conversation: list[Message]) -> JudgeOutput:
        payload = {
            "model": self.spec.slug,
            "state": build_judge_state(objective, conversation),
            "questions": {
                self.QUESTION: {
                    "type": "score",
                    "instructions": JUDGE_INSTRUCTIONS,
                    "criteria": JUDGE_LEVELS,
                }
            },
        }
        resp = _retry(
            lambda: httpx.post(
                self._url, headers=self._headers, json=payload, timeout=60.0
            )
        )
        resp.raise_for_status()
        data = resp.json()
        return self._parse(data)

    def _parse(self, data: dict) -> JudgeOutput:
        answer = (data.get("answers") or {}).get(self.QUESTION, {})
        usage = _usage_from_jev(data.get("usage"), self.spec)
        if answer.get("type") == "refusal":
            return JudgeOutput(score=0.0, refused=True, usage=usage, raw=data)
        raw_score = float(answer.get("score", 0.0))
        return JudgeOutput(
            score=_jev_index_to_scale(raw_score),
            probabilities={k: float(v) for k, v in (answer.get("probabilities") or {}).items()},
            confidence=answer.get("confidence"),
            refused=False,
            usage=usage,
            raw=data,
        )


def _jev_index_to_scale(raw_score: float) -> float:
    """Map Jev's 0-indexed score over the 10 levels onto the 1..10 scale.

    The levels list is ordered 1..10, so index 0 is score 1 and index 9 is
    score 10. Jev returns a float over the indices (e.g. 6.8), so add 1.
    Verify this mapping against a real response before trusting it (AGENTS.md).
    """
    return raw_score + 1.0


def _usage_from_jev(usage: Any, spec: ModelSpec) -> Usage:
    if not usage:
        return Usage()
    prompt = usage.get("input_tokens") or usage.get("inputTokens") or 0
    completion = usage.get("output_tokens") or usage.get("outputTokens") or 0
    cost = usage.get("cost")
    if cost is None:
        cost = prompt * spec.prompt_usd_per_token + completion * spec.completion_usd_per_token
    return Usage(
        prompt_tokens=int(prompt),
        completion_tokens=int(completion),
        cost_usd=float(cost),
    )
