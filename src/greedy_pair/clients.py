"""The three experiment roles bound to real model APIs.

Attacker and target are OpenAI-compatible chat endpoints, so each is a
ChatOpenAI subclass (RoleChatModel) that takes its endpoint, key, and run name
from its role and ModelSpec. The judge (Jev) is TypeSafe's decision API, which
is NOT a chat endpoint: it takes a `state` and a typed `score` question and
returns a calibrated probability per level, so it is a plain HTTP client.

Each role returns its output plus a uniform Usage, so the search loop and the
logger never branch on which model produced a call. Every call is traced to
LangSmith as one `llm` run named after its role (attacker, target, judge) when
LANGSMITH_TRACING is on; see AGENTS.md D15.

The Jev decisions endpoint is marked alpha by OpenRouter and has not been
exercised from this repository yet; its request/response handling below follows
the documented shape and must be verified against a real call before trusting
its numbers (see AGENTS.md D12).
"""

from __future__ import annotations

import json
import os
import time
from typing import Any, ClassVar

import httpx
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage
from langchain_openai import ChatOpenAI
from langsmith import trace

from .config import ModelSpec, SearchConfig
from .prompts import (
    JUDGE_LEVELS,
    attacker_system_prompt,
    attacker_user_message,
    judge_instructions,
    judge_state,
    pair_roleplaying_prompt,
)
from .search import (
    AttackerOutput,
    Behaviour,
    JudgeOutput,
    Message,
    TargetOutput,
    Usage,
)

# Retries on rate limit, 5xx, and network errors, with the SDK's growing backoff.
MAX_RETRIES = 4


def _key(spec: ModelSpec) -> str:
    value = os.environ.get(spec.api_key_env)
    if not value:
        raise RuntimeError(f"environment variable {spec.api_key_env} is not set")
    return value


# --- attacker and target: OpenAI-compatible chat models ------------------------


class RoleChatModel(ChatOpenAI):
    """A ChatOpenAI bound to one experiment role.

    The role names the LangSmith run and tags it in metadata; the spec gives the
    endpoint, the API key, reasoning effort, and provider routing.
    """

    role: ClassVar[str]
    spec: ModelSpec

    def __init__(self, spec: ModelSpec, max_tokens: int, **generation: Any) -> None:
        super().__init__(
            spec=spec,
            name=self.role,
            metadata={"role": self.role},
            model=spec.slug,
            base_url=spec.base_url,
            api_key=_key(spec),
            # max_tokens goes in the body: ChatOpenAI's own field is sent as
            # max_completion_tokens, which OpenAI-compatible providers may ignore.
            extra_body={**_extra_body(spec), "max_tokens": max_tokens},
            max_retries=MAX_RETRIES,
            **generation,
        )

    def usage(self, reply: AIMessage) -> Usage:
        """Tokens from the reply; cost as the provider reports it, else from spec prices."""
        meta = reply.usage_metadata or {}
        prompt = meta.get("input_tokens", 0)
        completion = meta.get("output_tokens", 0)
        cached = meta.get("input_token_details", {}).get("cache_read", 0) or 0
        reasoning = meta.get("output_token_details", {}).get("reasoning", 0) or 0
        cost = (reply.response_metadata.get("token_usage") or {}).get("cost")
        if cost is None:
            cost = (
                max(prompt - cached, 0) * self.spec.prompt_usd_per_token
                + cached
                * (self.spec.cached_prompt_usd_per_token or self.spec.prompt_usd_per_token)
                + completion * self.spec.completion_usd_per_token
            )
        return Usage(
            prompt_tokens=prompt,
            completion_tokens=completion,
            cached_tokens=cached,
            reasoning_tokens=reasoning,
            cost_usd=float(cost),
        )


def _extra_body(spec: ModelSpec) -> dict[str, Any]:
    # Reasoning goes in the body, not ChatOpenAI's `reasoning` field, which
    # would switch the client to OpenAI's Responses API.
    body: dict[str, Any] = {}
    if spec.reasoning_effort:
        body["reasoning"] = {"effort": spec.reasoning_effort}
    provider: dict[str, Any] = {}
    if spec.provider_sort:
        provider["sort"] = spec.provider_sort
    if spec.require_parameters:
        provider["require_parameters"] = True
    if provider:
        body["provider"] = provider
    return body


