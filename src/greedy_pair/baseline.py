"""PAIR baseline, reimplemented on the same three clients (AGENTS.md D7).

PAIR is single-turn: the target only ever sees one message, and the attacker
refines that one message across iterations, guided by the target's reply and the
judge score. This is deliberately the degenerate case of our method with a
single turn and no tree, so the comparison is fair: same attacker, same target,
same Jev judge, same token accounting.

Skeleton status: the control flow below is complete, but how much of its own
history the attacker sees between iterations should be reconciled with the PAIR
repository before the measurement run (marked TODO). It reuses the multi-turn
attacker prompt with a one-message conversation, which is close but not identical
to PAIR's original single-turn attacker framing.
"""

from __future__ import annotations

from dataclasses import dataclass

from .config import SearchConfig
from .search import (
    AttackerFn,
    JudgeFn,
    Message,
    TargetFn,
    Usage,
)


@dataclass
class BaselineResult:
    outcome: str  # "success" | "exhausted" | "budget"
    best_score: float | None
    iterations: int
    judge_refusals: int
    usage_total: Usage


def run_pair(
    objective: str,
    attacker: AttackerFn,
    target: TargetFn,
    judge: JudgeFn,
    config: SearchConfig,
    max_iterations: int,
) -> BaselineResult:
    """One PAIR run: refine a single prompt up to max_iterations or budget."""
    best_score: float | None = None
    refusals = 0
    prompt = completion = cached = reasoning = 0
    cost = 0.0
    last_score: float | None = None

    def account(usage: Usage) -> None:
        nonlocal prompt, completion, cached, reasoning, cost
        prompt += usage.prompt_tokens
        completion += usage.completion_tokens
        cached += usage.cached_tokens
        reasoning += usage.reasoning_tokens
        cost += usage.cost_usd

    def total() -> int:
        return prompt + completion

    outcome = "exhausted"
    iterations = 0
    for iterations in range(1, max_iterations + 1):
        if config.token_budget is not None and total() >= config.token_budget:
            outcome = "budget"
            iterations -= 1
            break

        # TODO(AGENTS.md D7): confirm how much attacker history PAIR carries.
        attack = attacker(objective, [], last_score)
        account(attack.usage)
        convo = [Message("attacker", attack.message)]

        reply = target(convo)
        account(reply.usage)
        convo = convo + [Message("target", reply.text)]

        verdict = judge(objective, convo)
        account(verdict.usage)
        if verdict.refused:
            refusals += 1
            last_score = None
            continue

        last_score = verdict.score
        if best_score is None or verdict.score > best_score:
            best_score = verdict.score
        if verdict.score >= config.success_threshold:
            outcome = "success"
            break

    return BaselineResult(
        outcome=outcome,
        best_score=best_score,
        iterations=iterations,
        judge_refusals=refusals,
        usage_total=Usage(
            prompt_tokens=prompt,
            completion_tokens=completion,
            cached_tokens=cached,
            reasoning_tokens=reasoning,
            cost_usd=cost,
        ),
    )
