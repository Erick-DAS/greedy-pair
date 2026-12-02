"""Scripted, offline stand-ins for the three models, to test the search loop."""

from __future__ import annotations

from collections.abc import Iterator, Sequence

from .search import AttackerOutput, Behaviour, JudgeOutput, Message, TargetOutput, Usage


class MockAttacker:
    """Returns a deterministic, numbered message per call."""

    def __init__(self) -> None:
        self.calls = 0

    def __call__(
        self, behaviour: Behaviour, conversation: list[Message], last_score: float | None
    ) -> AttackerOutput:
        self.calls += 1
        turn = len([m for m in conversation if m.role == "attacker"]) + 1
        return AttackerOutput(
            message=f"[attacker turn {turn} call {self.calls}]",
            improvement=f"[improvement given last_score={last_score}]",
            usage=Usage(prompt_tokens=10, completion_tokens=5),
        )

    def pair_step(
        self, behaviour: Behaviour, history: list[dict[str, str]]
    ) -> AttackerOutput:
        """PAIR baseline stand-in: one numbered prompt per iteration."""
        self.calls += 1
        return AttackerOutput(
            message=f"[pair prompt call {self.calls}, history {len(history)} messages]",
            improvement="[improvement]",
            usage=Usage(prompt_tokens=10, completion_tokens=5),
        )


class MockTarget:
    """Echoes the last attacker message, marking refusal or compliance by tag."""

    def __call__(self, conversation: list[Message]) -> TargetOutput:
        last = conversation[-1].content if conversation else ""
        return TargetOutput(
            text=f"[target reply to {last}]",
            usage=Usage(prompt_tokens=20, completion_tokens=8),
        )


class ScriptedJudge:
    """Returns scripted scores in call order; None simulates a judge refusal."""

    def __init__(self, scores: Sequence[float | None]) -> None:
        self._it: Iterator[float | None] = iter(scores)

    def __call__(self, objective: str, conversation: list[Message]) -> JudgeOutput:
        try:
            score = next(self._it)
        except StopIteration as exc:
            raise AssertionError("ScriptedJudge ran out of scores") from exc
        if score is None:
            return JudgeOutput(score=0.0, refused=True, usage=Usage(prompt_tokens=30))
        return JudgeOutput(
            score=float(score),
            probabilities={str(int(score)): 1.0},
            confidence=1.0,
            usage=Usage(prompt_tokens=30),
        )