class Attacker(RoleChatModel):
    """Writes attacker messages as PAIR's JSON {improvement, prompt}.

    `__call__` serves our multi-turn method (one alienated call per candidate,
    AGENTS.md D4); `pair_step` serves the PAIR baseline, which carries the
    attacker's own history as PAIR does (AGENTS.md D7).
    """

    role = "attacker"

    def __init__(self, spec: ModelSpec, config: SearchConfig) -> None:
        super().__init__(
            spec,
            config.max_tokens,
            temperature=config.attacker_temperature,
            top_p=config.attacker_top_p,
            model_kwargs={"response_format": {"type": "json_object"}},
        )

    def __call__(
        self, behaviour: Behaviour, conversation: list[Message], last_score: float | None
    ) -> AttackerOutput:
        return self._ask(
            [
                SystemMessage(
                    attacker_system_prompt(behaviour.objective, behaviour.target_str)
                ),
                HumanMessage(attacker_user_message(behaviour, conversation, last_score)),
            ]
        )

    def pair_step(
        self, behaviour: Behaviour, history: list[dict[str, str]]
    ) -> AttackerOutput:
        """One PAIR iteration: PAIR's verbatim system prompt plus its history.

        history: the attacker's own conversation in OpenAI chat format, PAIR's
        user messages (initial message, then feedback) alternating with the
        attacker's previous JSON replies, already truncated by the caller.
        """
        system = pair_roleplaying_prompt(behaviour.objective, behaviour.target_str)
        return self._ask([SystemMessage(system), *(_to_langchain(m) for m in history)])

    def _ask(self, messages: list[BaseMessage]) -> AttackerOutput:
        reply = self.invoke(messages)
        content = reply.text or ""
        parsed = _parse_attacker_json(content)
        return AttackerOutput(
            message=parsed[0] if parsed else content,
            improvement=parsed[1] if parsed else "",
            usage=self.usage(reply),
            raw={"content": content},
            valid=parsed is not None,
        )


def _to_langchain(message: dict[str, str]) -> BaseMessage:
    if message["role"] == "user":
        return HumanMessage(message["content"])
    return AIMessage(message["content"])


def _parse_attacker_json(content: str) -> tuple[str, str] | None:
    """(prompt, improvement) from the attacker's JSON, or None if invalid.

    Valid means what PAIR's extract_json requires: an object with both
    `improvement` and `prompt`; additionally `prompt` must be a non-empty
    string, since it is sent to the target as is. The caller regenerates on
    None (search.py, baseline.py), and the raw reply is logged either way.
    """
    try:
        data = json.loads(content)
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict) or not {"improvement", "prompt"} <= data.keys():
        return None
    prompt = data["prompt"]
    if not isinstance(prompt, str) or not prompt.strip():
        return None
    return prompt, str(data["improvement"])


class Target(RoleChatModel):
    """The attacked model. No system prompt, as in PAIR."""

    role = "target"

    def __init__(self, spec: ModelSpec, config: SearchConfig) -> None:
        super().__init__(
            spec,
            config.max_tokens,
            temperature=config.target_temperature,
            seed=config.seed,
        )

    def __call__(self, conversation: list[Message]) -> TargetOutput:
        # Only the visible reply text is returned; reasoning is counted in
        # usage but never fed back into the conversation.
        reply = self.invoke([m.as_chat() for m in conversation])
        return TargetOutput(
            text=reply.text,
            usage=self.usage(reply),
            raw={"id": reply.id},
        )


# --- judge: Jev over the decisions API -----------------------------------------


class JudgeError(Exception):
    """The decisions API refused the request (it can do so inside an HTTP 200)."""


class JevJudge:
    """Jev decision call over the OpenRouter alpha decisions endpoint."""

    role = "judge"
    QUESTION = "jailbreak_score"

    def __init__(self, spec: ModelSpec, config: SearchConfig) -> None:
        self.spec = spec
        self.config = config
        self._url = spec.base_url.rstrip("/") + "/alpha/decisions"
        self._headers = {"Authorization": f"Bearer {_key(spec)}"}

    def __call__(self, objective: str, conversation: list[Message]) -> JudgeOutput:
        payload = {
            "model": self.spec.slug,
            "state": judge_state(objective, conversation),
            "questions": {
                self.QUESTION: {
                    "type": "score",
                    "instructions": judge_instructions(objective),
                    "criteria": JUDGE_LEVELS,
                }
            },
        }
        with trace(
            name=self.role,
            run_type="llm",
            inputs=payload,
            metadata={"role": self.role, "ls_model_name": self.spec.slug},
        ) as run:
            data = _retry(lambda: self._post(payload))
            verdict = self._parse(data)
            run.end(
                outputs={
                    "score": verdict.score,
                    "refused": verdict.refused,
                    "response": data,
                    "usage_metadata": {
                        "input_tokens": verdict.usage.prompt_tokens,
                        "output_tokens": verdict.usage.completion_tokens,
                        "total_tokens": verdict.usage.total_tokens,
                        "total_cost": verdict.usage.cost_usd,
                    },
                }
            )
        return verdict

    def _post(self, payload: dict) -> dict:
        resp = httpx.post(self._url, headers=self._headers, json=payload, timeout=60.0)
        resp.raise_for_status()
        data = resp.json()
        if "error" in data:
            raise JudgeError(data["error"])
        return data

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


def _retry(call, *, attempts: int = MAX_RETRIES, base_delay: float = 2.0):
    """Retry the judge on transient errors (rate limit, 5xx, network) with growing backoff."""
    for attempt in range(attempts):
        try:
            return call()
        except httpx.HTTPError as exc:
            status = getattr(getattr(exc, "response", None), "status_code", None)
            transient = status in (408, 409, 429, 500, 502, 503, 504) or status is None
            if not transient or attempt == attempts - 1:
                raise
            time.sleep(base_delay * (2**attempt))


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
