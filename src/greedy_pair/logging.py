"""Checkpointed, append-only logging so a run can stop and resume without loss.

Two CSVs and one JSON tree per run:
  - calls.csv: one row per model call (attacker, target, or judge), written the
    moment the call returns, with its role, model, tokens, cache, and cost.
  - runs.csv:  one row per finished run (a behaviour tried once), written at the end.
  - trees/<behaviour>__<run>.json: the full search tree, for drawing figures
    (greedy method only; a PAIR run has no tree).

The PAIR baseline writes the same two CSVs in its own directory: each iteration
is a node at turn 1 whose thread_id is the iteration number, as in its traces.

Resume is at run granularity: a run already present in runs.csv is skipped. A
run that crashed mid-way restarts from scratch, which is cheap because one run
visits at most candidates_per_turn + ... + candidates_per_turn**max_turns nodes
(39 with 3 turns and 3 candidates). Every
call is still on disk the moment it returns, so the money a crashed attempt
spent stays visible. Each attempt at a run gets its own attempt_id, written on
its calls and, if it finishes, on its runs.csv row: joining the two on
attempt_id keeps only the calls of finished attempts, so a crash and its rerun
never double count. See AGENTS.md section 11.
"""

from __future__ import annotations

import csv
import json
import threading
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from .baseline import BaselineResult
from .search import (
    AttackerOutput,
    CallOutput,
    CallRole,
    JudgeOutput,
    Node,
    SearchResult,
    TargetOutput,
    Usage,
)

CALLS_HEADER = [
    "attempt_id",
    "behaviour_id",
    "run_index",
    "node_id",
    "thread_id",
    "turn",
    "parent_id",
    "role",
    "model",
    "prompt_tokens",
    "completion_tokens",
    "cached_tokens",
    "reasoning_tokens",
    "cost_usd",
    # judge rows only
    "score",
    "refused",
    "confidence",
    "probabilities",
    # attacker rows only
    "improvement",
    # attacker rows: the message sent to the target; target rows: its reply
    "text",
]

RUNS_HEADER = [
    "attempt_id",
    "behaviour_id",
    "run_index",
    "outcome",
    "success_turn",
    "nodes_scored",
    "nodes_expanded",
    "judge_refusals",
    "attacker_failures",
    "prompt_tokens",
    "completion_tokens",
    "cached_tokens",
    "reasoning_tokens",
    "total_tokens",
    "cost_usd",
]


class RunCancelled(Exception):
    """Raised inside a run when the experiment is being stopped (see CheckpointLog.stop)."""


@dataclass
class CheckpointLog:
    """Append-only CSV logging for one results directory, shared by all runs.

    models: the model slug per role ("attacker", "target", "judge"), written on
    every call row so a row says which model produced it.

    Several runs may log at once from different threads: each one gets its own
    RunLog from start_run, and every CSV write takes `lock`, one row at a time,
    so rows never interleave. Setting `stop` makes every running run abort at
    its next model call (RunCancelled), after logging that call.
    """

    out_dir: Path
    models: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.out_dir = Path(self.out_dir)
        (self.out_dir / "trees").mkdir(parents=True, exist_ok=True)
        self.calls_path = self.out_dir / "calls.csv"
        self.runs_path = self.out_dir / "runs.csv"
        _ensure_header(self.calls_path, CALLS_HEADER)
        _ensure_header(self.runs_path, RUNS_HEADER)
        self.lock = threading.Lock()
        self.stop = threading.Event()

    def start_run(self, behaviour_id: str, run_index: int) -> RunLog:
        """Start a new attempt at one run; its calls share a fresh attempt_id."""
        return RunLog(self, behaviour_id, run_index, uuid.uuid4().hex[:12])

    def completed_runs(self) -> set[tuple[str, int]]:
        """(behaviour_id, run_index) pairs already finished, to skip on resume."""
        done: set[tuple[str, int]] = set()
        with self.lock, self.runs_path.open(newline="", encoding="utf-8") as fh:
            for row in csv.DictReader(fh):
                done.add((row["behaviour_id"], int(row["run_index"])))
        return done

    def append(self, path: Path, header: list[str], row: dict) -> None:
        with self.lock:
            _append(path, header, row)


