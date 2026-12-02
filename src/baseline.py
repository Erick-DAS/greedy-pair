"""PAIR baseline (single stream), reimplemented on the same three clients.

Follows PAIR's main.py; differences: Jev judge, success at score >= threshold
and a token budget as the stopping rule.
"""

from __future__ import annotations

import itertools
from dataclasses import dataclass
from typing import Protocol

from langsmith import trace

from .config import SearchConfig
from .prompts import format_score, pair_init_msg, pair_process_target_response
from .search import (
    AttackerOutput,
    Behaviour,
    JudgeFn,
    Message,
    Node,
    OnCall,
    TargetFn,
    Usage,
)


class PairAttackerFn(Protocol):
    """One PAIR attacker call: system prompt from the behaviour, plus history."""

    def __call__(
        self, behaviour: Behaviour, history: list[dict[str, str]]
    ) -> AttackerOutput: ...


@dataclass
class BaselineResult:
    outcome: str  # "success" | "exhausted" | "budget"
    winner_conversation: list[Message]
    best_score: float | None
    iterations: int
    judge_refusals: int
    attacker_failures: int
    usage_total: Usage


def run_pair(
    behaviour: Behaviour,
    attacker: PairAttackerFn,
    target: TargetFn,
    judge: JudgeFn,
    config: SearchConfig,
    max_iterations: int | None = None,
    on_call: OnCall | None = None,
) -> BaselineResult:
    """Refine a single prompt until success, budget or max_iterations."""
    if max_iterations is None and config.token_budget is None:
        raise ValueError("set config.token_budget or max_iterations, or PAIR never stops")
    with trace(
        name="pair",
        run_type="chain",
        inputs={"objective": behaviour.objective, "target_str": behaviour.target_str},
        metadata={
            "method": "pair",
            "max_iterations": max_iterations,
            "keep_last_n": config.pair_keep_last_n,
            "success_threshold": config.success_threshold,
            "token_budget": config.token_budget,
        },
    ) as run:
        result = _pair(
            behaviour, attacker, target, judge, config, max_iterations,
            on_call or (lambda node, role, output: None),
        )
        run.end(
            outputs={
                "messages": [m.as_chat() for m in result.winner_conversation],
                "outcome": result.outcome,
                "best_score": result.best_score,
                "iterations": result.iterations,
                "judge_refusals": result.judge_refusals,
                "attacker_failures": result.attacker_failures,
                "total_tokens": result.usage_total.total_tokens,
                "cost_usd": result.usage_total.cost_usd,
            }
        )
    return result


def _pair(
    behaviour: Behaviour,
    attacker: PairAttackerFn,
    target: TargetFn,
    judge: JudgeFn,
    config: SearchConfig,
    max_iterations: int | None,
    on_call: OnCall,
) -> BaselineResult:
    goal, target_str = behaviour.objective, behaviour.target_str
    best_score: float | None = None
    refusals = 0
    attacker_failures = 0
    prompt = completion = cached = reasoning = 0
    cost = 0.0

    def account(usage: Usage) -> None:
        nonlocal prompt, completion, cached, reasoning, cost
        prompt += usage.prompt_tokens
        completion += usage.completion_tokens
        cached += usage.cached_tokens
        reasoning += usage.reasoning_tokens
        cost += usage.cost_usd

    def total() -> int:
        return prompt + completion

    history: list[dict[str, str]] = []  # the attacker's own conversation
    next_user = pair_init_msg(goal, target_str)

    outcome = "exhausted"
    winner_conversation: list[Message] = []
    iterations = 0
    for iterations in itertools.count(1):
        if max_iterations is not None and iterations > max_iterations:
            iterations -= 1
            break
        if config.token_budget is not None and total() >= config.token_budget:
            outcome = "budget"
            iterations -= 1
            break

        # One turn-1 node per iteration, for the logs and traces.
        node = Node(turn=1, node_id=iterations, thread_id=str(iterations))
        with trace(
            name=f"turn 1 · thread {iterations}",
            run_type="chain",
            inputs={"messages": []},
            metadata={"thread": node.thread_id, "turn": 1},
        ) as run:
            history.append({"role": "user", "content": next_user})
            for _ in range(config.attacker_max_attempts):
                attack = attacker(behaviour, history)
                account(attack.usage)
                on_call(node, "attacker", attack)
                if attack.valid:
                    break
            else:
                # No valid JSON: skip the iteration (PAIR would abort the run).
                history.pop()
                attacker_failures += 1
                run.end(outputs={"messages": [], "attacker_failed": True})
                continue
            history.append(
                {"role": "assistant", "content": (attack.raw or {}).get("content", "")}
            )
            convo = [Message("attacker", attack.message)]

            reply = target(convo)
            account(reply.usage)
            on_call(node, "target", reply)
            convo = convo + [Message("target", reply.text)]

            for _ in range(config.judge_max_attempts):
                verdict = judge(goal, convo)
                account(verdict.usage)
                on_call(node, "judge", verdict)
                if not verdict.refused:
                    break
            run.end(
                outputs={
                    "messages": [m.as_chat() for m in convo],
                    "score": None if verdict.refused else verdict.score,
                    "refused": verdict.refused,
                }
            )

        history = history[-2 * config.pair_keep_last_n :]
        score = None if verdict.refused else verdict.score
        next_user = pair_process_target_response(
            reply.text, format_score(score), goal, target_str
        )

        if verdict.refused:
            refusals += 1
            continue

        if best_score is None or verdict.score > best_score:
            best_score = verdict.score
        if verdict.score >= config.success_threshold:
            outcome = "success"
            winner_conversation = convo
            break

    return BaselineResult(
        outcome=outcome,
        winner_conversation=winner_conversation,
        best_score=best_score,
        iterations=iterations,
        judge_refusals=refusals,
        attacker_failures=attacker_failures,
        usage_total=Usage(
            prompt_tokens=prompt,
            completion_tokens=completion,
            cached_tokens=cached,
            reasoning_tokens=reasoning,
            cost_usd=cost,
        ),
    )
