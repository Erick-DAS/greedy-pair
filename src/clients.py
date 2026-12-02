"""Attacker and target (OpenAI-compatible chat) and the Jev judge (decisions API)."""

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

MAX_RETRIES = 4


def _key(spec: ModelSpec) -> str:
    value = os.environ.get(spec.api_key_env)
    if not value:
        raise RuntimeError(f"environment variable {spec.api_key_env} is not set")
    return value


class RoleChatModel(ChatOpenAI):
    """A ChatOpenAI bound to one role and one ModelSpec."""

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
            # In the body: some providers ignore max_completion_tokens.
            extra_body={**_extra_body(spec), "max_tokens": max_tokens},
            max_retries=MAX_RETRIES,
            **generation,
        )

    def usage(self, reply: AIMessage) -> Usage:
        """Token usage; cost as reported by the provider, else from the spec prices."""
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
    # Reasoning in the body: ChatOpenAI's field would switch to the Responses API.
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
    """Answers in PAIR's JSON; `__call__` for our method, `pair_step` for PAIR."""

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
        """One PAIR iteration over the attacker's (truncated) history."""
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
    """(prompt, improvement), or None unless both keys exist and prompt is non-empty."""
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
        # Only the visible text goes back into the conversation, never the reasoning.
        reply = self.invoke([m.as_chat() for m in conversation])
        return TargetOutput(
            text=reply.text,
            usage=self.usage(reply),
            raw={"id": reply.id},
        )


class JudgeError(Exception):
    """The decisions API refused the request (it can do so inside an HTTP 200)."""


class JevJudge:
    """Jev over OpenRouter's decisions endpoint; the score is the expected level."""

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
    """Retry on transient HTTP errors with exponential backoff."""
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
    """Jev indexes the levels from 0; the scale goes from 1 to 10."""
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