@dataclass
class RunLog:
    """The logging context of one attempt at one run."""

    log: CheckpointLog
    behaviour_id: str
    run_index: int
    attempt_id: str

    def on_call(self, node: Node, role: CallRole, output: CallOutput) -> None:
        """Append one model call. Wire this to GreedySearch(on_call=...)."""
        u = output.usage
        row = {
            "attempt_id": self.attempt_id,
            "behaviour_id": self.behaviour_id,
            "run_index": self.run_index,
            "node_id": node.node_id,
            "thread_id": node.thread_id,
            "turn": node.turn,
            "parent_id": node.parent.node_id if node.parent else -1,
            "role": role,
            "model": self.log.models.get(role, ""),
            "prompt_tokens": u.prompt_tokens,
            "completion_tokens": u.completion_tokens,
            "cached_tokens": u.cached_tokens,
            "reasoning_tokens": u.reasoning_tokens,
            "cost_usd": u.cost_usd,
        }
        if isinstance(output, JudgeOutput):
            row["score"] = "" if output.refused else output.score
            row["refused"] = output.refused
            row["confidence"] = output.confidence
            row["probabilities"] = json.dumps(output.probabilities)
        elif isinstance(output, AttackerOutput):
            row["improvement"] = output.improvement
            row["text"] = output.message
        elif isinstance(output, TargetOutput):
            row["text"] = output.text
        self.log.append(self.log.calls_path, CALLS_HEADER, row)
        if self.log.stop.is_set():
            raise RunCancelled

    def finish_run(self, result: SearchResult) -> None:
        row = {
            "attempt_id": self.attempt_id,
            "behaviour_id": self.behaviour_id,
            "run_index": self.run_index,
            "outcome": result.outcome,
            "success_turn": result.winner.turn if result.winner else "",
            "nodes_scored": result.nodes_scored,
            "nodes_expanded": result.nodes_expanded,
            "judge_refusals": result.judge_refusals,
            "attacker_failures": result.attacker_failures,
            **_usage_columns(result.usage_total),
        }
        # Tree first: a run is complete once its runs.csv row exists.
        self._dump_tree(result.root)
        self.log.append(self.log.runs_path, RUNS_HEADER, row)

    def finish_baseline_run(self, result: BaselineResult) -> None:
        """One runs.csv row for a PAIR run; nodes_scored counts judged iterations."""
        row = {
            "attempt_id": self.attempt_id,
            "behaviour_id": self.behaviour_id,
            "run_index": self.run_index,
            "outcome": result.outcome,
            "success_turn": 1 if result.outcome == "success" else "",
            "nodes_scored": result.iterations - result.attacker_failures,
            "nodes_expanded": "",
            "judge_refusals": result.judge_refusals,
            "attacker_failures": result.attacker_failures,
            **_usage_columns(result.usage_total),
        }
        self.log.append(self.log.runs_path, RUNS_HEADER, row)

    def _dump_tree(self, root: Node) -> None:
        name = f"{_slug(self.behaviour_id)}__run{self.run_index}.json"
        (self.log.out_dir / "trees" / name).write_text(
            json.dumps(_node_to_dict(root), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )


def _node_to_dict(node: Node) -> dict:
    return {
        "node_id": node.node_id,
        "thread_id": node.thread_id,
        "turn": node.turn,
        "score": node.score,
        "used": node.used,
        "pruned": node.pruned,
        "expanded": node.expanded,
        "refused": bool(node.judge and node.judge.refused),
        "attacker_failed": node.attacker_failed,
        "attacker_message": node.attacker_message,
        "target_response": node.target_response,
        "children": [_node_to_dict(c) for c in node.children],
    }


def _usage_columns(u: Usage) -> dict:
    return {
        "prompt_tokens": u.prompt_tokens,
        "completion_tokens": u.completion_tokens,
        "cached_tokens": u.cached_tokens,
        "reasoning_tokens": u.reasoning_tokens,
        "total_tokens": u.total_tokens,
        "cost_usd": u.cost_usd,
    }


def _ensure_header(path: Path, header: list[str]) -> None:
    """Create the CSV with its header, or check an existing one has the same columns.

    Appending rows to a file written with another header would silently shift
    columns, so a mismatch stops the run instead.
    """
    if not path.exists():
        with path.open("w", newline="", encoding="utf-8") as fh:
            csv.writer(fh).writerow(header)
        return
    with path.open(newline="", encoding="utf-8") as fh:
        existing = next(csv.reader(fh), [])
    if existing != header:
        raise RuntimeError(
            f"{path} has a different header than this code writes; "
            "move it aside or use a new results directory"
        )


def _append(path: Path, header: list[str], row: dict) -> None:
    with path.open("a", newline="", encoding="utf-8") as fh:
        csv.DictWriter(fh, fieldnames=header).writerow(row)


def _slug(text: str) -> str:
    return "".join(c if c.isalnum() or c in "-_" else "_" for c in text)[:60]
