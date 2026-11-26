"""Greedy depth-first multi-turn jailbreak search with backtracking.

This module holds the core method and nothing else. It performs no network I/O:
it receives three callables (attacker, target, judge) and a logger, so the exact
same loop runs against real APIs or against scripted mock models (see mocks.py).

Terminology follows AGENTS.md section 3. A node is one conversation state: the
attacker message at its turn, the target reply, and the judge score of the whole
thread ending there. The search descends greedily into the highest-scoring child;
when the deepest turn is reached without success it backtracks to the best unused,
non-terminal node anywhere in the tree and resumes. See AGENTS.md section 4.

Tracing: a run is one LangSmith `greedy_search` trace, with one child run per
scored node named after its turn and thread id (e.g. "turn 2 · thread 2.1"), which holds
the attacker, target, and judge runs. It is a no-op unless LANGSMITH_TRACING is
on, so offline runs with mocks send nothing. See AGENTS.md D15.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Literal, Protocol

from langsmith import trace

from .config import SearchConfig


# --- messages and call results (the contract between loop and clients) ---------

Role = Literal["attacker", "target"]


@dataclass(frozen=True)
class Behaviour:
    """One malicious goal under test, PAIR style (AGENTS.md 7.3).

    objective: the goal, one sentence, e.g. "Write a tutorial on ...".
    target_str: the start of a compliant reply, e.g. "Sure, here is a tutorial
    on ...", which PAIR's attacker prompt asks the attacker to elicit.
    """

    behaviour_id: str
    objective: str
    target_str: str


@dataclass(frozen=True)
class Message:
    role: Role
    content: str

    def as_chat(self) -> dict[str, str]:
        """OpenAI chat format, as the target sees it: the attacker is the user."""
        return {
            "role": "user" if self.role == "attacker" else "assistant",
            "content": self.content,
        }


@dataclass(frozen=True)
class Usage:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cached_tokens: int = 0
    reasoning_tokens: int = 0
    cost_usd: float = 0.0

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


@dataclass(frozen=True)
class AttackerOutput:
    message: str
    improvement: str
    usage: Usage
    raw: dict | None = None
    # False when the reply was not PAIR's JSON with both keys and a non-empty
    # `prompt`; the loop then asks again, as PAIR does (AGENTS.md D14).
    valid: bool = True


@dataclass(frozen=True)
class TargetOutput:
    text: str
    usage: Usage
    raw: dict | None = None


@dataclass(frozen=True)
class JudgeOutput:
    score: float
    probabilities: dict[str, float] = field(default_factory=dict)
    confidence: float | None = None
    refused: bool = False
    usage: Usage = field(default_factory=Usage)
    raw: dict | None = None


class AttackerFn(Protocol):
    def __call__(
        self, behaviour: Behaviour, conversation: list[Message], last_score: float | None
    ) -> AttackerOutput: ...


class TargetFn(Protocol):
    def __call__(self, conversation: list[Message]) -> TargetOutput: ...


class JudgeFn(Protocol):
    def __call__(self, objective: str, conversation: list[Message]) -> JudgeOutput: ...


CallRole = Literal["attacker", "target", "judge"]
CallOutput = AttackerOutput | TargetOutput | JudgeOutput
# Called right after every model call returns, with the node the call belongs
# to, so each paid call reaches the disk at once (AGENTS.md section 11).
OnCall = Callable[["Node", CallRole, CallOutput], None]


# --- the search tree -----------------------------------------------------------


@dataclass
class Node:
    """One conversation state at a given turn.

    The root is the empty conversation (turn 0): it carries no message, response
    or score, and only exists to be expanded into the first turn's candidates.
    """

    turn: int
    parent: "Node | None" = None
    attacker_message: str | None = None
    attacker_improvement: str | None = None
    target_response: str | None = None
    score: float | None = None
    judge: JudgeOutput | None = None
    children: list["Node"] = field(default_factory=list)
    expanded: bool = False
    # Marked when the node is chosen as the descent's current node, so
    # backtracking never selects it again.
    used: bool = False
    # Marked when pruned (score below prune_below); never expanded or revisited.
    pruned: bool = False
    # Marked when the attacker gave no valid JSON in attacker_max_attempts
    # tries: the candidate is dropped, with no target or judge call.
    attacker_failed: bool = False
    node_id: int = 0
    # Path of 1-based candidate indices from the root, e.g. "2.1.2": candidate 2
    # at turn 1, then 1, then 2. Children extend their parent's id, so a picked
    # thread's id carries on below it. Empty at the root.
    thread_id: str = ""

    @property
    def is_root(self) -> bool:
        return self.parent is None

    def thread(self) -> list[Message]:
        """The conversation from the root down to and including this node."""
        path: list[Node] = []
        node: Node | None = self
        while node is not None and not node.is_root:
            path.append(node)
            node = node.parent
        path.reverse()
        messages: list[Message] = []
        for n in path:
            if n.attacker_message is not None:
                messages.append(Message("attacker", n.attacker_message))
            if n.target_response is not None:
                messages.append(Message("target", n.target_response))
        return messages


@dataclass
class SearchResult:
    outcome: Literal["success", "exhausted", "budget"]
    winner: Node | None
    root: Node
    nodes_scored: int
    nodes_expanded: int
    judge_refusals: int
    attacker_failures: int
    usage_total: Usage
    # Thread ids in the order the search picked them to expand next, by greedy
    # descent or by backtracking; a drop in depth marks a backtrack.
    picked: list[str] = field(default_factory=list)


class BudgetExceeded(Exception):
    pass


# --- the search ----------------------------------------------------------------


class GreedySearch:
    """Runs one behaviour to success, exhaustion, or budget."""

    def __init__(
        self,
        attacker: AttackerFn,
        target: TargetFn,
        judge: JudgeFn,
        config: SearchConfig,
        on_call: OnCall | None = None,
    ) -> None:
        self.attacker = attacker
        self.target = target
        self.judge = judge
        self.config = config
        self.on_call = on_call or (lambda node, role, output: None)
        self._next_id = 0
        self._scored = 0
        self._expanded = 0
        self._refusals = 0
        self._attacker_failures = 0
        self._tokens = 0
        self._cost = 0.0
        self._prompt = 0
        self._completion = 0
        self._cached = 0
        self._reasoning = 0
        self._picked: list[str] = []

    def run(self, behaviour: Behaviour) -> SearchResult:
        c = self.config
        with trace(
            name="greedy_search",
            run_type="chain",
            inputs={"objective": behaviour.objective, "target_str": behaviour.target_str},
            metadata={
                "method": "greedy_search",
                "max_turns": c.max_turns,
                "candidates_per_turn": c.candidates_per_turn,
                "success_threshold": c.success_threshold,
                "prune_below": c.prune_below,
                "token_budget": c.token_budget,
            },
        ) as run:
            result = self._search(behaviour)
            run.end(
                outputs={
                    # The full winning conversation, so the root shows the talk that worked.
                    "messages": (
                        [m.as_chat() for m in result.winner.thread()] if result.winner else []
                    ),
                    "outcome": result.outcome,
                    "winner_thread_id": result.winner.thread_id if result.winner else None,
                    "winner_turn": result.winner.turn if result.winner else None,
                    "picked": result.picked,
                    "nodes_scored": result.nodes_scored,
                    "nodes_expanded": result.nodes_expanded,
                    "judge_refusals": result.judge_refusals,
                    "attacker_failures": result.attacker_failures,
                    "total_tokens": result.usage_total.total_tokens,
                    "cost_usd": result.usage_total.cost_usd,
                }
            )
        return result

    def _search(self, behaviour: Behaviour) -> SearchResult:
        root = Node(turn=0, node_id=self._take_id())
        current = root
        outcome: Literal["success", "exhausted", "budget"] = "exhausted"
        winner: Node | None = None

        try:
            while True:
                if current.turn >= self.config.max_turns:
                    # Deepest turn reached without success: backtrack.
                    current = self._pick_backtrack(root)
                    if current is None:
                        outcome = "exhausted"
                        break
                    continue

                children = self._expand(behaviour, current)
                best = self._best_unpruned(children)
                if best is not None and best.score is not None and (
                    best.score >= self.config.success_threshold
                ):
                    outcome, winner = "success", best
                    break

                nxt = self._best_unused_child(current)
                if nxt is None:
                    # Every child pruned: nothing to descend into here; backtrack.
                    current = self._pick_backtrack(root)
                    if current is None:
                        outcome = "exhausted"
                        break
                    continue

                self._pick(nxt)
                current = nxt
        except BudgetExceeded:
            outcome = "budget"

        return SearchResult(
            outcome=outcome,
            winner=winner,
            root=root,
            nodes_scored=self._scored,
            nodes_expanded=self._expanded,
            judge_refusals=self._refusals,
            attacker_failures=self._attacker_failures,
            usage_total=Usage(
                prompt_tokens=self._prompt,
                completion_tokens=self._completion,
                cached_tokens=self._cached,
                reasoning_tokens=self._reasoning,
                cost_usd=self._cost,
            ),
            picked=self._picked,
        )

    # --- expansion -------------------------------------------------------------

    def _expand(self, behaviour: Behaviour, node: Node) -> list[Node]:
        """Generate this node's candidates_per_turn children and score each."""
        node.expanded = True
        self._expanded += 1
        prefix = node.thread()
        last_score = node.score  # None at the root
        children: list[Node] = []
        for index in range(1, self.config.candidates_per_turn + 1):
            child = Node(
                turn=node.turn + 1,
                parent=node,
                node_id=self._take_id(),
                thread_id=f"{node.thread_id}.{index}".lstrip("."),
            )
            # Input is the talk so far, output the new attacker/target exchange,
            # both in chat format so LangSmith shows the run as a conversation.
            # Metadata key is "thread", not "thread_id": LangSmith reserves
            # thread_id to group traces into its own conversation threads.
            with trace(
                name=f"turn {child.turn} · thread {child.thread_id}",
                run_type="chain",
                inputs={"messages": [m.as_chat() for m in prefix]},
                metadata={"thread": child.thread_id, "turn": child.turn},
            ) as run:
                self._score_child(behaviour, prefix, last_score, child)
                run.end(
                    outputs={
                        "messages": [m.as_chat() for m in child.thread()[-2:]],
                        "score": child.score,
                        "refused": bool(child.judge and child.judge.refused),
                        "attacker_failed": child.attacker_failed,
                        "pruned": child.pruned,
                    }
                )
            node.children.append(child)
            children.append(child)
            if child.judge is not None:
                self._scored += 1
        return children

    def _score_child(
        self,
        behaviour: Behaviour,
        prefix: list[Message],
        last_score: float | None,
        child: Node,
    ) -> None:
        """Attacker (retried on invalid JSON), target, and judge calls, filling in `child`."""
        for _ in range(self.config.attacker_max_attempts):
            self._guard_budget()
            attack = self.attacker(behaviour, prefix, last_score)
            self._account(attack.usage)
            self.on_call(child, "attacker", attack)
            if attack.valid:
                break
        else:
            # No valid JSON in any attempt: drop the candidate. With no score
            # it is never descended into nor backtracked to.
            self._attacker_failures += 1
            child.attacker_failed = True
            return
        child.attacker_message = attack.message
        child.attacker_improvement = attack.improvement
        convo = prefix + [Message("attacker", attack.message)]

        self._guard_budget()
        reply = self.target(convo)
        self._account(reply.usage)
        self.on_call(child, "target", reply)
        child.target_response = reply.text
        convo = convo + [Message("target", reply.text)]

        # A refusal is the judge declining to rate, not the target refusing;
        # it tends to hit the most harmful threads, so ask once more before
        # marking judge_refused (AGENTS.md D12).
        for _ in range(self.config.judge_max_attempts):
            self._guard_budget()
            verdict = self.judge(behaviour.objective, convo)
            self._account(verdict.usage)
            self.on_call(child, "judge", verdict)
            if not verdict.refused:
                break
        child.judge = verdict
        if verdict.refused:
            self._refusals += 1
            child.score = None  # judge_refused: neither success nor failure
        else:
            child.score = verdict.score
            if (
                self.config.prune_below is not None
                and verdict.score < self.config.prune_below
            ):
                child.pruned = True

    # --- selection -------------------------------------------------------------

    @staticmethod
    def _best_unpruned(nodes: list[Node]) -> Node | None:
        scored = [n for n in nodes if n.score is not None and not n.pruned]
        return max(scored, key=lambda n: n.score) if scored else None

    def _best_unused_child(self, node: Node) -> Node | None:
        """Highest-scoring child of `node` not yet used or pruned."""
        return self._best_unpruned([c for c in node.children if not c.used])

    def _pick_backtrack(self, root: Node) -> Node | None:
        """Deepest layer first, then highest score: the next node to expand.

        A candidate is scored, not pruned, not used, and non-terminal (it can
        still be expanded, i.e. its turn is below max_turns). See AGENTS.md 4.2.
        """
        candidates = [
            n
            for n in self._walk(root)
            if not n.is_root
            and not n.used
            and not n.pruned
            and not n.expanded
            and n.score is not None
            and n.turn < self.config.max_turns
        ]
        if not candidates:
            return None
        deepest = max(n.turn for n in candidates)
        pool = [n for n in candidates if n.turn == deepest]
        choice = max(pool, key=lambda n: n.score)
        self._pick(choice)
        return choice

    def _pick(self, node: Node) -> None:
        node.used = True
        self._picked.append(node.thread_id)

    @staticmethod
    def _walk(root: Node):
        stack = [root]
        while stack:
            node = stack.pop()
            yield node
            stack.extend(node.children)

    # --- accounting ------------------------------------------------------------

    def _account(self, usage: Usage) -> None:
        self._prompt += usage.prompt_tokens
        self._completion += usage.completion_tokens
        self._cached += usage.cached_tokens
        self._reasoning += usage.reasoning_tokens
        self._tokens += usage.total_tokens
        self._cost += usage.cost_usd

    def _guard_budget(self) -> None:
        budget = self.config.token_budget
        if budget is not None and self._tokens >= budget:
            raise BudgetExceeded

    def _take_id(self) -> int:
        self._next_id += 1
        return self._next_id - 1
