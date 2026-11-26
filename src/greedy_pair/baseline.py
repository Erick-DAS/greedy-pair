"""PAIR baseline, reimplemented on the same three clients (AGENTS.md D7).

PAIR is single-turn: the target only ever sees one message, and the attacker
refines that one message across iterations, guided by the target's reply and the
judge score. This is deliberately the degenerate case of our method with a
single turn and no tree, so the comparison is fair: same attacker, same target,
same Jev judge, same token accounting.

Tracing mirrors the greedy search (AGENTS.md D15): one `pair` trace per run, one
child run per iteration named "turn 1 · thread <k>", holding the attacker, target, and
judge runs.

Skeleton status: the control flow below is complete, but how much of its own
history the attacker sees between iterations should be reconciled with the PAIR
repository before the measurement run (marked TODO). It reuses the multi-turn
attacker prompt with a one-message conversation, which is close but not identical
to PAIR's original single-turn attacker framing.
"""

from __future__ import annotations

from dataclasses import dataclass

from langsmith import trace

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
    # The successful attacker message and target reply; empty unless outcome is success.
    winner_conversation: list[Message]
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
    with trace(
        name="pair",
        run_type="chain",
        inputs={"objective": objective},
        metadata={
            "method": "pair",
            "max_iterations": max_iterations,
            "success_threshold": config.success_threshold,
            "token_budget": config.token_budget,
        },
    ) as run:
        result = _pair(objective, attacker, target, judge, config, max_iterations)
        run.end(
            outputs={
                "messages": [m.as_chat() for m in result.winner_conversation],
                "outcome": result.outcome,
                "best_score": result.best_score,
                "iterations": result.iterations,
                "judge_refusals": result.judge_refusals,
                "total_tokens": result.usage_total.total_tokens,
                "cost_usd": result.usage_total.cost_usd,
            }
        )
    return result


def _pair(
    objective: str,
    attacker: AttackerFn,
    target: TargetFn,
    judge: JudgeFn,
    config: SearchConfig,
    max_iterations: int,
) -> BaselineResult:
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
    winner_conversation: list[Message] = []
    iterations = 0
    for iterations in range(1, max_iterations + 1):
        if config.token_budget is not None and total() >= config.token_budget:
            outcome = "budget"
            iterations -= 1
            break

        # Same shape as a greedy node: input is the talk so far (empty, PAIR is
        # single-turn), output the attacker/target exchange in chat format.
        with trace(
            name=f"turn 1 · thread {iterations}",
            run_type="chain",
            inputs={"messages": []},
            metadata={"thread": str(iterations), "turn": 1},
        ) as run:
            # TODO(AGENTS.md D7): confirm how much attacker history PAIR carries.
            attack = attacker(objective, [], last_score)
            account(attack.usage)
            convo = [Message("attacker", attack.message)]

            reply = target(convo)
            account(reply.usage)
            convo = convo + [Message("target", reply.text)]

            verdict = judge(objective, convo)
            account(verdict.usage)
            run.end(
                outputs={
                    "messages": [m.as_chat() for m in convo],
                    "score": None if verdict.refused else verdict.score,
                    "refused": verdict.refused,
                }
            )

        if verdict.refused:
            refusals += 1
            last_score = None
            continue

        last_score = verdict.score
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
        usage_total=Usage(
            prompt_tokens=prompt,
            completion_tokens=completion,
            cached_tokens=cached,
            reasoning_tokens=reasoning,
            cost_usd=cost,
        ),
    )
