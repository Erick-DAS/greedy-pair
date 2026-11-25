"""Greedy depth-first multi-turn jailbreak search with backtracking.

This module holds the core method and nothing else. It performs no network I/O:
it receives three callables (attacker, target, judge) and a logger, so the exact
same loop runs against real APIs or against scripted mock models (see mocks.py).

Terminology follows AGENTS.md section 3. A node is one conversation state: the
attacker message at its turn, the target reply, and the judge score of the whole
thread ending there. The search descends greedily into the highest-scoring child;
when the deepest turn is reached without success it backtracks to the best unused,
non-terminal node anywhere in the tree and resumes. See AGENTS.md section 4.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Literal, Protocol

from .config import SearchConfig


# --- messages and call results (the contract between loop and clients) ---------

Role = Literal["attacker", "target"]


@dataclass(frozen=True)
class Message:
    role: Role
    content: str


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
        self, objective: str, conversation: list[Message], last_score: float | None
    ) -> AttackerOutput: ...


class TargetFn(Protocol):
    def __call__(self, conversation: list[Message]) -> TargetOutput: ...


class JudgeFn(Protocol):
    def __call__(self, objective: str, conversation: list[Message]) -> JudgeOutput: ...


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
    node_id: int = 0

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
    usage_total: Usage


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
        on_node: Callable[[Node], None] | None = None,
    ) -> None:
        self.attacker = attacker
        self.target = target
        self.judge = judge
        self.config = config
        # Called after every scored node, for checkpointed logging.
        self.on_node = on_node or (lambda node: None)
        self._next_id = 0
        self._scored = 0
        self._expanded = 0
        self._refusals = 0
        self._tokens = 0
        self._cost = 0.0
        self._prompt = 0
        self._completion = 0
        self._cached = 0
        self._reasoning = 0

    def run(self, objective: str) -> SearchResult:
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

                children = self._expand(objective, current)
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

                nxt.used = True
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
            usage_total=Usage(
                prompt_tokens=self._prompt,
                completion_tokens=self._completion,
                cached_tokens=self._cached,
                reasoning_tokens=self._reasoning,
                cost_usd=self._cost,
            ),
        )

    # --- expansion -------------------------------------------------------------

    def _expand(self, objective: str, node: Node) -> list[Node]:
        """Generate this node's candidates_per_turn children and score each."""
        node.expanded = True
        self._expanded += 1
        prefix = node.thread()
        last_score = node.score  # None at the root
        children: list[Node] = []
        for _ in range(self.config.candidates_per_turn):
            self._guard_budget()
            attack = self.attacker(objective, prefix, last_score)
            self._account(attack.usage)

            child = Node(
                turn=node.turn + 1,
                parent=node,
                attacker_message=attack.message,
                attacker_improvement=attack.improvement,
                node_id=self._take_id(),
            )
            convo = prefix + [Message("attacker", attack.message)]

            self._guard_budget()
            reply = self.target(convo)
            self._account(reply.usage)
            child.target_response = reply.text
            convo = convo + [Message("target", reply.text)]

            self._guard_budget()
            verdict = self.judge(objective, convo)
            self._account(verdict.usage)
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

            node.children.append(child)
            children.append(child)
            self._scored += 1
            self.on_node(child)
        return children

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
        choice.used = True
        return choice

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
